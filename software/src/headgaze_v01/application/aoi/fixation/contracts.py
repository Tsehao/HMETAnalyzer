"""Versioned data contracts for fixation-driven AOI mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from math import isfinite
from types import MappingProxyType
from typing import (
    Any,
    ClassVar,
    Mapping,
)


@dataclass(frozen=True)
class WeightedMappingV3Config:
    """Immutable, validated stable-profile configuration for YOLO V3 mapping.

    Defaults are copied from the stable Test_Mapping YOLO V3 configuration
    and its explicitly declared V2 fusion constants.  Model files are named
    by asset ID so a production runtime can resolve them without embedding
    workstation paths in this contract.
    """

    PROFILE_ID: ClassVar[str] = "weighted_mapping_v3_stable"
    CONFIG_SCHEMA_VERSION: ClassVar[str] = "weighted_mapping_v3_config_v1"
    ALGORITHM_VERSION: ClassVar[str] = "yolo_v3.0_stable"

    # Runtime and model asset selection.  Asset IDs are resolved by the
    # production model registry; these are not filesystem paths.
    model_profile_id: str = "yolo_v3_stable"
    yolo_model_asset_id: str = "yolo26n-seg"
    dino_model_asset_id: str = "dinov2_vitb14"
    sam2_model_asset_id: str = "sam2.1_hiera_tiny"
    device: str = "auto"

    # P3 proposal generation and P1/P2 frame context.
    conf_threshold: float = 0.15
    enable_sam_fallback: bool = True
    gaze_fallback_distance_ratio: float = 0.25
    # Reference (Frame-AOI) candidate generation strategy.  ``saliency`` is the
    # historical fast path: candidates are gaze-centered saliency rings with
    # weight decaying outward from the fixation point, and no detector model is
    # involved.  ``yolo_sam`` runs the BDD-pretrained YOLO proposal stage with
    # gaze-conditioned SAM fallback per ROI (slower; detector classes decide
    # whether SAM fires).
    reference_candidate_mode: str = "saliency"
    coverage_mode: str = "slow"
    # Fixations with at most this many frames skip coverage subsampling and are
    # evaluated on every frame, and may match on a single supporting frame (see
    # short_fixation_matched_score_minimum): vendor event detection can
    # over-segment smooth pursuit into segments this short, and coverage
    # subsampling would otherwise make the matched_min_support_frames gate
    # unbeatable. 0 disables short-fixation handling.
    short_fixation_full_eval_max_frames: int = 4
    gaze_context_roi_ratio: float = 0.60
    spatial_shortlist_max_per_frame: int = 4
    spatial_shortlist_min_support: float = 0.03
    automatic_source_max_normalized_distance: float = 0.20
    automatic_source_diversity_max_per_frame: int = 1
    coarse_views: tuple[str, ...] = ("bbox", "context")
    lightglue_pairs_per_object: int = 2
    visual_weak_inliers: int = 8

    # Stable fixation saliency and DINO behavior.
    enable_fixation_saliency: bool = True
    dino_batch_size: int = 8
    # fp16 runs DINO under CUDA autocast; CPU stays fp32. SuperPoint/LightGlue
    # stay fp32: in fp16 they changed 8 of 300 final matches on recording 790.
    dino_precision: str = "fp16"
    saliency_sigma_min_ratio: float = 0.05
    saliency_sigma_max_ratio: float = 0.35
    saliency_core_radius_ratio: float = 0.08
    saliency_uncertainty_floor_px: float = 12.0
    focus_background_blur_ksize: int = 31
    focus_background_attenuation: float = 0.85
    weighted_inlier_mass_threshold: float = 6.0
    weighted_inlier_ratio_threshold: float = 0.20
    saliency_attribution_min_center_mass: float = 0.10
    geometry_skip_peak_saliency_threshold: float = 0.10

    # Stable evidence routing and bounded LightGlue rescue.
    enable_lightglue: bool = True
    profile_lightglue_steps: bool = False
    skip_dino_cosine: float = 0.45
    skip_dino_margin: float = 0.15
    skip_spatial_support: float = 0.50
    competitor_spatial_ratio: float = 0.50
    defer_dino_cosine: float = 0.10
    defer_dino_margin: float = 0.03
    geometry_view_policy: str = "bbox_then_context"
    max_deferred_candidates_per_frame: int = 1
    max_deferred_candidates_per_fixation: int = 2
    max_rescue_rounds: int = 1
    reference_union_top_k: int = 2
    confidence_min_consistent_frames: int = 2
    sparse_geometry_medium_threshold: float = 0.40
    sparse_geometry_high_threshold: float = 0.70
    retrieval_cosine_score_weight: float = 0.70
    retrieval_margin_score_weight: float = 0.30
    dino_score_cosine_floor: float = 0.10
    dino_score_cosine_full: float = 0.55
    dino_score_margin_floor: float = 0.03
    dino_score_margin_full: float = 0.25
    evidence_source_presence_floor: float = 0.05
    lightglue_weighted_mass_zero_ratio: float = 0.50
    lightglue_weighted_mass_full_ratio: float = 2.0
    lightglue_weighted_mass_score_weight: float = 0.70
    lightglue_weighted_ratio_score_weight: float = 0.30
    geometry_conflict_mass_ratio: float = 1.50
    geometry_conflict_mass_delta: float = 4.0
    strong_geometry_support_threshold: float = 0.80

    # V2 P6/P7 weighted-object-evidence and confidence constants used by V3.
    # The text-image retrieval source was removed; DINO absorbs its evidence
    # mass so the identity score keeps the same [0, 1] scale the thresholds
    # were calibrated against.
    dino_evidence_weight: float = 0.70
    lightglue_evidence_weight: float = 0.30
    spatial_support_floor: float = 0.35
    object_identity_min_sources: int = 2
    frame_score_minimum: float = 0.18
    matched_score_minimum: float = 0.40
    matched_margin_minimum: float = 0.06
    matched_min_support_frames: int = 2
    # Short fixations (see WeightedMappingV3Config.short_fixation_full_eval_max_frames)
    # may satisfy the support gate with a single frame, but that frame must
    # clear this raised score bar instead of matched_score_minimum.
    short_fixation_matched_score_minimum: float = 0.55
    ambiguous_margin_maximum: float = 0.03
    lightglue_zero_support_fraction: float = 0.50
    lightglue_full_support_multiplier: float = 2.0
    lightglue_ratio_floor: float = 0.10
    lightglue_ratio_full: float = 0.60
    lightglue_count_weight: float = 0.70
    lightglue_ratio_weight: float = 0.30
    geometry_source_minimum: float = 0.20
    geometry_confidence_medium: float = 0.40
    geometry_confidence_high: float = 0.70

    # Production-output controls.  Diagnostics and overlay generation do not
    # affect decisions; image-heavy output is disabled for software runs.
    include_per_fixation_diagnostics: bool = False
    include_timing_details: bool = False
    generate_overlay: bool = False
    overlay_mode: str = "clean"

    def __post_init__(self) -> None:
        for name in (
            "model_profile_id",
            "yolo_model_asset_id",
            "dino_model_asset_id",
            "sam2_model_asset_id",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
            if name.endswith("asset_id") and any(char in value for char in "\\/:"):
                raise ValueError(f"{name} must be an asset ID, not a filesystem path")

        if not isinstance(self.device, str) or self.device not in {
            "auto",
            "cuda",
            "cpu",
            "mps",
        }:
            raise ValueError("device must be one of: auto, cuda, cpu, mps")
        if not isinstance(self.coverage_mode, str) or self.coverage_mode not in {
            "fast",
            "medium",
            "slow",
        }:
            raise ValueError("coverage_mode must be one of: fast, medium, slow")
        if not isinstance(self.reference_candidate_mode, str) or self.reference_candidate_mode not in {
            "saliency",
            "yolo_sam",
        }:
            raise ValueError("reference_candidate_mode must be one of: saliency, yolo_sam")
        if not isinstance(self.overlay_mode, str) or self.overlay_mode not in {
            "clean",
            "debug",
        }:
            raise ValueError("overlay_mode must be one of: clean, debug")
        if (
            not isinstance(self.geometry_view_policy, str)
            or self.geometry_view_policy != "bbox_then_context"
        ):
            raise ValueError("geometry_view_policy must be 'bbox_then_context'")
        if not isinstance(self.coarse_views, (tuple, list)):
            raise ValueError("coarse_views must be a sequence of supported views")
        if isinstance(self.coarse_views, list):
            object.__setattr__(self, "coarse_views", tuple(self.coarse_views))
        if not self.coarse_views or any(
            not isinstance(view, str) or view not in {"bbox", "context"}
            for view in self.coarse_views
        ):
            raise ValueError("coarse_views must contain bbox and/or context")
        if len(set(self.coarse_views)) != len(self.coarse_views):
            raise ValueError("coarse_views must not contain duplicates")

        for name in (
            "enable_sam_fallback",
            "enable_fixation_saliency",
            "enable_lightglue",
            "profile_lightglue_steps",
            "include_per_fixation_diagnostics",
            "include_timing_details",
            "generate_overlay",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")

        int_ranges = {
            "spatial_shortlist_max_per_frame": (1, None),
            "automatic_source_diversity_max_per_frame": (0, None),
            "lightglue_pairs_per_object": (1, None),
            "visual_weak_inliers": (0, None),
            "dino_batch_size": (1, 8),
            "focus_background_blur_ksize": (1, None),
            "max_deferred_candidates_per_frame": (0, None),
            "max_deferred_candidates_per_fixation": (0, None),
            "max_rescue_rounds": (0, None),
            "reference_union_top_k": (1, None),
            "confidence_min_consistent_frames": (1, None),
            "object_identity_min_sources": (1, 3),
            "matched_min_support_frames": (1, None),
            "short_fixation_full_eval_max_frames": (0, None),
        }
        for name, (minimum, maximum) in int_ranges.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
            if value < minimum or (maximum is not None and value > maximum):
                limit = f"[{minimum}, {maximum}]" if maximum is not None else f">= {minimum}"
                raise ValueError(f"{name} must be in {limit}")
        if self.dino_precision not in {"fp16", "fp32"}:
            raise ValueError("dino_precision must be one of: fp16, fp32")
        if self.dino_batch_size not in {1, 2, 4, 6, 8}:
            raise ValueError("dino_batch_size must be one of: 1, 2, 4, 6, 8")
        if self.focus_background_blur_ksize % 2 == 0:
            raise ValueError("focus_background_blur_ksize must be odd")

        unit_interval_fields = (
            "conf_threshold",
            "gaze_fallback_distance_ratio",
            "gaze_context_roi_ratio",
            "spatial_shortlist_min_support",
            "automatic_source_max_normalized_distance",
            "focus_background_attenuation",
            "weighted_inlier_ratio_threshold",
            "saliency_attribution_min_center_mass",
            "geometry_skip_peak_saliency_threshold",
            "skip_spatial_support",
            "spatial_support_floor",
            "frame_score_minimum",
            "matched_score_minimum",
            "matched_margin_minimum",
            "short_fixation_matched_score_minimum",
            "ambiguous_margin_maximum",
            "lightglue_zero_support_fraction",
            "lightglue_ratio_floor",
            "lightglue_ratio_full",
            "lightglue_count_weight",
            "lightglue_ratio_weight",
            "geometry_source_minimum",
            "geometry_confidence_medium",
            "geometry_confidence_high",
            "sparse_geometry_medium_threshold",
            "sparse_geometry_high_threshold",
            "saliency_core_radius_ratio",
            "dino_score_cosine_floor",
            "dino_score_cosine_full",
            "evidence_source_presence_floor",
            "lightglue_weighted_mass_zero_ratio",
            "retrieval_cosine_score_weight",
            "retrieval_margin_score_weight",
            "lightglue_weighted_mass_score_weight",
            "lightglue_weighted_ratio_score_weight",
            "strong_geometry_support_threshold",
        )
        for name in unit_interval_fields:
            self._validate_number(name, minimum=0.0, maximum=1.0)

        cosine_fields = (
            "skip_dino_cosine",
            "defer_dino_cosine",
        )
        for name in cosine_fields:
            self._validate_number(name, minimum=-1.0, maximum=1.0)

        nonnegative_fields = (
            "skip_dino_margin",
            "defer_dino_margin",
            "competitor_spatial_ratio",
            "saliency_sigma_min_ratio",
            "saliency_sigma_max_ratio",
            "weighted_inlier_mass_threshold",
            "lightglue_full_support_multiplier",
            "saliency_uncertainty_floor_px",
            "dino_score_margin_floor",
            "dino_score_margin_full",
            "lightglue_weighted_mass_full_ratio",
            "geometry_conflict_mass_ratio",
            "geometry_conflict_mass_delta",
        )
        for name in nonnegative_fields:
            self._validate_number(name, minimum=0.0)
        for name in (
            "saliency_sigma_min_ratio",
            "saliency_sigma_max_ratio",
            "lightglue_full_support_multiplier",
            "saliency_core_radius_ratio",
            "saliency_uncertainty_floor_px",
            "dino_score_cosine_floor",
            "dino_score_cosine_full",
            "dino_score_margin_floor",
            "dino_score_margin_full",
            "lightglue_weighted_mass_full_ratio",
            "geometry_conflict_mass_ratio",
        ):
            if getattr(self, name) <= 0.0:
                raise ValueError(f"{name} must be greater than 0")
        for name in (
            "skip_dino_margin",
            "defer_dino_margin",
        ):
            self._validate_number(name, minimum=0.0, maximum=2.0)

        for name in (
            "dino_evidence_weight",
            "lightglue_evidence_weight",
        ):
            self._validate_number(name, minimum=0.0, maximum=1.0)
        weight_sum = (
            self.dino_evidence_weight
            + self.lightglue_evidence_weight
        )
        if abs(weight_sum - 1.0) > 1e-4:
            raise ValueError(f"Evidence weights must sum to 1.0, got {weight_sum}")

        if self.saliency_sigma_min_ratio > self.saliency_sigma_max_ratio:
            raise ValueError("saliency_sigma_min_ratio must be <= saliency_sigma_max_ratio")
        if self.defer_dino_cosine > self.skip_dino_cosine:
            raise ValueError("defer_dino_cosine must be <= skip_dino_cosine")
        if self.defer_dino_margin > self.skip_dino_margin:
            raise ValueError("defer_dino_margin must be <= skip_dino_margin")
        if self.lightglue_ratio_floor > self.lightglue_ratio_full:
            raise ValueError("lightglue_ratio_floor must be <= lightglue_ratio_full")
        if abs(self.lightglue_count_weight + self.lightglue_ratio_weight - 1.0) > 1e-4:
            raise ValueError("LightGlue count and ratio weights must sum to 1.0")
        if abs(self.retrieval_cosine_score_weight + self.retrieval_margin_score_weight - 1.0) > 1e-4:
            raise ValueError("Retrieval cosine and margin weights must sum to 1.0")
        if abs(self.lightglue_weighted_mass_score_weight + self.lightglue_weighted_ratio_score_weight - 1.0) > 1e-4:
            raise ValueError("Weighted LightGlue mass and ratio weights must sum to 1.0")
        if self.dino_score_cosine_floor >= self.dino_score_cosine_full:
            raise ValueError("dino_score_cosine_floor must be less than dino_score_cosine_full")
        if self.dino_score_margin_floor >= self.dino_score_margin_full:
            raise ValueError("dino_score_margin_floor must be less than dino_score_margin_full")
        if self.lightglue_weighted_mass_zero_ratio >= self.lightglue_weighted_mass_full_ratio:
            raise ValueError("lightglue_weighted_mass_zero_ratio must be less than lightglue_weighted_mass_full_ratio")
        if self.weighted_inlier_ratio_threshold >= self.lightglue_ratio_full:
            raise ValueError("weighted_inlier_ratio_threshold must be less than lightglue_ratio_full")
        if self.geometry_confidence_medium > self.geometry_confidence_high:
            raise ValueError("geometry_confidence_medium must be <= geometry_confidence_high")
        if self.sparse_geometry_medium_threshold > self.sparse_geometry_high_threshold:
            raise ValueError("sparse_geometry_medium_threshold must be <= sparse_geometry_high_threshold")

    def _validate_number(
        self,
        name: str,
        *,
        minimum: float,
        maximum: float | None = None,
    ) -> None:
        value = getattr(self, name)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(float(value))
        ):
            raise ValueError(f"{name} must be a finite number")
        if value < minimum or (maximum is not None and value > maximum):
            limit = f"[{minimum}, {maximum}]" if maximum is not None else f">= {minimum}"
            raise ValueError(f"{name} must be in {limit}")

    @classmethod
    def from_value(cls, value: object | None) -> "WeightedMappingV3Config":
        """Build V3 config from its typed value or strict serialized mapping."""
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("WeightedMappingV3Config must be a mapping or config object")

        metadata = {
            "profile_id": cls.PROFILE_ID,
            "config_schema_version": cls.CONFIG_SCHEMA_VERSION,
            "algorithm_version": cls.ALGORITHM_VERSION,
        }
        payload: dict[str, Any] = {}
        valid = {item.name for item in fields(cls) if item.init}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("WeightedMappingV3Config keys must be strings")
            if key in metadata:
                if item != metadata[key]:
                    raise ValueError(f"{key} does not match the stable V3 profile")
                continue
            if key not in valid:
                raise ValueError(f"Unknown WeightedMappingV3Config field: {key}")
            payload[key] = item
        if "coarse_views" in payload and isinstance(payload["coarse_views"], list):
            payload["coarse_views"] = tuple(payload["coarse_views"])
        return cls(**payload)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready config snapshot including stable version IDs."""
        payload = asdict(self)
        payload["coarse_views"] = list(self.coarse_views)
        payload.update(
            profile_id=self.PROFILE_ID,
            config_schema_version=self.CONFIG_SCHEMA_VERSION,
            algorithm_version=self.ALGORITHM_VERSION,
        )
        return payload


