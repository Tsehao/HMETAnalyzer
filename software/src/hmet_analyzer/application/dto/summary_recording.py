"""Application DTOs for the Summary recording management workflow.

The Summary page receives these immutable projections from a project-level
port.  It must not inspect recording directories, source manifests, or
deletion paths itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SummaryRecordingView:
    """One source-aware row in the Summary read model."""

    project_id: str
    recording_id: str
    participant_id: str | None
    status: str
    adapter_id: str
    created_at_utc: str
    gaze_rows_total: int
    scene_frames_total: int | None = None
    data_version: str | None = None
    size_bytes: int = 0
    available_source_count: int = 0
    blocked_source_count: int = 0
    external_video_status: str = "not_detected"
    external_video_file_name: str | None = None
    external_video_reason: str | None = None
    gaze_valid_percent: float | None = None
    duration_s: float | None = None
    native_events_available: bool = False
    event_run_count: int = 0
    mapping_status: str = "none"
    epoch_status: str = "none"
    # Optional data streams as (role, status) pairs; role is gps, imu,
    # markers or external_video; status is native | bound | missing |
    # detached | broken. Tuples keep the frozen view hashable.
    streams: tuple[tuple[str, str], ...] = ()
    stream_files: tuple[tuple[str, str], ...] = ()
    stale_streams: tuple[str, ...] = ()


@dataclass(frozen=True)
class SummaryActivityView:
    """One persisted project milestone for the Overview activity list."""

    kind: str
    recording_id: str
    participant_id: str | None
    at_utc: str
    status: str = ""


@dataclass(frozen=True)
class SummaryRecordingsView:
    """Project-level response; one request covers all Summary rows."""

    project_id: str
    recordings: tuple[SummaryRecordingView, ...] = ()
    total_count: int = 0
    source_root: str | None = None
    recent_activity: tuple[SummaryActivityView, ...] = ()


@dataclass(frozen=True)
class ImportRecordingCandidateView:
    """A read-only candidate discovered below a user-selected root."""

    candidate_id: str
    source_dir: Path
    display_name: str
    adapter_id: str
    adapter_version: str = ""
    required_found: tuple[str, ...] = ()
    required_missing: tuple[str, ...] = ()
    optional_found: tuple[str, ...] = ()
    optional_missing: tuple[str, ...] = ()
    unreadable_files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    import_eligible: bool = False
    fingerprint: str = ""


@dataclass(frozen=True)
class ImportRecordingDiscoveryView:
    """Deterministically ordered candidates and bounded-scan diagnostics."""

    selection_root: Path
    candidates: tuple[ImportRecordingCandidateView, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecordingDependencyView:
    """Dependency/ownership information shown before deletion."""

    dependency_id: str
    kind: str
    display_name: str
    source_id: str | None = None
    recording_id: str | None = None
    artifact_count: int = 0
    size_bytes: int = 0
    source_owned: bool = False
    cleanup_supported: bool = False
    blocking: bool = True
    reason: str | None = None


@dataclass(frozen=True)
class AnalysisSourceDeletionItemView:
    source_id: str
    display_name: str
    kind: str
    status: str
    created_at_utc: str = ""
    available: bool = False
    deletable: bool = False
    size_bytes: int = 0
    core_size_bytes: int = 0
    owned_artifact_size_bytes: int = 0
    shared_metadata_size_bytes: int = 0
    reclaimable_size_bytes: int = 0
    dependencies: tuple[RecordingDependencyView, ...] = ()
    blocked_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnalysisSourceArtifactView:
    """One source-scoped historical artifact projected to the UI."""

    artifact_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    kind: str
    display_name: str
    root_relative_path: str
    created_at_utc: str = ""
    file_count: int = 0
    size_bytes: int = 0
    deletable: bool = False
    protected_reason: str | None = None
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnalysisSourceArtifactInventoryView:
    """Complete source package plus its safely addressable history."""

    project_id: str
    recording_id: str
    analysis_source_id: str
    source_display_name: str
    source_kind: str
    source_status: str
    source_created_at_utc: str = ""
    source_root_relative_path: str | None = None
    source_size_bytes: int = 0
    source_core_size_bytes: int = 0
    source_owned_artifact_size_bytes: int = 0
    protected_shared_size_bytes: int = 0
    reclaimable_size_bytes: int = 0
    source_file_count: int = 0
    immutable_source_core: bool = True
    artifacts: tuple[AnalysisSourceArtifactView, ...] = ()
    blocked_reasons: tuple[str, ...] = ()
    can_delete_artifacts: bool = False
    confirmation_token: str | None = None


@dataclass(frozen=True)
class RecordingDeletionPreviewView:
    project_id: str
    recording_id: str
    participant_id: str | None = None
    sources: tuple[AnalysisSourceDeletionItemView, ...] = ()
    recording_dependencies: tuple[RecordingDependencyView, ...] = ()
    can_delete_sources: bool = False
    can_delete_recording: bool = False
    blocked_reasons: tuple[str, ...] = ()
    confirmation_token: str | None = None
    recoverable: bool = True
    trash_size_bytes: int = 0
    trash_item_count: int = 0
    can_empty_trash: bool = False
    trash_confirmation_token: str | None = None


@dataclass(frozen=True)
class TrashedRecordingView:
    trash_id: str
    recording_id: str
    participant_id: str | None = None
    trashed_at_utc: str | None = None
    size_bytes: int = 0
    can_restore: bool = True
    blocked_reason: str | None = None


@dataclass(frozen=True)
class ProjectTrashView:
    project_id: str
    recordings: tuple[TrashedRecordingView, ...] = ()


@dataclass(frozen=True)
class RecordingDeletionReceiptView:
    operation_id: str
    project_id: str
    recording_id: str
    status: str
    deleted_source_ids: tuple[str, ...] = ()
    trashed_paths: tuple[Path, ...] = ()
    cleaned_selection_recording_ids: tuple[str, ...] = ()
    cleaned_selection_source_ids: tuple[str, ...] = ()
    deleted_artifact_ids: tuple[str, ...] = ()
    deleted_artifact_count: int = 0
    recoverable: bool = True
    reason: str | None = None
    moved_bytes: int = 0
    reclaimed_bytes: int = 0
