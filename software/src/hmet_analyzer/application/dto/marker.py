"""Immutable GUI views for experiment markers and marker-driven Epoch V2
segmentation.  Widgets consume these views only; marker files, profiles and
segmentation computation stay behind the V01 marker port.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MarkerDiagnosticView:
    severity: str
    code: str
    message: str
    marker_id: str | None = None
    row_index: int | None = None


@dataclass(frozen=True)
class MarkerRowView:
    marker_id: str
    marker_code: str
    marker_label: str
    origin: str
    frame_idx: int | None
    source_relative_time_us: int | None
    raw_time_value: str | None
    raw_time_unit: str | None
    raw_clock_domain: str | None
    pair_key: str
    note: str
    tombstone: bool
    created_at_utc: str


@dataclass(frozen=True)
class MarkerRevisionView:
    marker_revision_id: str
    project_id: str
    recording_id: str
    parent_revision_id: str | None
    reference_analysis_source_id: str
    reference_video_sha256: str
    availability: str  # ABSENT | EMPTY | READY | INVALID | PARTIAL
    row_count: int
    valid_row_count: int
    markers: tuple[MarkerRowView, ...]
    diagnostics: tuple[MarkerDiagnosticView, ...]
    source_files: tuple[dict, ...] = ()
    profile_snapshot: dict = field(default_factory=dict)
    created_at_utc: str = ""


@dataclass(frozen=True)
class MarkerCandidateView:
    file_name: str
    relative_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class MarkerPairRuleView:
    rule_id: str
    start_code: str
    end_code: str
    pair_group: str
    factor_id: str
    level_id: str
    ignore_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class MarkerRuleSetView:
    rule_revision_id: str
    project_id: str
    design_revision_id: str
    pairing_mode: str
    boundary_policy: str
    rules: tuple[MarkerPairRuleView, ...]
    ignore_codes: tuple[str, ...]
    parent_revision_id: str | None
    created_at_utc: str


@dataclass(frozen=True)
class MarkerProjectionView:
    marker_revision_id: str
    analysis_source_id: str
    analysis_source_kind: str
    video_sha256: str
    total_frames: int
    frame_index_base: int
    time_quality: str
    time_index_id: str | None
    status: str
    unresolved_reason: str | None = None


@dataclass(frozen=True)
class SegmentationCandidateView:
    candidate_id: str
    rule_id: str
    factor_id: str
    level_id: str
    start_marker_id: str
    end_marker_id: str | None
    start_frame_idx: int
    end_frame_idx: int
    start_time_us: int | None
    end_time_exclusive_us: int | None
    time_quality: str
    start_residual_us: int | None = None
    end_residual_us: int | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SegmentationPreviewView:
    preview_id: str
    project_id: str
    recording_id: str
    analysis_source_id: str
    signature_sha256: str
    projection: MarkerProjectionView
    candidates: tuple[SegmentationCandidateView, ...]
    warnings: tuple[MarkerDiagnosticView, ...]
    errors: tuple[MarkerDiagnosticView, ...]
    submittable: bool
    existing_section_count: int
    overlapping_existing_count: int
    created_at_utc: str


@dataclass(frozen=True)
class SegmentationReceiptView:
    epoch_revision_id: str
    signature_sha256: str
    created_revision: bool
    kept_section_count: int
    replaced_section_count: int
    added_section_count: int
    revision: object  # EpochSectionRevisionView
