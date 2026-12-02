"""Contracts and data models for composite AOI mapping."""

from __future__ import annotations

from enum import StrEnum
from typing import (
    Any,
    Literal,
    Optional,
)
from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.application.aoi.models import SemanticAoiBinding
from headgaze_v01.application.aoi.photo_yolo.contracts import PhotoModelRef
from headgaze_v01.application.aoi.reference_resolution import ResolvedAoiReference


class AoiStrategyKind(StrEnum):
    """The execution strategy kind for an AOI binding."""

    REFERENCE_V3 = "REFERENCE_V3"
    CUSTOM_YOLO_SEG = "CUSTOM_YOLO_SEG"
    PRETRAINED_YOLO = "PRETRAINED_YOLO"


def strategy_priority(kind: AoiStrategyKind | str) -> int:
    """Return the arbitration priority tier (lower number = higher priority).

    Tier 10: Reference V3 (Frame AOI and legacy Photo reference)
    Tier 20: Custom YOLO Seg (Self-trained photo detector)
    Tier 30: Pretrained YOLO (Generic / driving pretrained detector)
    """
    kind_str = str(kind)
    if kind_str == AoiStrategyKind.REFERENCE_V3.value:
        return 10
    if kind_str == AoiStrategyKind.CUSTOM_YOLO_SEG.value:
        return 20
    if kind_str == AoiStrategyKind.PRETRAINED_YOLO.value:
        return 30
    return 99


class ResolvedAoiBinding(BaseModel):
    """Resolved execution binding for one AOI in a specific recording and source context."""

    model_config = ConfigDict(extra="forbid")

    aoi_id: str
    aoi_name: str
    variant_id: Optional[str] = None
    strategy_kind: AoiStrategyKind
    priority_tier: int = 10
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str = "original_scene"
    recording_id: Optional[str] = None
    resolved_reference: Optional[ResolvedAoiReference] = None
    semantic_binding: Optional[SemanticAoiBinding] = None
    status: str = "READY"
    parent_aoi_id: Optional[str] = None
    enabled: bool = True
    is_executable: bool = True


class CompositePreflight(BaseModel):
    """Result of preflight validation for a planned composite execution."""

    model_config = ConfigDict(extra="forbid")

    can_run: bool
    blocking_errors: tuple[str, ...] = Field(default_factory=tuple)
    warnings: tuple[str, ...] = Field(default_factory=tuple)
    enabled_bindings: tuple[ResolvedAoiBinding, ...] = Field(default_factory=tuple)
    excluded_bindings: tuple[dict[str, Any], ...] = Field(default_factory=tuple)
    required_strategies: tuple[AoiStrategyKind, ...] = Field(default_factory=tuple)
    model_asset_ids: tuple[str, ...] = Field(default_factory=tuple)


class CompositeMappingConfig(BaseModel):
    """Execution parameters for composite AOI mapping."""

    model_config = ConfigDict(extra="forbid")

    # These reach the V3 child runs (legacy_strategy_adapter.v3_child_config).
    # The defaults match WeightedMappingV3Config, so a run without explicit
    # settings gives the same result as before they were passed on.
    coverage_mode: Literal["slow", "medium", "fast"] = "slow"  # 25 %, 50 %, 100 %
    candidate_limit: int = Field(default=4, ge=1)
    # Applied by the composite on top of the V3 child run (see
    # legacy_strategy_adapter.apply_min_score_floor).  0.60 measured on
    # recording 790: Frame-AOI matches scoring 0.40-0.60 were almost all gazes
    # on the road / mirror / cluster, not on the reference object.
    reference_min_score: float = Field(default=0.60, ge=0.0, le=1.0)
    reference_lead_margin: float = Field(default=0.06, ge=0.0, le=1.0)
    # Photo YOLO cutoff: a photo AOI needs this mean score (0..1) to be MATCHED.
    # Not controlled by the V3 score settings on the Page.
    photo_yolo_min_score: float = Field(default=0.50, ge=0.0, le=1.0)
    pretrained_asset_id: str = "bdd100k_yolo26s_det"
    pretrained_revision: str = "main"
    pretrained_imgsz: int = 960
    pretrained_conf: float = 0.25
    # Detect only every k-th distinct frame per fixation; samples reuse the nearest detected frame.
    pretrained_frame_stride: int = Field(default=1, ge=1)
    # Frames sent to the detector per inference call.
    pretrained_batch_size: int = Field(default=8, ge=1)
    pretrained_top_k: int = 3
    pretrained_geometry_mode: str = "BBOX_FALLBACK"  # "BBOX_FALLBACK" | "SAM_REFINED"
    pretrained_w_detector: float = 0.70
    pretrained_w_geometry: float = 0.30
    pretrained_min_score: float = 0.35
    pretrained_lead_margin: float = 0.05
    # Ignore detections whose box covers more than this share of the frame.
    # Huge boxes are typically the ego vehicle's own interior detected as a
    # "car" (BDD100K has no class for the cabin/phone/HUD).  0 disables.
    pretrained_max_box_area_fraction: float = Field(default=0.35, ge=0.0, le=1.0)
    # Large boxes that touch the bottom edge (or >= 2 frame edges) are the
    # cabin/dashboard seen from a head-mounted camera, not a road vehicle.
    # 0 disables.
    pretrained_edge_box_area_fraction: float = Field(default=0.15, ge=0.0, le=1.0)
    pretrained_edge_margin_px: int = Field(default=8, ge=0)
    # Graded confidence: boxes larger than this share of the frame must reach
    # ``pretrained_large_box_min_conf``; smaller boxes keep ``pretrained_conf``.
    # 0 disables.
    pretrained_large_box_area_fraction: float = Field(default=0.10, ge=0.0, le=1.0)
    pretrained_large_box_min_conf: float = Field(default=0.70, ge=0.0, le=1.0)
    # Gaze-to-box spatial support: a Gaussian gaze-uncertainty kernel (same
    # form as the Frame-AOI saliency field).  "fixed_px" uses
    # ``pretrained_gaze_sigma_px`` (gaze + sync error, ~1.3 deg at 1080p);
    # "v3_roi" reuses the V3 saliency sigma (~73 px at 1080p, measured on
    # recording 790 to over-attach gazes on empty road next to vehicles);
    # "binary" keeps the legacy point-in-box test.
    pretrained_gaze_sigma_mode: str = "fixed_px"  # "fixed_px" | "v3_roi" | "binary"
    pretrained_gaze_sigma_px: float = Field(default=25.0, gt=0.0)
    pretrained_min_spatial_support: float = Field(default=0.50, ge=0.0, le=1.0)
    priority_policy: str = "reference_custom_pretrained_v1"
    sample_export_enabled: bool = True


