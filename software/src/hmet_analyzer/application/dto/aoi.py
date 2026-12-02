"""Application DTOs for Area of Interest (AOI) Library, Tracking, and Review."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping, Optional

if MappingProxyType not in copy._deepcopy_dispatch:
    copy._deepcopy_dispatch[MappingProxyType] = lambda x, memo: MappingProxyType(
        copy.deepcopy(dict(x), memo)
    )

from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    PlaybackState,
    SceneVideoDescriptorView,
)


class RecordingAoiStatusView(StrEnum):
    NOT_TRACKED = "NOT_TRACKED"
    TRACKING = "TRACKING"
    TRACKED = "TRACKED"
    REVIEWING = "REVIEWING"
    VERIFIED = "VERIFIED"


class MaskSourceView(StrEnum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"
    SAM_REFINED = "SAM_REFINED"
    RETRACKED = "RETRACKED"


def _freeze_aoi_dto_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze_aoi_dto_value(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_aoi_dto_value(item) for item in value)
    return value


def _thaw_aoi_dto_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_aoi_dto_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_aoi_dto_value(item) for item in value]
    return value


class AoiEditorState(StrEnum):
    IDLE = "IDLE"
    LOADING = "LOADING"
    PLAYING = "PLAYING"
    PAUSED = "PAUSED"
    SAM_EDITING = "SAM_EDITING"
    SEGMENTING = "SEGMENTING"
    SAVING = "SAVING"
    ERROR = "ERROR"


class AoiEditTarget(StrEnum):
    NONE = "NONE"
    NEW_AOI = "NEW_AOI"
    GROUP_REFERENCE = "GROUP_REFERENCE"
    RECORDING_OVERRIDE = "RECORDING_OVERRIDE"
    LOCAL_ANCHOR = "LOCAL_ANCHOR"
    REVIEW_REFERENCE = "REVIEW_REFERENCE"


class AoiDirtyState(StrEnum):
    CLEAN = "CLEAN"
    DIRTY = "DIRTY"


class AoiNavigationDecision(StrEnum):
    PROCEED = "PROCEED"
    REQUIRE_CONFIRMATION = "REQUIRE_CONFIRMATION"


@dataclass(frozen=True)
class AoiPhotoReferenceInput:
    """One confirmed photo draft crossing the application port boundary."""

    reference_draft_id: str
    source_path: str
    raw_source_sha256: str
    image_rgb: Any
    mask_rle: str
    original_file_name: str = ""


@dataclass(frozen=True)
class AoiPhotoSaveRequest:
    """Stable save snapshot for one complete photo AOI Library transaction.

    ``operation_id`` must remain the same when the UI retries a failed or
    interrupted save. ``photos`` contains every confirmed reference; the
    canonical draft is a separate explicit choice for reference mode.
    """

    project_id: str
    operation_id: str
    name: str
    description: str
    color_hex: str
    scope_mode: str
    recording_ids: tuple[str, ...]
    canonical_recording_id: str
    analysis_source_id: str
    matching_mode: str
    canonical_reference_draft_id: str | None
    photos: tuple[AoiPhotoReferenceInput, ...]


@dataclass(frozen=True)
class AoiPhotoAssetView:
    raw_source_sha256: str
    normalized_source_sha256: str
    mask_sha256: str
    object_sha256: str | None
    width_px: int
    height_px: int
    asset_status: str = "UNCHECKED"
    asset_error: str | None = None


@dataclass(frozen=True)
class AoiPhotoReferenceSetView:
    reference_set_id: str
    revision: int
    reference_ids: tuple[str, ...]
    canonical_reference_id: str
    backend: str
    backend_revision: str
    model_revision_id: str | None
    model_status: str
    model_sha256: str | None
    analysis_source_id: str
    analysis_source_kind: str
    training_image_count: int
    asset_status: str = "UNCHECKED"
    asset_error: str | None = None


@dataclass(frozen=True)
class AoiReferenceView:
    reference_id: str
    source_type: str
    image_rel_path: str
    mask_rle: Optional[str] = None
    created_at_utc: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    video_identity_key: Optional[str] = None
    derived_from_reference_id: Optional[str] = None
    reference_origin_source_id: Optional[str] = None
    reuse_reason: Optional[str] = None
    photo_asset: AoiPhotoAssetView | None = None


@dataclass(frozen=True)
class AoiRecordingOverrideView:
    recording_id: str
    reference_id: str
    anchor_id: Optional[str] = None
    frame_idx: int = 0
    active: bool = True
    parent_reference_id: Optional[str] = None
    parent_revision: Optional[int] = None


@dataclass(frozen=True)
class AoiSemanticBindingView:
    """Application view of a variant's semantic binding configuration."""

    binding_id: str
    model_asset_id: str = "bdd100k_yolo26s_det"
    model_revision: str = "main"
    canonical_semantic_key: str = "vehicle"
    raw_class_names: tuple[str, ...] = ()
    target_classes: tuple[str, ...] = ()
    status: str = "READY"
    mapping_version: str = "v1"
    provider_type: str = "pretrained_yolo"
    model_task: str = "detect"
    minimum_confidence: float = 0.25
    iou_threshold: float = 0.45
    top_k: int = 3
    prompt_text: Optional[str] = None
    custom_model_ref: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        classes = tuple(self.raw_class_names or self.target_classes)
        object.__setattr__(self, "raw_class_names", classes)
        object.__setattr__(self, "target_classes", classes)
        object.__setattr__(self, "metadata", _freeze_aoi_dto_value(self.metadata))


