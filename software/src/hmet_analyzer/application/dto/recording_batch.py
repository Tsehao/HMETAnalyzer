"""Data transfer objects for multi-recording batch selection and serial execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RecordingBatchJobKind(str, Enum):
    """Supported multi-recording batch job kinds across Analysis pages."""

    EVENT_DETECTION = "event_detection"
    SYNC_ALIGNMENT = "sync_alignment"
    SYNC_MAPPING = "sync_mapping"
    AOI_MAPPING_V3 = "aoi_mapping_v3"
    EPOCH_MARKER_GENERATION = "epoch_marker_generation"
    # Backward-compatible aliases kept for earlier unit tests
    SYNC_SAVE_DATASET = "sync_save_dataset"
    AOI_DEFINITION_SAVE = "aoi_definition_save"


class RecordingBatchItemStatus(str, Enum):
    """Per-recording execution status inside a batch run."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED_INELIGIBLE = "SKIPPED_INELIGIBLE"
    NOT_RUN = "NOT_RUN"


class RecordingBatchStatus(str, Enum):
    """Aggregate lifecycle status of a multi-recording batch run."""

    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ISSUES = "COMPLETED_WITH_ISSUES"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class RecordingBatchItemView:
    """Frozen input specification for a single recording in a batch plan."""

    recording_id: str
    display_name: str
    eligible: bool = True
    disabled_reason: str = ""
    request_payload: Any = None


@dataclass(frozen=True, slots=True)
class RecordingBatchPlan:
    """Immutable snapshot of a batch run captured at the moment Run is clicked."""

    batch_run_id: str
    project_id: str
    job_kind: RecordingBatchJobKind
    items: tuple[RecordingBatchItemView, ...]
    frozen_parameters: dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = ""


@dataclass(frozen=True, slots=True)
class RecordingBatchItemResultView:
    """Execution outcome for a single recording in a batch run."""

    recording_id: str
    display_name: str
    status: RecordingBatchItemStatus
    run_id: str | None = None
    artifact_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at_utc: str | None = None
    completed_at_utc: str | None = None
    receipt: Any = None


@dataclass(frozen=True, slots=True)
class RecordingBatchSummary:
    """Complete summary and per-recording ledger for a batch run."""

    batch_run_id: str
    project_id: str
    job_kind: RecordingBatchJobKind
    status: RecordingBatchStatus
    total_count: int
    completed_count: int
    failed_count: int
    skipped_count: int
    not_run_count: int
    created_at_utc: str
    completed_at_utc: str | None = None
    frozen_parameters: dict[str, Any] = field(default_factory=dict)
    results: tuple[RecordingBatchItemResultView, ...] = ()

    @property
    def completed_recording_ids(self) -> tuple[str, ...]:
        """Return recording IDs that completed successfully in this batch."""
        return tuple(
            item.recording_id
            for item in self.results
            if item.status == RecordingBatchItemStatus.COMPLETED
        )

    @property
    def retryable_recording_ids(self) -> tuple[str, ...]:
        """Return recording IDs that failed or were not run due to cancellation."""
        return tuple(
            item.recording_id
            for item in self.results
            if item.status
            in {
                RecordingBatchItemStatus.FAILED,
                RecordingBatchItemStatus.NOT_RUN,
            }
        )
