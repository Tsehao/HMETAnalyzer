"""Immutable request and result models for exporting the current analysis result."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CurrentResultKind(StrEnum):
    EVENT = "event"
    SYNC = "sync"
    AOI = "aoi"
    EPOCH = "epoch"


@dataclass(frozen=True)
class CurrentResultExportContext:
    """UI-captured identity for one currently selected page result.

    The adapter revalidates every identity against the V01 stores before it
    reads and again before it commits a CSV. UI state is a hint, not authority.
    """

    kind: CurrentResultKind
    project_id: str
    recording_id: str
    result_id: str = ""
    analysis_source_id: str = "original_scene"
    result_version_id: str = ""
    result_algorithm_id: str = ""
    aoi_mapping_run_id: str = ""
    aoi_version_id: str = ""
    aoi_analysis_source_id: str = ""
    output_dir: str = ""
    result_csv: str = ""
    status: str = ""
    save_state: str = ""
    revision_context_ready: bool = False
    draft_dirty: bool = False
    review_head_version_id: str = ""
    review_published_version_id: str = ""
    review_unreviewed_count: int = -1
    review_pending_count: int = -1
    review_staged_count: int = -1


@dataclass(frozen=True)
class CurrentResultExportSnapshot:
    context: CurrentResultExportContext
    result_version_id: str
    file_stem: str
    target_width_px: int | None = None
    target_height_px: int | None = None


@dataclass(frozen=True)
class CurrentResultExportAvailability:
    available: bool
    snapshot: CurrentResultExportSnapshot | None = None
    reason: str = ""


@dataclass(frozen=True)
class CurrentResultExportReceipt:
    output_path: str
    row_count: int
    result_kind: CurrentResultKind
    result_version_id: str