@dataclass(frozen=True)
class PretrainedYoloModelView:
    """View of a registered pretrained YOLO model and its local presence."""

    model_asset_id: str
    display_name: str
    architecture: str
    dataset: str
    task: str
    classes: tuple[str, ...] = ()
    is_available: bool = False
    local_path: Optional[str] = None
    description: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "classes", tuple(self.classes))


@dataclass(frozen=True)
class AoiSemanticSaveRequest:
    """Request to create or update a semantic AOI in the AOI Library."""

    project_id: str
    name: str
    target_classes: tuple[str, ...]
    color_hex: str = "#3B82F6"
    aoi_id: Optional[str] = None
    description: str = ""
    parent_aoi_id: Optional[str] = None
    enabled: bool = True
    model_asset_id: str = "bdd100k_yolo26s_det"
    minimum_confidence: float = 0.25
    top_k: int = 3
    iou_threshold: float = 0.45
    prompt_text: Optional[str] = None
    custom_model_ref: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    scope_mode: str = "all_recordings"
    recording_ids: tuple[str, ...] = ()
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_classes", tuple(self.target_classes))
        object.__setattr__(self, "recording_ids", tuple(self.recording_ids))
        object.__setattr__(self, "metadata", _freeze_aoi_dto_value(self.metadata))


@dataclass(frozen=True)
class AoiVariantView:
    variant_id: str
    scope_mode: str
    recording_ids: tuple[str, ...] = ()
    canonical_recording_id: Optional[str] = None
    canonical_reference_id: Optional[str] = None
    active: bool = True
    overrides: tuple[AoiRecordingOverrideView, ...] = ()
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    video_identity_key: Optional[str] = None
    photo_reference_set: AoiPhotoReferenceSetView | None = None
    semantic_binding: Optional[AoiSemanticBindingView] = None
    resolved_strategy: Optional[str] = None


@dataclass(frozen=True)
class AoiResolvedReferenceView:
    aoi_id: str
    variant_id: str
    reference_type: str
    source_recording_id: Optional[str]
    reference_id: str
    anchor_id: Optional[str] = None
    frame_idx: Optional[int] = None
    revision_id: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    video_identity_key: Optional[str] = None
    derived_from_reference_id: Optional[str] = None
    reference_origin_source_id: Optional[str] = None
    reuse_reason: Optional[str] = None


@dataclass(frozen=True)
class AoiSegmentedMaskView:
    mask_rle: str
    mask_width: int
    mask_height: int
    area: int
    bbox: Optional[tuple[int, int, int, int]]
    centroid: Optional[tuple[float, float]]
    model_name: str
    model_version: str
    checkpoint: str
    backend: str = "real"
    is_fallback: bool = False
    frame_idx: Optional[int] = None
    generation: Optional[int] = None


