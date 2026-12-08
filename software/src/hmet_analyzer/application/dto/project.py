"""Project workspace DTOs and enums."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.errors import UserError

# Source-aware Summary models live in their own module so the legacy import
# recording DTO remains stable.  Re-exporting the names here keeps existing
# application callers that group project-level DTOs source-compatible.
from hmet_analyzer.application.dto.summary_recording import (
    ImportRecordingDiscoveryView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
    SummaryRecordingView,
)


class QCState(StrEnum):
    """Data Quality Control evaluation state."""

    NOT_RUN = "not_run"
    RUNNING = "running"
    PASSED = "passed"
    BLOCKED = "blocked"
    FAILED = "failed"
    STALE = "stale"


@dataclass(frozen=True)
class CreateProjectDraft:
    """Frozen values submitted for quick batch inspection."""

    name: str
    description: str
    analysis_root: Path
    adapter_id: str
    source_parent: Path
    project_id: str | None = None
    # Keep direct/legacy callers on the historical behavior. The new-project
    # UI opts in explicitly when it submits a fresh import.
    storage_mode: str = "copy_all"
    # Set when a new project asked for relative links but the drive cannot hold
    # them (for example exFAT on a portable drive) and the import switched to
    # copying the files. Holds the preflight message so the preview can say why.
    storage_fallback_reason: str = ""


@dataclass(frozen=True)
class ProjectEditDraft:
    """Frozen request for editing one existing project's metadata and location."""

    project_id: str
    name: str
    description: str
    current_workspace_root: Path
    destination_workspace_root: Path
    adapter_id: str
    source_parent: Path | None


@dataclass(frozen=True)
class ProjectEditResult:
    """Receipt emitted after a metadata update and optional workspace move."""

    project_id: str
    workspace_root: Path
    moved: bool


@dataclass(frozen=True)
class ProjectContext:
    """Active project context carried across controllers and UI panels."""

    project_id: str
    name: str
    recording_id: str | None
    # Kept with a default for migration compatibility; active workflows do not
    # read, update, or gate on this legacy field.
    qc_state: QCState = QCState.NOT_RUN
    data_version: str | None = None


@dataclass(frozen=True)
class ImportRequest:
    """Request payload to import raw device data into a project."""

    project_id: str
    source_dir: Path
    adapter_id: str | None = None
    recording_label: str | None = None
    participant_label: str | None = None
    storage_mode: str = "copy_all"


@dataclass(frozen=True)
class SourceInspectionView:
    """GUI view model for raw data source inspection results."""

    adapter_id: str
    matched: bool
    confidence: float
    blocking_issues: tuple[UserError, ...]
    warnings: tuple[UserError, ...]
    adapter_version: str = ""
    duration_s: float | None = None
    scene_width_px: int | None = None
    scene_height_px: int | None = None
    gaze_rows_estimated: int | None = None
    files: tuple[object, ...] = ()
    ignored_pii_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecordingSourceCheckView:
    """Fast file-only inspection result for one raw recording folder."""

    group_name: str
    source_dir: Path
    adapter_id: str
    status: str
    required_found: tuple[str, ...]
    required_missing: tuple[str, ...]
    optional_found: tuple[str, ...]
    optional_missing: tuple[str, ...]
    unreadable_files: tuple[str, ...]
    import_eligible: bool
    quick_fingerprint: str | None = None
    # Optional data found under the device's usual names: (role, file name) pairs.
    streams_found: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BatchSourceCheckView:
    """Problem-first batch preview for immediate recording child folders."""

    parent_dir: Path
    adapter_id: str
    groups: tuple[RecordingSourceCheckView, ...]
    hierarchy_ambiguous: bool = False
    alternate_groups: tuple[RecordingSourceCheckView, ...] = ()

    @property
    def eligible_count(self) -> int:
        return sum(group.import_eligible for group in self.groups)


@dataclass(frozen=True)
class BatchImportItemResult:
    """Per-item result from a batch import loop.

    Carries enough detail for the UI to show *what* failed, *why*, and
    whether the item can be retried safely.
    """

    group_name: str
    source_dir: Path
    task_id: str
    state: TaskState
    recording_id: str | None
    error: UserError | None


@dataclass(frozen=True)
class BatchImportSummaryView:
    project_id: str
    project_name: str
    operation_id: str
    results: tuple[BatchImportItemResult, ...]
    skipped_groups: tuple[str, ...]
    recheck_failures: tuple[str, ...] = ()
    recheck_failure_details: tuple[tuple[str, str], ...] = ()

    @property
    def succeeded_groups(self) -> tuple[str, ...]:
        return tuple(
            r.group_name for r in self.results if r.state == TaskState.SUCCEEDED
        )

    @property
    def failed_groups(self) -> tuple[str, ...]:
        return tuple(
            r.group_name for r in self.results if r.state == TaskState.FAILED
        )

    @property
    def all_failed(self) -> bool:
        """True when no eligible group imported successfully."""
        return bool(self.results or self.recheck_failures) and not self.succeeded_groups

    @property
    def is_partial(self) -> bool:
        """True when some groups succeeded and some failed or were skipped."""
        return bool(self.succeeded_groups) and bool(self.failed_groups or self.skipped_groups)

@dataclass(frozen=True)
class ImportJobView:
    """GUI view model for data import job status."""

    job_id: str
    project_id: str
    recording_id: str | None
    state: TaskState
    error: UserError | None = None


@dataclass(frozen=True)
class RecordingDetailView:
    """GUI view model for a single recording summary."""

    project_id: str
    recording_id: str
    status: str
    adapter_id: str
    created_at_utc: str
    gaze_rows_total: int
    scene_frames_total: int | None = None
    data_version: str | None = None
    participant_id: str | None = None
    size_bytes: int = 0
    is_synced: bool = False
    primary_video_path: str | None = None