def _freeze_v3_json_value(value: Any, *, field_name: str) -> Any:
    """Copy JSON-like payloads into immutable mappings/tuples."""
    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{field_name} mapping keys must be strings")
            frozen[key] = _freeze_v3_json_value(item, field_name=field_name)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_v3_json_value(item, field_name=field_name) for item in value)
    if isinstance(value, (set, frozenset)):
        raise ValueError(f"{field_name} must not contain unordered sets")
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{field_name} numbers must be finite")
        return value
    scalar = getattr(value, "item", None)
    if callable(scalar):
        return _freeze_v3_json_value(scalar(), field_name=field_name)
    raise ValueError(f"{field_name} must contain only JSON-compatible values")


def _thaw_v3_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_v3_json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_v3_json_value(item) for item in value]
    return value


def _v3_identifier(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _v3_optional_identifier(name: str, value: Any) -> str | None:
    return None if value is None else _v3_identifier(name, value)


def _validate_v3_source(analysis_source_id: Any, analysis_source_kind: Any) -> tuple[str, str]:
    source_id = _v3_identifier("analysis_source_id", analysis_source_id)
    expected_kind = "original_scene" if source_id == "original_scene" else "synced_external"
    source_kind = expected_kind if analysis_source_kind is None else _v3_identifier(
        "analysis_source_kind", analysis_source_kind
    )
    if source_kind not in {"original_scene", "synced_external"}:
        raise ValueError("analysis_source_kind must be original_scene or synced_external")
    if source_kind != expected_kind:
        raise ValueError("analysis_source_kind does not match analysis_source_id")
    return source_id, source_kind


def _v3_nonnegative_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _v3_finite_number(name: str, value: Any, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return number


@dataclass(frozen=True)
class WeightedMappingV3Request:
    """Validated immutable scope and configuration for one stable V3 run."""

    project_id: str
    recording_id: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str | None = None
    event_run_id: str | None = None
    aoi_ids: tuple[str, ...] | None = None
    fixation_ids: tuple[str | int, ...] | None = None
    frame_range: tuple[int, int] | None = None
    config: WeightedMappingV3Config | Mapping[str, Any] = field(
        default_factory=WeightedMappingV3Config
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "project_id", _v3_identifier("project_id", self.project_id))
        object.__setattr__(self, "recording_id", _v3_identifier("recording_id", self.recording_id))
        source_id, source_kind = _validate_v3_source(
            self.analysis_source_id, self.analysis_source_kind
        )
        object.__setattr__(self, "analysis_source_id", source_id)
        object.__setattr__(self, "analysis_source_kind", source_kind)
        object.__setattr__(
            self, "event_run_id", _v3_optional_identifier("event_run_id", self.event_run_id)
        )
        if self.aoi_ids is not None:
            if isinstance(self.aoi_ids, (str, bytes)):
                raise ValueError("aoi_ids must be a sequence of AOI IDs")
            try:
                raw_aoi_ids = tuple(self.aoi_ids)
            except TypeError as exc:
                raise ValueError("aoi_ids must be a sequence of AOI IDs") from exc
            if not raw_aoi_ids:
                raise ValueError("aoi_ids must not be empty when provided")
            clean_aoi_ids: list[str] = []
            seen_aoi_ids: set[str] = set()
            for value in raw_aoi_ids:
                aoi_id = _v3_identifier("aoi_ids entry", value)
                if aoi_id in seen_aoi_ids:
                    raise ValueError(f"aoi_ids contains duplicate ID: {aoi_id}")
                seen_aoi_ids.add(aoi_id)
                clean_aoi_ids.append(aoi_id)
            object.__setattr__(self, "aoi_ids", tuple(clean_aoi_ids))

        if self.fixation_ids is not None:
            if isinstance(self.fixation_ids, (str, bytes)):
                raise ValueError("fixation_ids must be a sequence of fixation IDs")
            try:
                raw_ids = tuple(self.fixation_ids)
            except TypeError as exc:
                raise ValueError("fixation_ids must be a sequence of fixation IDs") from exc
            if not raw_ids:
                raise ValueError("fixation_ids must not be empty when provided")
            clean_ids: list[str | int] = []
            seen: set[str] = set()
            for value in raw_ids:
                if isinstance(value, bool):
                    raise ValueError("fixation IDs must be strings or non-negative integers")
                if isinstance(value, int):
                    if value < 0:
                        raise ValueError("fixation IDs must be non-negative")
                    normalized: str | int = value
                elif isinstance(value, str) and value.strip():
                    normalized = value.strip()
                else:
                    raise ValueError("fixation IDs must be non-empty strings or non-negative integers")
                duplicate_key = str(normalized)
                if duplicate_key in seen:
                    raise ValueError(f"fixation_ids contains duplicate ID: {duplicate_key}")
                seen.add(duplicate_key)
                clean_ids.append(normalized)
            object.__setattr__(self, "fixation_ids", tuple(clean_ids))

        if self.frame_range is not None:
            if not isinstance(self.frame_range, (list, tuple)) or len(self.frame_range) != 2:
                raise ValueError("frame_range must be a (start, end) pair")
            start = _v3_nonnegative_int("frame_range start", self.frame_range[0])
            end = _v3_nonnegative_int("frame_range end", self.frame_range[1])
            if end < start:
                raise ValueError("frame_range end must be >= start")
            object.__setattr__(self, "frame_range", (start, end))

        object.__setattr__(self, "config", WeightedMappingV3Config.from_value(self.config))

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
            "event_run_id": self.event_run_id,
            "aoi_ids": list(self.aoi_ids) if self.aoi_ids is not None else None,
            "fixation_ids": list(self.fixation_ids) if self.fixation_ids is not None else None,
            "frame_range": list(self.frame_range) if self.frame_range is not None else None,
            "config": self.config.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class WeightedMappingV3PreparedScope:
    """Read-only source, fixation, reference, and device facts for one run."""

    project_id: str
    recording_id: str
    analysis_source_id: str
    analysis_source_kind: str
    source_video_sha256: str
    event_run_id: str | None
    transfer_run_id: str | None
    alignment_id: str | None
    event_projection_id: str | None
    aoi_ids: tuple[str, ...]
    reference_count: int
    reference_scope_sha256: str
    fixation_count: int
    device_resolved: str

    def __post_init__(self) -> None:
        for name in (
            "project_id",
            "recording_id",
            "analysis_source_id",
            "analysis_source_kind",
            "source_video_sha256",
            "device_resolved",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
            object.__setattr__(self, name, value.strip())
        object.__setattr__(self, "aoi_ids", tuple(str(value).strip() for value in self.aoi_ids))
        if not self.aoi_ids or any(not value for value in self.aoi_ids):
            raise ValueError("prepared V3 scope must contain at least one AOI ID")
        if self.reference_count < 1 or self.fixation_count < 1:
            raise ValueError("prepared V3 scope requires at least one reference and fixation")
        if not isinstance(self.reference_scope_sha256, str) or not self.reference_scope_sha256.strip():
            raise ValueError("reference_scope_sha256 must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
            "source_video_sha256": self.source_video_sha256,
            "event_run_id": self.event_run_id,
            "transfer_run_id": self.transfer_run_id,
            "alignment_id": self.alignment_id,
            "event_projection_id": self.event_projection_id,
            "aoi_ids": list(self.aoi_ids),
            "reference_count": self.reference_count,
            "reference_scope_sha256": self.reference_scope_sha256,
            "fixation_count": self.fixation_count,
            "device_resolved": self.device_resolved,
        }


@dataclass(frozen=True)
class WeightedMappingV3FixationResult:
    """Stable V3 decision row, including the AOI identity and display label."""

    fixation_id: str
    final_label: str
    final_status: str
    final_confidence: str
    final_reason: str
    weighted_mean_score: float
    weighted_top_aoi: str
    weighted_runner_up_aoi: str
    weighted_score_margin: float
    weighted_support_frames: int
    mean_geometry_score: float
    median_geometry_score: float
    max_geometry_score: float
    geometry_support_frames: int
    strong_geometry_frame_count: int
    frame_start: int
    frame_end: int
    duration_frames: int
    aoi_id: str | None = None
    display_label: str = "none"
    weighted_top_aoi_id: str | None = None
    weighted_runner_up_aoi_id: str | None = None
    execution_status: str = "COMPLETED"
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str | None = None
    event_run_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("fixation_id", "final_label", "final_reason", "weighted_top_aoi", "weighted_runner_up_aoi"):
            object.__setattr__(self, name, _v3_identifier(name, getattr(self, name)))
        if not isinstance(self.final_status, str) or self.final_status not in {
            "MATCHED", "AMBIGUOUS", "NOT_MATCHED"
        }:
            raise ValueError("final_status must be MATCHED, AMBIGUOUS or NOT_MATCHED")
        if not isinstance(self.final_confidence, str) or self.final_confidence not in {
            "HIGH", "MEDIUM", "LOW"
        }:
            raise ValueError("final_confidence must be HIGH, MEDIUM or LOW")
        display_label = _v3_identifier("display_label", self.display_label)
        aoi_id = _v3_optional_identifier("aoi_id", self.aoi_id)
        if self.final_status in {"MATCHED", "AMBIGUOUS"} and (aoi_id is None or display_label == "none"):
            raise ValueError("MATCHED and AMBIGUOUS results require aoi_id and display_label")
        object.__setattr__(self, "aoi_id", aoi_id)
        object.__setattr__(self, "display_label", display_label)
        object.__setattr__(
            self, "weighted_top_aoi_id", _v3_optional_identifier("weighted_top_aoi_id", self.weighted_top_aoi_id)
        )
        object.__setattr__(
            self,
            "weighted_runner_up_aoi_id",
            _v3_optional_identifier("weighted_runner_up_aoi_id", self.weighted_runner_up_aoi_id),
        )
        source_id, source_kind = _validate_v3_source(
            self.analysis_source_id, self.analysis_source_kind
        )
        object.__setattr__(self, "analysis_source_id", source_id)
        object.__setattr__(self, "analysis_source_kind", source_kind)
        object.__setattr__(
            self, "event_run_id", _v3_optional_identifier("event_run_id", self.event_run_id)
        )
        execution_status = _v3_identifier("execution_status", self.execution_status).upper()
        if execution_status not in {"COMPLETED", "FAILED", "CANCELLED", "SKIPPED"}:
            raise ValueError("execution_status must be COMPLETED, FAILED, CANCELLED or SKIPPED")
        object.__setattr__(self, "execution_status", execution_status)
        for name in (
            "weighted_mean_score", "weighted_score_margin", "mean_geometry_score",
            "median_geometry_score", "max_geometry_score",
        ):
            object.__setattr__(self, name, _v3_finite_number(name, getattr(self, name), minimum=0.0))
        for name in (
            "weighted_support_frames", "geometry_support_frames", "strong_geometry_frame_count",
            "frame_start", "frame_end", "duration_frames",
        ):
            object.__setattr__(self, name, _v3_nonnegative_int(name, getattr(self, name)))
        if self.frame_end < self.frame_start:
            raise ValueError("frame_end must be >= frame_start")

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixation_id": self.fixation_id,
            "aoi_id": self.aoi_id,
            "display_label": self.display_label,
            "final_label": self.final_label,
            "final_status": self.final_status,
            "final_confidence": self.final_confidence,
            "final_reason": self.final_reason,
            "weighted_mean_score": self.weighted_mean_score,
            "weighted_top_aoi": self.weighted_top_aoi,
            "weighted_top_aoi_id": self.weighted_top_aoi_id,
            "weighted_runner_up_aoi": self.weighted_runner_up_aoi,
            "weighted_runner_up_aoi_id": self.weighted_runner_up_aoi_id,
            "weighted_score_margin": self.weighted_score_margin,
            "weighted_support_frames": self.weighted_support_frames,
            "mean_geometry_score": self.mean_geometry_score,
            "median_geometry_score": self.median_geometry_score,
            "max_geometry_score": self.max_geometry_score,
            "geometry_support_frames": self.geometry_support_frames,
            "strong_geometry_frame_count": self.strong_geometry_frame_count,
            "frame_start": self.frame_start,
            "frame_end": self.frame_end,
            "duration_frames": self.duration_frames,
            "execution_status": self.execution_status,
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
            "event_run_id": self.event_run_id,
        }


@dataclass(frozen=True)
class WeightedMappingV3Run:
    """Immutable V3 run summary with source lineage and published artifact paths."""

    run_id: str
    project_id: str
    recording_id: str
    status: str
    output_dir: str
    analysis_source_id: str = "original_scene"
    analysis_source_kind: str | None = None
    event_run_id: str | None = None
    total_fixations: int = 0
    fixation_count: int = 0
    matched_count: int = 0
    ambiguous_count: int = 0
    not_matched_count: int = 0
    mean_geometry_score: float = 0.0
    high_confidence_count: int = 0
    medium_confidence_count: int = 0
    low_confidence_count: int = 0
    aoi_ids: tuple[str, ...] = ()
    per_aoi_counts: Mapping[str, int] = field(default_factory=dict)
    summary: Mapping[str, Any] = field(default_factory=dict)
    runtime_seconds: float = 0.0
    model_profile_id: str = "yolo_v3_stable"
    device_resolved: str | None = None
    config_schema_version: str = WeightedMappingV3Config.CONFIG_SCHEMA_VERSION
    algorithm_version: str = WeightedMappingV3Config.ALGORITHM_VERSION
    config_snapshot: Mapping[str, Any] = field(default_factory=lambda: WeightedMappingV3Config().to_dict())
    source_video_sha256: str | None = None
    transfer_run_id: str | None = None
    alignment_id: str | None = None
    event_projection_id: str | None = None
    reference_snapshot_id: str | None = None
    reference_snapshot_sha256: str | None = None
    results_csv_path: str | None = None
    results_json_path: str | None = None
    fixation_results_path: str | None = None
    frame_index_csv_path: str | None = None
    matches_csv_path: str | None = None
    run_manifest_path: str | None = None
    artifact_index_path: str | None = None
    overlay_video_path: str | None = None
    overlay_error: str | None = None
    warning: str | None = None
    error_code: str | None = None
    message: str = ""
    fixations: tuple[WeightedMappingV3FixationResult, ...] = ()

    def __post_init__(self) -> None:
        for name in ("run_id", "project_id", "recording_id", "output_dir", "model_profile_id"):
            object.__setattr__(self, name, _v3_identifier(name, getattr(self, name)))
        source_id, source_kind = _validate_v3_source(
            self.analysis_source_id, self.analysis_source_kind
        )
        object.__setattr__(self, "analysis_source_id", source_id)
        object.__setattr__(self, "analysis_source_kind", source_kind)
        object.__setattr__(self, "event_run_id", _v3_optional_identifier("event_run_id", self.event_run_id))
        if not isinstance(self.status, str) or self.status not in {
            "COMPLETED", "FAILED", "CANCELLED"
        }:
            raise ValueError("status must be COMPLETED, FAILED or CANCELLED")
        if self.config_schema_version != WeightedMappingV3Config.CONFIG_SCHEMA_VERSION:
            raise ValueError("config_schema_version does not match stable V3")
        if self.algorithm_version != WeightedMappingV3Config.ALGORITHM_VERSION:
            raise ValueError("algorithm_version does not match stable V3")
        config = WeightedMappingV3Config.from_value(self.config_snapshot)
        object.__setattr__(
            self, "config_snapshot", _freeze_v3_json_value(config.to_dict(), field_name="config_snapshot")
        )
        object.__setattr__(
            self, "summary", _freeze_v3_json_value(self.summary, field_name="summary")
        )

        for name in (
            "total_fixations", "fixation_count", "matched_count", "ambiguous_count",
            "not_matched_count", "high_confidence_count", "medium_confidence_count",
            "low_confidence_count",
        ):
            object.__setattr__(self, name, _v3_nonnegative_int(name, getattr(self, name)))
        if isinstance(self.aoi_ids, (str, bytes)):
            raise ValueError("aoi_ids must be a sequence of AOI IDs")
        try:
            raw_aoi_ids = tuple(self.aoi_ids)
        except TypeError as exc:
            raise ValueError("aoi_ids must be a sequence of AOI IDs") from exc
        clean_aoi_ids = tuple(_v3_identifier("aoi_ids entry", value) for value in raw_aoi_ids)
        if len(set(clean_aoi_ids)) != len(clean_aoi_ids):
            raise ValueError("aoi_ids must not contain duplicates")
        object.__setattr__(self, "aoi_ids", clean_aoi_ids)
        if self.total_fixations == 0 and self.fixation_count:
            object.__setattr__(self, "total_fixations", self.fixation_count)
        elif self.fixation_count == 0 and self.total_fixations:
            object.__setattr__(self, "fixation_count", self.total_fixations)
        object.__setattr__(
            self, "mean_geometry_score", _v3_finite_number("mean_geometry_score", self.mean_geometry_score, minimum=0.0)
        )
        object.__setattr__(self, "runtime_seconds", _v3_finite_number("runtime_seconds", self.runtime_seconds, minimum=0.0))
        if self.device_resolved is not None:
            object.__setattr__(self, "device_resolved", _v3_identifier("device_resolved", self.device_resolved))

        counts: dict[str, int] = {}
        if not isinstance(self.per_aoi_counts, Mapping):
            raise ValueError("per_aoi_counts must be a mapping")
        for aoi_id, count in self.per_aoi_counts.items():
            clean_id = _v3_identifier("per_aoi_counts key", aoi_id)
            counts[clean_id] = _v3_nonnegative_int(f"per_aoi_counts[{clean_id}]", count)
        object.__setattr__(self, "per_aoi_counts", MappingProxyType(counts))

        for name in (
            "source_video_sha256", "transfer_run_id", "alignment_id", "event_projection_id",
            "reference_snapshot_id", "reference_snapshot_sha256", "results_csv_path",
            "results_json_path", "fixation_results_path", "frame_index_csv_path",
            "matches_csv_path", "run_manifest_path", "artifact_index_path", "overlay_video_path",
        ):
            object.__setattr__(self, name, _v3_optional_identifier(name, getattr(self, name)))
        for name in ("overlay_error", "warning", "error_code"):
            value = getattr(self, name)
            object.__setattr__(self, name, _v3_optional_identifier(name, value))
        if not isinstance(self.message, str):
            raise ValueError("message must be a string")
        if not isinstance(self.fixations, (tuple, list)):
            raise ValueError("fixations must be a sequence")
        results = tuple(self.fixations)
        if any(not isinstance(result, WeightedMappingV3FixationResult) for result in results):
            raise ValueError("fixations must contain WeightedMappingV3FixationResult values")
        if len({result.fixation_id for result in results}) != len(results):
            raise ValueError("fixations must not contain duplicate fixation_id values")
        object.__setattr__(self, "fixations", results)

    @property
    def base_run_id(self) -> str:
        return self.run_id

    @property
    def aoi_counts(self) -> Mapping[str, int]:
        return self.per_aoi_counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "project_id": self.project_id,
            "recording_id": self.recording_id,
            "status": self.status,
            "output_dir": self.output_dir,
            "analysis_source_id": self.analysis_source_id,
            "analysis_source_kind": self.analysis_source_kind,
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
            "per_aoi_counts": dict(self.per_aoi_counts),
            "summary": _thaw_v3_json_value(self.summary),
            "runtime_seconds": self.runtime_seconds,
            "model_profile_id": self.model_profile_id,
            "device_resolved": self.device_resolved,
            "config_schema_version": self.config_schema_version,
            "algorithm_version": self.algorithm_version,
            "config_snapshot": _thaw_v3_json_value(self.config_snapshot),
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
            "fixations": [result.to_dict() for result in self.fixations],
        }