@dataclass(frozen=True)
class AoiCandidateView:
    frame_idx: int
    mask_rle: Optional[str]
    points: tuple[tuple[float, float], ...] = ()
    point_labels: tuple[int, ...] = ()
    area: Optional[int] = None
    bbox: Optional[tuple[int, int, int, int]] = None
    centroid: Optional[tuple[float, float]] = None
    mask_width: Optional[int] = None
    mask_height: Optional[int] = None
    model_name: Optional[str] = None
    model_version: Optional[str] = None
    checkpoint: Optional[str] = None
    backend: Optional[str] = None
    is_fallback: bool = False
    frame_generation: Optional[int] = None


@dataclass(frozen=True)
class AoiFramePresentationView:
    """A decoded AOI editor frame and its deterministic source timestamp."""

    frame: DecodedVideoFrame
    frame_time_us: int


@dataclass(frozen=True)
class AoiFramePlaybackSnapshotView:
    """Current shared-player state replayed without triggering overlay loads."""

    source: SceneVideoDescriptorView
    presentation: Optional[AoiFramePresentationView]
    playback_state: PlaybackState
    current_frame_index: int
    is_playing: bool
    playback_rate: float


@dataclass(frozen=True)
class AoiDefinitionView:
    aoi_id: str
    name: str
    description: str = ""
    color_hex: str = "#3B82F6"
    semantic_label: Optional[str] = None
    references: tuple[AoiReferenceView, ...] = ()
    variants: tuple[AoiVariantView, ...] = ()
    created_at_utc: str = ""
    updated_at_utc: str = ""
    enabled: bool = True
    parent_aoi_id: Optional[str] = None
    resolved_strategy: Optional[str] = None
    semantic_binding: Optional[AoiSemanticBindingView] = None


@dataclass(frozen=True)
class AoiAnchorView:
    aoi_id: str
    recording_id: str
    frame_idx: int
    mask_rle: str
    created_at_utc: str = ""
    variant_id: Optional[str] = None
    reference_role: Optional[str] = None
    reference_id: Optional[str] = None
    anchor_id: Optional[str] = None
    localization_method: Optional[str] = None
    localization_score: Optional[float] = None
    source_recording_id: Optional[str] = None
    source_frame_idx: Optional[int] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    video_identity_key: Optional[str] = None
    derived_from_anchor_id: Optional[str] = None
    reference_origin_source_id: Optional[str] = None
    reuse_reason: Optional[str] = None


@dataclass(frozen=True)
class AoiLocalizationCandidateView:
    """Best refined candidate selected by the backend localizer."""

    frame_idx: int
    bbox: tuple[int, int, int, int]
    appearance_score: float
    shape_score: float
    final_score: float
    mask_rle: str
    mask_area: int


@dataclass(frozen=True)
class AoiLocalizationResultView:
    """Independent localization result for one recording/AOI pair."""

    recording_id: str
    aoi_id: str
    status: str
    message: str
    source_recording_id: Optional[str] = None
    source_frame_idx: Optional[int] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    candidate: Optional[AoiLocalizationCandidateView] = None
    anchor: Optional[AoiAnchorView] = None
    error_code: Optional[str] = None


@dataclass(frozen=True)
class AoiLocalizationBatchView:
    """Structured batch result used by the AOI page/controller boundary."""

    project_id: str
    aoi_id: str
    source_recording_id: Optional[str]
    results: tuple[AoiLocalizationResultView, ...]
    backend: str = "DINOv2+SAM2"
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"


@dataclass(frozen=True)
class AoiWeightedMappingV3FixationView:
    """Display-ready V3 outcome for one complete fixation identity."""

    fixation_id: str
    status: str
    confidence: str
    reason: str
    aoi_id: Optional[str] = None
    display_label: str = "none"
    weighted_score: float = 0.0
    score_margin: float = 0.0
    support_frames: int = 0
    frame_start: int = 0
    frame_end: int = 0
    duration_frames: int = 0
    execution_status: str = "COMPLETED"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixation_id": self.fixation_id,
            "aoi_id": self.aoi_id,
            "display_label": self.display_label,
            "status": self.status,
            "confidence": self.confidence,
            "reason": self.reason,
            "weighted_score": self.weighted_score,
            "score_margin": self.score_margin,
            "support_frames": self.support_frames,
            "frame_start": self.frame_start,
            "frame_end": self.frame_end,
            "duration_frames": self.duration_frames,
            "execution_status": self.execution_status,
        }