class AoiExecutionPlan(BaseModel):
    """Frozen snapshot of planned execution for a composite mapping run."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str
    created_at_utc: str
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    event_run_id: Optional[str] = None
    library_hash: str
    config: CompositeMappingConfig
    bindings: tuple[ResolvedAoiBinding, ...] = Field(default_factory=tuple)
    excluded_reasons: dict[str, str] = Field(default_factory=dict)
    strategies: tuple[AoiStrategyKind, ...] = Field(default_factory=tuple)
    target_fixation_ids: tuple[str, ...] = Field(default_factory=tuple)
    # Frozen photo model revision used by CUSTOM_YOLO_SEG bindings; None when the plan has no photo AOI.
    photo_model: Optional[PhotoModelRef] = None


class StrategyFixationEvidence(BaseModel):
    """Fixation-level candidate evidence produced by one strategy."""

    model_config = ConfigDict(extra="forbid")

    fixation_key: tuple[str, str, str, str]  # (recording_id, analysis_source_id, event_run_id, fixation_id)
    strategy_kind: AoiStrategyKind
    aoi_id: str
    native_status: str  # MATCHED | NOT_MATCHED | AMBIGUOUS | UNAVAILABLE
    native_score: float = 0.0
    native_margin: float = 0.0
    support_frames: int = 0
    support_time_ms: float = 0.0
    candidate_object_ids: tuple[str, ...] = Field(default_factory=tuple)
    reason: str = ""
    geometry_kind: str = "BBOX_FALLBACK"
    analysis_source_id: str = "original_scene"
    model_asset_id: Optional[str] = None
    model_revision: Optional[str] = None
    raw_class: Optional[str] = None


class CompositeFixationDecision(BaseModel):
    """Final resolved attribution decision for a single target fixation."""

    model_config = ConfigDict(extra="forbid")

    fixation_id: str
    fixation_key: tuple[str, str, str, str]
    primary_aoi_id: Optional[str] = None
    secondary_aoi_id: Optional[str] = None
    winning_strategy: Optional[AoiStrategyKind] = None
    assignment_status: str = "UNMAPPED"  # MATCHED | UNMAPPED | AMBIGUOUS | UNAVAILABLE | NOT_PROCESSED
    unmapped_reason: Optional[str] = None
    primary_score: Optional[float] = None
    primary_margin: Optional[float] = None
    candidate_evidences: tuple[StrategyFixationEvidence, ...] = Field(default_factory=tuple)
    suppressed_evidences: tuple[StrategyFixationEvidence, ...] = Field(default_factory=tuple)


class CompositeMappingRun(BaseModel):
    """Durable manifest of a composite mapping execution."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    pipeline: str = "aoi_composite_v1"
    schema_version: int = 1
    run_role: str = "parent"
    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    event_run_id: Optional[str] = None
    status: str = "COMPLETED"  # COMPLETED | FAILED | CANCELLED
    created_at_utc: str
    completed_at_utc: Optional[str] = None
    plan_hash: str
    child_run_ids: dict[str, str] = Field(default_factory=dict)
    summary_counts: dict[str, int] = Field(default_factory=dict)