@dataclass(frozen=True)
class AoiWeightedMappingV3RunView:
    """Application DTO for a V3 mapping run and its per-fixation outcomes."""

    run_id: str
    project_id: str
    recording_id: str
    status: str
    output_dir: str
    fixation_count: int
    matched_count: int
    ambiguous_count: int
    not_matched_count: int
    event_run_id: Optional[str] = None
    total_fixations: int = 0
    mean_geometry_score: float = 0.0
    high_confidence_count: int = 0
    medium_confidence_count: int = 0
    low_confidence_count: int = 0
    aoi_ids: tuple[str, ...] = ()
    aoi_counts: Mapping[str, int] = field(default_factory=dict)
    summary: Mapping[str, Any] = field(default_factory=dict)
    config_snapshot: Mapping[str, Any] = field(default_factory=dict)
    model_profile_id: str = "yolo_v3_stable"
    device_resolved: Optional[str] = None
    config_schema_version: str = "weighted_mapping_v3_config_v1"
    algorithm_version: str = "yolo_v3.0_stable"
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None
    reference_snapshot_id: Optional[str] = None
    reference_snapshot_sha256: Optional[str] = None
    results_csv_path: Optional[str] = None
    results_json_path: Optional[str] = None
    fixation_results_path: Optional[str] = None
    frame_index_csv_path: Optional[str] = None
    matches_csv_path: Optional[str] = None
    run_manifest_path: Optional[str] = None
    artifact_index_path: Optional[str] = None
    overlay_video_path: Optional[str] = None
    overlay_error: Optional[str] = None
    warning: Optional[str] = None
    error_code: Optional[str] = None
    message: str = ""
    fixations: tuple[AoiWeightedMappingV3FixationView, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "aoi_counts", _freeze_aoi_dto_value(self.aoi_counts))
        object.__setattr__(self, "summary", _freeze_aoi_dto_value(self.summary))
        object.__setattr__(self, "config_snapshot", _freeze_aoi_dto_value(self.config_snapshot))
        object.__setattr__(self, "aoi_ids", tuple(self.aoi_ids))
        object.__setattr__(self, "fixations", tuple(self.fixations))

    @property
    def base_run_id(self) -> str:
        return self.run_id

    @property
    def candidate_count(self) -> int:
        return self.matched_count + self.ambiguous_count + self.not_matched_count

    @property
    def per_aoi_counts(self) -> Mapping[str, int]:
        return self.aoi_counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "status": self.status,
            "output_dir": self.output_dir,
            "event_run_id": self.event_run_id,
            "total_fixations": self.total_fixations,
            "fixation_count": self.fixation_count,
            "matched_count": self.matched_count,
            "ambiguous_count": self.ambiguous_count,
            "not_matched_count": self.not_matched_count,
            "high_confidence_count": self.high_confidence_count,
            "medium_confidence_count": self.medium_confidence_count,
            "low_confidence_count": self.low_confidence_count,
            "aoi_ids": list(self.aoi_ids),
            "mean_geometry_score": self.mean_geometry_score,
            "aoi_counts": _thaw_aoi_dto_value(self.aoi_counts),
            "summary": _thaw_aoi_dto_value(self.summary),
            "config_snapshot": _thaw_aoi_dto_value(self.config_snapshot),
            "model_profile_id": self.model_profile_id,
            "device_resolved": self.device_resolved,
            "config_schema_version": self.config_schema_version,
            "algorithm_version": self.algorithm_version,
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
            "source_video_sha256": self.source_video_sha256,
            "transfer_run_id": self.transfer_run_id,
            "alignment_id": self.alignment_id,
            "event_projection_id": self.event_projection_id,
            "reference_snapshot_id": self.reference_snapshot_id,
            "reference_snapshot_sha256": self.reference_snapshot_sha256,
            "results_csv_path": self.results_csv_path,
            "results_json_path": self.results_json_path,
            "fixation_results_path": self.fixation_results_path,
            "frame_index_csv_path": self.frame_index_csv_path,
            "matches_csv_path": self.matches_csv_path,
            "run_manifest_path": self.run_manifest_path,
            "artifact_index_path": self.artifact_index_path,
            "overlay_video_path": self.overlay_video_path,
            "overlay_error": self.overlay_error,
            "warning": self.warning,
            "error_code": self.error_code,
            "message": self.message,
            "fixations": [fixation.to_dict() for fixation in self.fixations],
        }


@dataclass(frozen=True)
class AoiWeightedMappingV3PreflightView:
    """Validated, read-only inputs that the Page6 V3 action will consume."""

    ready: bool
    project_id: str
    recording_id: str
    analysis_source_id: str
    analysis_source_kind: str
    source_video_sha256: str
    event_run_id: Optional[str]
    transfer_run_id: Optional[str]
    alignment_id: Optional[str]
    event_projection_id: Optional[str]
    aoi_ids: tuple[str, ...]
    reference_count: int
    reference_scope_sha256: str
    fixation_count: int
    device_resolved: str
    prepared_scope: Mapping[str, Any] = field(default_factory=dict)
    message: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "aoi_ids", tuple(self.aoi_ids))
        object.__setattr__(self, "prepared_scope", _freeze_aoi_dto_value(self.prepared_scope))

    @property
    def aoi_count(self) -> int:
        return len(self.aoi_ids)

    def to_backend_scope(self) -> dict[str, Any]:
        """Return the immutable source/reference identity for V3 revalidation."""
        return _thaw_aoi_dto_value(self.prepared_scope)


@dataclass(frozen=True)
class AoiMappingReadinessView:
    """Light mapping-readiness verdict for the Page6 run-button gate.

    Declared-resource plus file-existence semantics only (no event parse, no
    CUDA, no hashing).  ``ready`` keeps the page's existing
    ``getattr(prepared, "ready", False)`` check working.
    """

    project_id: str
    recording_id: str
    ready: bool
    analysis_source_id: str = "original_scene"
    event_label: str = ""
    event_origin: str = "none"  # vendor_native | recomputed | none
    event_run_id: Optional[str] = None
    missing: tuple[Mapping[str, Any], ...] = ()
    revision: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "missing", _freeze_aoi_dto_value(self.missing))

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "ready": self.ready,
            "analysis_source_id": self.analysis_source_id,
            "event_label": self.event_label,
            "event_origin": self.event_origin,
            "event_run_id": self.event_run_id,
            "missing": [dict(item) for item in self.missing],
            "revision": int(self.revision),
        }


@dataclass(frozen=True)
class WeightedMappingV3SettingsView:
    """Application boundary for one stable V3 mapping settings snapshot.

    ``config_overrides`` exposes only the four supported Page6 controls.
    Device selection is pinned to CUDA for the ordinary Page6 Mapping action.
    """

    config_overrides: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.config_overrides, Mapping):
            raise ValueError("config_overrides must be a mapping")
        if any(not isinstance(key, str) for key in self.config_overrides):
            raise ValueError("config_overrides keys must be strings")
        allowed = {
            "coverage_mode",
            "spatial_shortlist_max_per_frame",
            "matched_score_minimum",
            "matched_margin_minimum",
        }
        unsupported = sorted(set(self.config_overrides) - allowed)
        if unsupported:
            raise ValueError(
                "Page6 V3 settings contain unsupported fields: "
                + ", ".join(unsupported)
            )
        # Copy caller-owned dictionaries so this immutable view is a stable
        # snapshot for a background task to capture at click time.
        object.__setattr__(
            self,
            "config_overrides",
            MappingProxyType(dict(self.config_overrides)),
        )

    def to_backend_config(self) -> dict[str, Any]:
        """Return V3 config overrides for strict V01 config validation."""

        return {"device": "cuda", **dict(self.config_overrides)}


@dataclass(frozen=True)
class AoiCompositeMappingSettingsView:
    """Application boundary view for composite AOI mapping settings snapshot."""

    coverage_mode: str = "slow"
    candidate_limit: int = 4
    reference_min_score: float = 0.60
    reference_lead_margin: float = 0.06
    pretrained_asset_id: str = "bdd100k_yolo26s_det"
    pretrained_revision: str = "main"
    pretrained_imgsz: int = 960
    pretrained_conf: float = 0.25
    pretrained_top_k: int = 3
    pretrained_geometry_mode: str = "BBOX_FALLBACK"
    pretrained_w_detector: float = 0.70
    pretrained_w_geometry: float = 0.30
    pretrained_min_score: float = 0.35
    pretrained_lead_margin: float = 0.05
    sample_export_enabled: bool = True
    config_overrides: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "config_overrides", _freeze_aoi_dto_value(self.config_overrides))

    def to_backend_config(self) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "coverage_mode": self.coverage_mode,
            "candidate_limit": int(self.candidate_limit),
            "reference_min_score": float(self.reference_min_score),
            "reference_lead_margin": float(self.reference_lead_margin),
            "pretrained_asset_id": str(self.pretrained_asset_id),
            "pretrained_revision": str(self.pretrained_revision),
            "pretrained_imgsz": int(self.pretrained_imgsz),
            "pretrained_conf": float(self.pretrained_conf),
            "pretrained_top_k": int(self.pretrained_top_k),
            "pretrained_geometry_mode": str(self.pretrained_geometry_mode),
            "pretrained_w_detector": float(self.pretrained_w_detector),
            "pretrained_w_geometry": float(self.pretrained_w_geometry),
            "pretrained_min_score": float(self.pretrained_min_score),
            "pretrained_lead_margin": float(self.pretrained_lead_margin),
            "sample_export_enabled": bool(self.sample_export_enabled),
        }
        if self.config_overrides:
            cfg.update(_thaw_aoi_dto_value(self.config_overrides))
        return cfg


@dataclass(frozen=True)
class AoiCompositePreflightView:
    """Preflight validation verdict and resolved binding scope for composite mapping."""

    ready: bool
    project_id: str
    recording_id: str
    analysis_source_id: str
    analysis_source_kind: str
    event_run_id: Optional[str]
    enabled_aoi_ids: tuple[str, ...] = ()
    required_strategies: tuple[str, ...] = ()
    model_asset_ids: tuple[str, ...] = ()
    blocking_errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    strategy_summary: str = ""
    prepared_scope: Mapping[str, Any] = field(default_factory=dict)
    message: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "enabled_aoi_ids", tuple(self.enabled_aoi_ids))
        object.__setattr__(self, "required_strategies", tuple(self.required_strategies))
        object.__setattr__(self, "model_asset_ids", tuple(self.model_asset_ids))
        object.__setattr__(self, "blocking_errors", tuple(self.blocking_errors))
        object.__setattr__(self, "warnings", tuple(self.warnings))
        object.__setattr__(self, "prepared_scope", _freeze_aoi_dto_value(self.prepared_scope))

    @property
    def aoi_count(self) -> int:
        return len(self.enabled_aoi_ids)

    def to_backend_scope(self) -> dict[str, Any]:
        return _thaw_aoi_dto_value(self.prepared_scope)


@dataclass(frozen=True)
class AoiCompositeFixationView:
    """Read-only view of a single fixation's attribution decision from composite mapping."""

    fixation_id: str
    primary_aoi_id: Optional[str] = None
    secondary_aoi_id: Optional[str] = None
    winning_strategy: Optional[str] = None
    assignment_status: str = "UNMAPPED"
    unmapped_reason: Optional[str] = None
    primary_score: Optional[float] = None
    primary_margin: Optional[float] = None
    display_label: str = "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixation_id": self.fixation_id,
            "primary_aoi_id": self.primary_aoi_id,
            "secondary_aoi_id": self.secondary_aoi_id,
            "winning_strategy": self.winning_strategy,
            "assignment_status": self.assignment_status,
            "unmapped_reason": self.unmapped_reason,
            "primary_score": self.primary_score,
            "primary_margin": self.primary_margin,
            "display_label": self.display_label,
        }


@dataclass(frozen=True)
class AoiCompositeRunView:
    """Application DTO for a composite AOI mapping run."""

    run_id: str
    project_id: str
    recording_id: str
    status: str
    output_dir: str
    event_run_id: Optional[str] = None
    total_fixations: int = 0
    fixation_count: int = 0
    matched_count: int = 0
    ambiguous_count: int = 0
    not_matched_count: int = 0
    aoi_ids: tuple[str, ...] = ()
    required_strategies: tuple[str, ...] = ()
    child_run_ids: Mapping[str, str] = field(default_factory=dict)
    summary_counts: Mapping[str, int] = field(default_factory=dict)
    artifact_index_path: Optional[str] = None
    fixation_results_path: Optional[str] = None
    sample_candidates_path: Optional[str] = None
    error_code: Optional[str] = None
    message: str = ""
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    fixations: tuple[AoiCompositeFixationView, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "aoi_ids", tuple(self.aoi_ids))
        object.__setattr__(self, "required_strategies", tuple(self.required_strategies))
        object.__setattr__(self, "child_run_ids", _freeze_aoi_dto_value(self.child_run_ids))
        object.__setattr__(self, "summary_counts", _freeze_aoi_dto_value(self.summary_counts))
        object.__setattr__(self, "fixations", tuple(self.fixations))

    @property
    def base_run_id(self) -> str:
        return self.run_id

    @property
    def candidate_count(self) -> int:
        return self.matched_count + self.ambiguous_count + self.not_matched_count


@dataclass(frozen=True)
class AoiMaskRevisionView:
    recording_id: str
    frame_idx: int
    aoi_id: str
    revision: int
    is_active: bool
    source: MaskSourceView
    mask_height: int
    mask_width: int
    rle_counts: str
    bbox: Optional[tuple[int, int, int, int]] = None
    centroid: Optional[tuple[float, float]] = None
    area: int = 0
    model_score_raw: Optional[float] = None
    parent_revision: Optional[int] = None
    run_id: Optional[str] = None
    variant_id: Optional[str] = None
    reference_role: Optional[str] = None
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class AoiReviewView:
    recording_id: str
    status: RecordingAoiStatusView
    issue_review_completed: bool
    full_review_completed: bool
    verified_at_utc: Optional[str] = None
    verified_by: Optional[str] = None
    verified_data_hash: Optional[str] = None
    mapping_lineage_revision_id: Optional[str] = None
    verification_id: Optional[str] = None
    current_data_revision: int = 0


@dataclass(frozen=True)
class TrackingRunView:
    run_id: str
    recording_id: str
    tracker: str
    start_frame: int
    end_frame: int
    anchor_frame: int
    aoi_ids: tuple[str, ...]
    created_at_utc: str
    # Immutable recording-level source pin carried through the mapping run.
    # ``original_scene`` is retained for old run artifacts and callers.
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class TrackerCapabilityView:
    tracker_id: str
    display_name: str
    backend: str
    checkpoint: Optional[str]
    model_version: Optional[str]
    device: Optional[str]
    supports_backward: bool
    supports_multi_object: bool
    reason: Optional[str] = None


@dataclass(frozen=True)
class TrackingReadinessView:
    recording_id: str
    aoi_id: str
    reference_type: Optional[str]
    reference_id: Optional[str]
    variant_id: Optional[str]
    anchor_id: Optional[str]
    anchor_frame_idx: Optional[int]
    anchor_frame_time_us: Optional[int]
    video_available: bool
    frame_count: Optional[int]
    tracker_available: bool
    tracker_reason: Optional[str]
    status: str
    blocking_reasons: tuple[str, ...] = ()
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    source_video_sha256: Optional[str] = None
    transfer_run_id: Optional[str] = None
    alignment_id: Optional[str] = None
    event_projection_id: Optional[str] = None


@dataclass(frozen=True)
class TrackingPreflightView:
    batch_id: str
    selected_recording_ids: tuple[str, ...]
    selected_aoi_ids: tuple[str, ...]
    rows: tuple[TrackingReadinessView, ...]
    can_start: bool
    blocking_reasons: tuple[str, ...] = ()
    analysis_source_ids_by_recording: tuple[tuple[str, str], ...] = ()




@dataclass(frozen=True)
class PhotoModelAoiView:
    """One photo AOI as the photo model sees it: its photo count and readiness state."""

    aoi_id: str
    name: str
    photo_count: int
    state: str


@dataclass(frozen=True)
class PhotoModelPreviewAoiView:
    """One AOI in a model preview: how often the model found it in the checked frames."""

    aoi_id: str
    name: str
    color_hex: str
    found: int


@dataclass(frozen=True)
class PhotoModelPreviewView:
    """Check frames of a trained photo model. ``image_paths`` are absolute JPEG paths."""

    recording_id: str
    frames_checked: int
    aois: tuple[PhotoModelPreviewAoiView, ...] = ()
    image_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class PhotoModelStatusView:
    """Photo model state for one project, with the pending preview when there is one."""

    project_id: str
    state: str
    aois: tuple[PhotoModelAoiView, ...] = ()
    active_revision_id: Optional[str] = None
    pending_revision_id: Optional[str] = None
    photo_count: int = 0
    estimated_seconds_min: int = 0
    estimated_seconds_max: int = 0
    preview: Optional[PhotoModelPreviewView] = None
