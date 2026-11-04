"""Software-native pure logic for the stable YOLO V3 AOI mapping pipeline.

Model inference, frame decoding, source resolution and artifact writing belong
to the V3 runtime/service.  This module accepts their typed candidate/evidence
rows and implements the deterministic saliency, routing, geometry, rescue and
fusion decisions.  It has no dependency on ``Test_Mapping`` or V2 module
globals.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import hypot, isfinite
from typing import Any, Mapping, Sequence

import numpy as np

from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config


@dataclass(frozen=True)
class YoloProposal:
    """One YOLO-seg or gaze-SAM proposal before region/crop expansion."""

    frame_index: int
    proposal_id: str
    proposal_source: str
    prompt_type: str
    bbox_xywh: tuple[int, int, int, int]
    confidence: float
    class_name: str = "unknown"
    mask: Any | None = None

    @classmethod
    def from_mapping(cls, frame_index: int, row: Mapping[str, Any]) -> "YoloProposal":
        bbox = row.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ValueError("YOLO proposal bbox must be [x, y, width, height]")
        try:
            x, y, width, height = (int(value) for value in bbox)
            confidence = float(row.get("confidence", 0.0))
        except (TypeError, ValueError) as exc:
            raise ValueError("YOLO proposal coordinates and confidence must be numeric") from exc
        if width < 1 or height < 1:
            raise ValueError("YOLO proposal bbox width and height must be positive")
        if not isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError("YOLO proposal confidence must be finite and in [0, 1]")
        proposal_id = str(row.get("proposal_id", "")).strip()
        source = str(row.get("proposal_source", "")).strip()
        prompt = str(row.get("prompt_type", "")).strip()
        if not proposal_id or not source or not prompt:
            raise ValueError("YOLO proposal requires proposal_id, proposal_source and prompt_type")
        return cls(
            frame_index=int(frame_index),
            proposal_id=proposal_id,
            proposal_source=source,
            prompt_type=prompt,
            bbox_xywh=(x, y, width, height),
            confidence=confidence,
            class_name=str(row.get("class_name") or "unknown"),
            mask=row.get("mask"),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "frame_index": self.frame_index,
            "proposal_id": self.proposal_id,
            "source_proposal_id": self.proposal_id,
            "proposal_source": self.proposal_source,
            "prompt_type": self.prompt_type,
            "bbox": list(self.bbox_xywh),
            "confidence": self.confidence,
            "class_name": self.class_name,
            "mask": self.mask,
        }


class ContinuousSaliencyField:
    """Peak-normalized Gaussian fixation saliency over one ROI."""

    def __init__(
        self,
        roi_shape: tuple[int, int],
        gaze_xy: tuple[float, float],
        config: WeightedMappingV3Config,
    ) -> None:
        self.H, self.W = (int(roi_shape[0]), int(roi_shape[1]))
        if self.H < 1 or self.W < 1:
            raise ValueError("ROI height and width must be positive")
        self.gx, self.gy = float(gaze_xy[0]), float(gaze_xy[1])
        if not isfinite(self.gx) or not isfinite(self.gy):
            raise ValueError("gaze coordinates must be finite")
        self.roi_diag = float(hypot(self.W, self.H))
        nominal_sigma = config.saliency_core_radius_ratio * self.roi_diag
        sigma_min = max(
            config.saliency_uncertainty_floor_px,
            config.saliency_sigma_min_ratio * self.roi_diag,
        )
        sigma_max = config.saliency_sigma_max_ratio * self.roi_diag
        self.sigma = float(np.clip(nominal_sigma, sigma_min, sigma_max))
        self.core_radius_px = self.sigma

        ys, xs = np.indices((self.H, self.W), dtype=np.float32)
        dist_sq = (xs - self.gx) ** 2 + (ys - self.gy) ** 2
        self.dist_px = np.sqrt(dist_sq)
        self.S = np.exp(-0.5 * dist_sq / (self.sigma**2)).astype(np.float32)
        self.integral_sum = float(np.sum(self.S))
        self.P = (self.S / max(1e-9, self.integral_sum)).astype(np.float32)
        self.core_mask = self.dist_px <= self.core_radius_px
        self.core_mass_p = float(np.sum(self.P[self.core_mask]))

    def sample_weight(self, rx: Any, ry: Any) -> float | np.ndarray:
        """Sample S(x, y); positions outside this ROI receive zero weight."""
        rx_arr = np.asarray(rx, dtype=np.float32)
        ry_arr = np.asarray(ry, dtype=np.float32)
        dist_sq = (rx_arr - self.gx) ** 2 + (ry_arr - self.gy) ** 2
        weights = np.exp(-0.5 * dist_sq / (self.sigma**2))
        valid = (rx_arr >= 0) & (rx_arr < self.W) & (ry_arr >= 0) & (ry_arr < self.H)
        weights = np.where(valid, weights, 0.0)
        if weights.ndim == 0:
            return float(weights)
        return weights.astype(np.float32)

    def compute_mask_saliency_stats(
        self,
        mask: np.ndarray | None,
        bbox_xywh: tuple[int, int, int, int],
    ) -> dict[str, float]:
        """Compute the stable saliency summary used by P4/P5V routing."""
        if mask is None:
            return _empty_saliency_stats()
        mask_bool = np.asarray(mask) > 0
        if mask_bool.shape != (self.H, self.W) or not mask_bool.any():
            return _empty_saliency_stats()
        masked_s = self.S[mask_bool]
        signed_distance, _, _ = _signed_mask_distance_v3(
            (self.gx, self.gy), mask_bool, bbox_xywh
        )
        return {
            "gaze_mass_p": float(np.sum(self.P[mask_bool])),
            "gaze_core_coverage": float(
                np.sum(mask_bool & self.core_mask) / max(1, int(np.sum(self.core_mask)))
            ),
            "peak_saliency": float(np.max(masked_s)),
            "mean_saliency": float(np.mean(masked_s)),
            "gaze_distance_ratio": float(abs(signed_distance) / max(1.0, self.roi_diag)),
        }


def _empty_saliency_stats() -> dict[str, float]:
    return {
        "gaze_mass_p": 0.0,
        "gaze_core_coverage": 0.0,
        "peak_saliency": 0.0,
        "mean_saliency": 0.0,
        "gaze_distance_ratio": 1.0,
    }


def _signed_mask_distance_v3(
    gaze_xy: tuple[float, float],
    mask: np.ndarray,
    bbox_xywh: tuple[int, int, int, int] | Sequence[int | float] | None = None,
) -> tuple[float, float, bool]:
    """OpenCV-compatible signed mask distance, imported lazily for audit use."""
    binary = np.asarray(mask, dtype=bool)
    if binary.size == 0 or not binary.any():
        if bbox_xywh is not None:
            x, y, width, height = (float(value) for value in bbox_xywh)
            gx, gy = gaze_xy
            dx = max(x - gx, 0.0, gx - (x + width))
            dy = max(y - gy, 0.0, gy - (y + height))
            distance = hypot(dx, dy)
            return distance, distance, False
        return 999.0, 999.0, False

    import cv2

    gx, gy = float(gaze_xy[0]), float(gaze_xy[1])
    ix, iy = int(round(gx)), int(round(gy))
    height, width = binary.shape[:2]
    inside = 0 <= ix < width and 0 <= iy < height and bool(binary[iy, ix])
    if inside:
        distance_map = cv2.distanceTransform(binary.astype(np.uint8), cv2.DIST_L2, 3)
        distance = float(distance_map[iy, ix])
        return -distance, distance, True
    inverse = (~binary).astype(np.uint8)
    distance_map = cv2.distanceTransform(inverse, cv2.DIST_L2, 3)
    if 0 <= ix < width and 0 <= iy < height:
        distance = float(distance_map[iy, ix])
    else:
        points = np.argwhere(binary)
        dx = points[:, 1].astype(np.float64) - gx
        dy = points[:, 0].astype(np.float64) - gy
        distance = float(np.sqrt(np.min(dx * dx + dy * dy)))
    return distance, distance, False


def generate_focus_view(
    roi_image: np.ndarray,
    saliency: ContinuousSaliencyField,
    config: WeightedMappingV3Config,
) -> np.ndarray:
    """Apply the stable fixation focus blend to an RGB ROI image."""
    if roi_image.ndim != 3 or roi_image.shape[2] != 3:
        raise ValueError("focus view expects an HxWx3 image")
    if roi_image.shape[:2] != saliency.S.shape:
        raise ValueError("focus image and saliency field dimensions must match")
    import cv2

    image_float = roi_image.astype(np.float32)
    kernel_size = config.focus_background_blur_ksize
    blurred = cv2.GaussianBlur(
        image_float,
        (kernel_size, kernel_size),
        sigmaX=kernel_size / 3.0,
    )
    background = blurred * config.focus_background_attenuation
    alpha = saliency.S[:, :, None]
    focus = alpha * image_float + (1.0 - alpha) * background
    return np.clip(focus, 0.0, 255.0).astype(np.uint8)


def evaluate_saliency_weighted_matches(
    raw_match_result: Mapping[str, Any],
    crop_origin_xy: tuple[int, int],
    candidate_mask: np.ndarray | None,
    roi_shape: tuple[int, int],
    saliency: ContinuousSaliencyField,
    config: WeightedMappingV3Config,
) -> dict[str, Any]:
    """Calculate fixation-local inlier mass/status from LightGlue keypoints."""
    inliers = raw_match_result.get("inlier_query_pts")
    if inliers is None or len(inliers) == 0:
        inliers = np.empty((0, 2), dtype=np.float32)
    else:
        inliers = np.asarray(inliers, dtype=np.float32)
    matched = raw_match_result.get("matched_query_pts")
    if matched is None or len(matched) == 0:
        matched = inliers
    else:
        matched = np.asarray(matched, dtype=np.float32)

    height, width = (int(roi_shape[0]), int(roi_shape[1]))
    ox, oy = crop_origin_xy
    raw_inlier_count = int(raw_match_result.get("inlier_count", len(inliers)))
    raw_match_count = int(raw_match_result.get("raw_match_count", len(matched)))
    if len(inliers) == 0:
        return {
            **dict(raw_match_result),
            "raw_inlier_count": 0,
            "region_local_inlier_count": 0,
            "region_local_inlier_ratio": 0.0,
            "weighted_inlier_mass": 0.0,
            "weighted_local_inlier_mass": 0.0,
            "weighted_inlier_ratio": 0.0,
            "effective_sample_size": 0.0,
            "core_inlier_count": 0,
            "peripheral_inlier_count": 0,
            "mean_inlier_gaze_dist_px": float("inf"),
            "attribution_status": "NO_INLIERS",
            "is_attribution_verified": False,
        }

    roi_qx = inliers[:, 0] + ox
    roi_qy = inliers[:, 1] + oy
    if candidate_mask is None:
        inside_mask = np.ones(len(inliers), dtype=bool)
    else:
        candidate = np.asarray(candidate_mask) > 0
        inside_mask = np.zeros(len(inliers), dtype=bool)
        if candidate.shape == (height, width):
            ix = np.clip(np.round(roi_qx).astype(int), 0, width - 1)
            iy = np.clip(np.round(roi_qy).astype(int), 0, height - 1)
            inside_mask = candidate[iy, ix]
        else:
            local_x = np.round(inliers[:, 0]).astype(int)
            local_y = np.round(inliers[:, 1]).astype(int)
            valid = (
                (local_x >= 0)
                & (local_x < candidate.shape[1])
                & (local_y >= 0)
                & (local_y < candidate.shape[0])
            )
            inside_mask[valid] = candidate[local_y[valid], local_x[valid]]

    inlier_weights = np.asarray(saliency.sample_weight(roi_qx, roi_qy), dtype=np.float32)
    local_weights = inlier_weights[inside_mask]
    matched_qx = matched[:, 0] + ox
    matched_qy = matched[:, 1] + oy
    total_match_weight = float(np.sum(saliency.sample_weight(matched_qx, matched_qy)))
    local_count = int(np.sum(inside_mask))
    weighted_mass = float(np.sum(inlier_weights))
    weighted_local_mass = float(np.sum(local_weights))
    weighted_ratio = weighted_local_mass / total_match_weight if total_match_weight > 1e-6 else 0.0
    sum_weights = float(np.sum(local_weights))
    effective_n = (
        float((sum_weights**2) / max(1e-6, float(np.sum(local_weights**2))))
        if sum_weights > 0.0
        else 0.0
    )
    gaze_distances = np.hypot(roi_qx - saliency.gx, roi_qy - saliency.gy)
    core_inliers = (gaze_distances <= saliency.core_radius_px) & inside_mask
    core_count = int(np.sum(core_inliers))
    mean_distance = (
        float(np.mean(gaze_distances[inside_mask])) if local_count else float("inf")
    )
    has_mass = weighted_local_mass >= config.weighted_inlier_mass_threshold
    has_ratio = weighted_ratio >= config.weighted_inlier_ratio_threshold
    has_count = local_count >= config.visual_weak_inliers
    verified = bool(has_mass and has_ratio and has_count)
    if verified:
        attribution_status = "VERIFIED"
    elif local_count >= config.visual_weak_inliers and not has_mass:
        attribution_status = "PERIPHERAL_ONLY"
    else:
        attribution_status = "INSUFFICIENT"
    result = dict(raw_match_result)
    result.update(
        raw_inlier_count=raw_inlier_count,
        region_local_inlier_count=local_count,
        region_local_inlier_ratio=float(local_count / max(1, raw_match_count)),
        weighted_inlier_mass=weighted_mass,
        weighted_local_inlier_mass=weighted_local_mass,
        weighted_inlier_ratio=float(weighted_ratio),
        effective_sample_size=effective_n,
        core_inlier_count=core_count,
        peripheral_inlier_count=local_count - core_count,
        mean_inlier_gaze_dist_px=mean_distance,
        attribution_status=attribution_status,
        is_attribution_verified=verified,
        inlier_inside_mask=inside_mask,
        inlier_weights=inlier_weights,
    )
    return result


def finite_score(value: Any, default: float = -1.0) -> float:
    """Read optional evidence scores without turning missing values into zero evidence."""
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    return score if isfinite(score) else default


def normalize_retrieval_evidence(
    row: Mapping[str, Any] | None,
    *,
    kind: str = "dino",
) -> dict[str, Any]:
    """Normalize DINO retrieval rankings while preserving unavailable states."""
    if not isinstance(row, Mapping):
        return {"kind": kind, "available": False, "valid": False, "reason": "missing_row"}
    if kind == "dino":
        bbox = row.get("views", {}).get("bbox", {})
        ranking, top_label = bbox.get("ranking"), bbox.get("top_aoi")
        absolute, margin = bbox.get("top_cosine"), bbox.get("margin")
    else:
        ranking, top_label = row.get("ranking"), row.get("top_aoi")
        absolute, margin = row.get("top_cosine"), row.get("margin")
    if not isinstance(ranking, list) or not ranking or top_label in {None, "", "none", "None"}:
        return {"kind": kind, "available": True, "valid": False, "reason": "empty_ranking"}
    try:
        absolute_score = float(absolute)
        if not isfinite(absolute_score):
            raise ValueError("non-finite score")
    except (TypeError, ValueError):
        return {
            "kind": kind,
            "available": True,
            "valid": False,
            "reason": "invalid_absolute_support",
        }
    margin_score: float | None
    try:
        margin_score = float(margin) if margin is not None else None
        if margin_score is not None and not isfinite(margin_score):
            margin_score = None
    except (TypeError, ValueError):
        margin_score = None
    top = ranking[0] if isinstance(ranking[0], Mapping) else {}
    competitors = [candidate for candidate in ranking[1:] if isinstance(candidate, Mapping)]
    return {
        "kind": kind,
        "available": True,
        "valid": True,
        "top_aoi": str(top_label),
        "absolute_support": absolute_score,
        "discrimination": margin_score,
        "top_entry_id": top.get("aoi_id"),
        "credible_competitors": [
            {
                "aoi": candidate.get("aoi"),
                "aoi_id": candidate.get("aoi_id"),
                "score": candidate.get("cosine_similarity", candidate.get("cosine")),
            }
            for candidate in competitors[:3]
        ],
        "ranking_count": len(ranking),
        "reason": "valid_evidence",
    }


def audit_library_identity(
    references: Sequence[Mapping[str, Any]],
    dino_evidence: Mapping[str, Any],
    label: str,
) -> dict[str, Any]:
    """Resolve label to stable AOI IDs without merging duplicate labels."""
    by_label: dict[str, set[str]] = defaultdict(set)

    def canonical(value: Any) -> str:
        return str(value or "none").strip().casefold()

    for reference in references:
        ref_label = str(reference.get("aoi") or reference.get("label") or "none")
        entry_id = reference.get("aoi_id")
        if entry_id not in {None, "", "none"}:
            by_label[canonical(ref_label)].add(str(entry_id))
    entry_ids = sorted(by_label.get(canonical(label), set()))
    top_entry_id = dino_evidence.get("top_entry_id")
    if not entry_ids or top_entry_id in {None, ""}:
        return {
            "status": "identity_resolution_unavailable",
            "label": label,
            "library_entry_ids": entry_ids,
            "top_entry_id": top_entry_id,
            "reason": "missing_aoi_or_top_entry_id",
        }
    if str(top_entry_id) not in entry_ids:
        return {
            "status": "identity_resolution_unavailable",
            "label": label,
            "library_entry_ids": entry_ids,
            "top_entry_id": top_entry_id,
            "reason": "top_entry_not_in_library_map",
        }
    unique = len(entry_ids) == 1
    return {
        "status": "resolved" if unique else "ambiguous",
        "label": label,
        "library_entry_ids": entry_ids,
        "top_entry_id": top_entry_id,
        "reason": "unique_library_entry" if unique else "multiple_entries_share_label",
    }


def build_candidate_evidence_route(
    dino_row: Mapping[str, Any],
    spatial_row: Mapping[str, Any],
    competing_candidates: Sequence[Mapping[str, Any]],
    config: WeightedMappingV3Config,
    *,
    library_identity: Mapping[str, Any] | None = None,
    saliency_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the stable V3 VERIFY/DEFER/SKIP routing decision.

    DINO is the only retrieval source, so every retained identity is
    geometry-verified: credible DINO evidence routes to VERIFY, and missing
    or non-credible evidence DEFERs into the bounded rescue shortlist.
    """
    dino_evidence = normalize_retrieval_evidence(dino_row, kind="dino")
    bbox = dino_row.get("views", {}).get("bbox", {})
    dino_label = str(dino_evidence.get("top_aoi") or bbox.get("top_aoi") or "none")
    dino_cosine = float(dino_evidence.get("absolute_support", -1.0))
    dino_margin = dino_evidence.get("discrimination")
    support = finite_score(spatial_row.get("spatial_support_score"), 0.0)
    dino_strong = bool(
        dino_evidence["valid"]
        and dino_margin is not None
        and dino_cosine >= config.skip_dino_cosine
        and dino_margin >= config.skip_dino_margin
    )
    dino_credible = dino_evidence["valid"] and dino_cosine >= config.defer_dino_cosine
    dino_weak = (
        dino_evidence["valid"]
        and not dino_credible
        and dino_margin is not None
        and dino_margin < config.defer_dino_margin
    )
    view_conflicts = {
        name: view
        for name, view in dino_row.get("views", {}).items()
        if name != "bbox"
        and str(view.get("top_aoi") or "none") not in {"none", dino_label}
        and finite_score(view.get("top_cosine")) >= config.skip_dino_cosine
        and finite_score(view.get("margin")) >= config.skip_dino_margin
    }
    spatial_competitors = [
        candidate
        for candidate in competing_candidates
        if finite_score(candidate.get("spatial_support_score"), 0.0)
        >= max(
            config.spatial_shortlist_min_support,
            support * config.competitor_spatial_ratio,
        )
        and candidate.get("credible_identity")
    ]
    evidence_available = bool(dino_evidence["valid"])
    route: dict[str, Any] = {
        "policy": "v3_evidence_scheduling_v1",
        "dino_bbox": bbox,
        "dino_top_aoi": dino_row.get("top_aoi"),
        "spatial_support_score": support,
        "strong_view_conflicts": view_conflicts,
        "competitors": spatial_competitors,
        "evidence_audit": {"dino": dino_evidence},
        "identity_audit": library_identity
        or {"status": "identity_resolution_unavailable", "reason": "not_supplied"},
        "credible_competitors": spatial_competitors,
        "checks": {
            "dino_valid": dino_evidence["valid"],
            "dino_strong": dino_strong,
            "dino_credible": dino_credible,
            "dino_weak": dino_weak,
            "evidence_available": evidence_available,
            "spatial_competitor_count": len(spatial_competitors),
        },
    }

    # This is the stable pre-geometry skip. The experimental pre-DINO gate is
    # deliberately absent from this contract and from this function.
    if config.enable_fixation_saliency and saliency_stats:
        peak = finite_score(
            saliency_stats.get("peak_saliency"),
            default=1.0,
        )
        if (
            peak < config.geometry_skip_peak_saliency_threshold
            and support < config.saliency_attribution_min_center_mass
        ):
            return {
                **route,
                "routing_action": "SKIP",
                "reason": "distant_spatial_irrelevance",
                "sufficient_aoi": "none",
                "geometry_needed": False,
            }
    if not evidence_available:
        return {
            **route,
            "routing_action": "DEFER",
            "reason": "evidence_unavailable",
            "sufficient_aoi": "none",
            "geometry_needed": False,
        }
    if not dino_credible:
        return {
            **route,
            "routing_action": "DEFER",
            "reason": "single_source_insufficient",
            "sufficient_aoi": "none",
            "geometry_needed": False,
        }
    return {
        **route,
        "routing_action": "VERIFY",
        "reason": "borderline_identity",
        "sufficient_aoi": "none",
        "geometry_needed": True,
    }


def derive_saliency_weighted_geometry(
    matches: Sequence[Mapping[str, Any]],
    config: WeightedMappingV3Config,
) -> dict[str, Any]:
    """Summarize per-AOI LightGlue results with the stable saliency thresholds."""
    by_aoi: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for match in matches:
        by_aoi[str(match["aoi"])].append(match)
    best_by_aoi = {
        aoi: max(
            rows,
            key=lambda row: (
                finite_score(row.get("weighted_local_inlier_mass"), 0.0),
                finite_score(row.get("region_local_inlier_count"), 0.0),
                finite_score(row.get("weighted_inlier_ratio"), 0.0),
            ),
        )
        for aoi, rows in by_aoi.items()
    }
    verified = [
        {"aoi": aoi, **dict(match)}
        for aoi, match in best_by_aoi.items()
        if match.get("is_attribution_verified", False)
    ]
    verified.sort(
        key=lambda row: (
            finite_score(row.get("weighted_local_inlier_mass"), 0.0),
            finite_score(row.get("region_local_inlier_count"), 0.0),
            finite_score(row.get("weighted_inlier_ratio"), 0.0),
        ),
        reverse=True,
    )
    if not matches:
        return {
            "geometry_status": "UNAVAILABLE",
            "verified_aoi": "none",
            "verified_inlier_count": 0,
            "verified_inlier_ratio": 0.0,
            "verified_aois": [],
            "best_by_aoi": {},
        }
    if not verified:
        peripheral = any(match.get("attribution_status") == "PERIPHERAL_ONLY" for match in matches)
        return {
            "geometry_status": "PERIPHERAL_ONLY" if peripheral else "INSUFFICIENT",
            "verified_aoi": "none",
            "verified_inlier_count": 0,
            "verified_inlier_ratio": 0.0,
            "verified_aois": [],
            "best_by_aoi": best_by_aoi,
        }
    first = verified[0]
    first_ratio = first.get("weighted_inlier_ratio", first.get("region_local_inlier_ratio", 0.0))
    if len(verified) == 1:
        return {
            "geometry_status": "VERIFIED",
            "verified_aoi": first["aoi"],
            "verified_inlier_count": first.get("region_local_inlier_count", 0),
            "verified_inlier_ratio": first_ratio,
            "weighted_inlier_mass": first.get("weighted_local_inlier_mass", 0.0),
            "verified_aois": [first["aoi"]],
            "best_by_aoi": best_by_aoi,
        }
    second = verified[1]
    first_mass = finite_score(first.get("weighted_local_inlier_mass"), 0.0)
    second_mass = finite_score(second.get("weighted_local_inlier_mass"), 0.0)
    if (
        first_mass >= second_mass * config.geometry_conflict_mass_ratio
        and (first_mass - second_mass) >= config.geometry_conflict_mass_delta
    ):
        return {
            "geometry_status": "VERIFIED",
            "verified_aoi": first["aoi"],
            "verified_inlier_count": first.get("region_local_inlier_count", 0),
            "verified_inlier_ratio": first_ratio,
            "weighted_inlier_mass": first_mass,
            "verified_aois": [first["aoi"]],
            "best_by_aoi": best_by_aoi,
        }
    return {
        "geometry_status": "CONFLICT",
        "verified_aoi": "conflict",
        "verified_inlier_count": first.get("region_local_inlier_count", 0),
        "verified_inlier_ratio": first_ratio,
        "weighted_inlier_mass": first_mass,
        "verified_aois": [first["aoi"], second["aoi"]],
        "best_by_aoi": best_by_aoi,
    }


def geometry_labels(
    dino_row: Mapping[str, Any],
    config: WeightedMappingV3Config,
) -> list[str]:
    """Bound LG references by top-K per view while retaining the source top."""
    labels: list[str] = []
    for view in dino_row.get("views", {}).values():
        labels.extend(
            str(row.get("aoi"))
            for row in view.get("ranking", [])[: config.reference_union_top_k]
        )
    labels.extend(
        str(value)
        for value in (dino_row.get("top_aoi"),)
    )
    return list(dict.fromkeys(label for label in labels if label not in {"", "none", "None"}))


def should_escalate_geometry_to_context(
    bbox_geometry: Mapping[str, Any],
    route: Mapping[str, Any],
    dino_row: Mapping[str, Any],
    *,
    missing_references: bool,
    config: WeightedMappingV3Config,
) -> bool:
    """Apply stable bbox-first rule; context cannot replace a bbox conflict."""
    if bbox_geometry.get("geometry_status") == "PERIPHERAL_ONLY" and config.enable_fixation_saliency:
        return False
    credible = {
        str(dino_row.get("top_aoi") or "none"),
    }
    unresolved_competition = len(credible - {"none"}) > 1
    bbox_compatible = bbox_geometry.get("verified_aoi") in credible
    can_stop = (
        bbox_geometry.get("geometry_status") == "VERIFIED"
        and bbox_compatible
        and not missing_references
        and not route.get("strong_view_conflicts")
        and not unresolved_competition
    )
    return not can_stop


def plan_bounded_deferred_rescue(
    local: Sequence[Mapping[str, Any]],
    audit: Sequence[Mapping[str, Any]],
    dino: Sequence[Mapping[str, Any]],
    preliminary_fusion: Mapping[str, Any],
    config: WeightedMappingV3Config,
) -> tuple[list[Mapping[str, Any]], dict[str, Any]]:
    """Select eligible identity-DEFER rows under stable per-frame/run budgets.

    The caller owns the LightGlue rerun for returned rows.  Spatially ambiguous
    candidates are deliberately excluded, matching the stable test pipeline.
    """
    if config.max_rescue_rounds <= 0:
        return [], {"rounds": 0, "selected": [], "reason": "disabled_by_budget"}
    dino_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row for row in dino
    }
    audit_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row for row in audit
    }
    eligible = [
        row
        for row in local
        if row.get("routing_action") == "DEFER"
        and row.get("reason") in {"weak_library_evidence", "single_source_insufficient"}
        and finite_score(
            audit_by_key.get((int(row["frame_index"]), str(row["region_id"])), {}).get(
                "spatial_support_score"
            ),
            0.0,
        )
        >= config.spatial_shortlist_min_support
    ]
    final = preliminary_fusion.get("final", {})
    rescue_status = str(final.get("status")) if isinstance(final, Mapping) else ""
    if rescue_status not in {"NOT_MATCHED", "AMBIGUOUS", "MATCHED"} or not eligible:
        return [], {"rounds": 0, "selected": [], "reason": "no_eligible_deferred_candidate"}

    def rank_key(row: Mapping[str, Any]) -> tuple[float, float, int, str]:
        key = (int(row["frame_index"]), str(row["region_id"]))
        support = finite_score(
            audit_by_key.get(key, {}).get("spatial_support_score"), 0.0
        )
        existing_identity = finite_score(
            dino_by_key.get(key, {}).get("top_cosine"), 0.0
        )
        return -support, -existing_identity, key[0], key[1]

    eligible.sort(key=rank_key)
    selected: list[Mapping[str, Any]] = []
    selected_per_frame: dict[int, int] = defaultdict(int)
    for row in eligible:
        frame = int(row["frame_index"])
        if (
            selected_per_frame[frame] >= config.max_deferred_candidates_per_frame
            or len(selected) >= config.max_deferred_candidates_per_fixation
        ):
            continue
        selected.append(row)
        selected_per_frame[frame] += 1
    selected_keys = {
        (int(row["frame_index"]), str(row["region_id"])) for row in selected
    }
    deferred_unselected = [
        {
            "frame_index": int(row["frame_index"]),
            "region_id": str(row["region_id"]),
            "reason": row.get("reason"),
            "status": "budget_exhausted",
        }
        for row in eligible
        if (int(row["frame_index"]), str(row["region_id"])) not in selected_keys
    ]
    audit_result = {
        "rounds": 1 if selected else 0,
        "selected": [
            {"frame_index": int(row["frame_index"]), "region_id": str(row["region_id"])}
            for row in selected
        ],
        "deferred_unselected": deferred_unselected,
        "budget_exhausted": bool(deferred_unselected),
        "budget": {
            "per_frame": config.max_deferred_candidates_per_frame,
            "per_fixation": config.max_deferred_candidates_per_fixation,
        },
    }
    return selected, audit_result


def _clip01_v3(value: Any) -> float:
    """Clamp a numeric evidence value to [0, 1], treating invalid values as 0."""
    return float(np.clip(finite_score(value, 0.0), 0.0, 1.0))


def _top_label_strength_v3(
    row: Mapping[str, Any] | None,
    label: str,
    *,
    cosine_floor: float,
    cosine_full: float,
    margin_floor: float,
    margin_full: float,
    config: WeightedMappingV3Config,
) -> float:
    if not isinstance(row, Mapping) or str(row.get("top_aoi", "none")) != label:
        return 0.0
    cosine = _clip01_v3(
        (finite_score(row.get("top_cosine"), 0.0) - cosine_floor)
        / (cosine_full - cosine_floor)
    )
    margin = _clip01_v3(
        (finite_score(row.get("margin"), 0.0) - margin_floor)
        / (margin_full - margin_floor)
    )
    return _clip01_v3(
        config.retrieval_cosine_score_weight * cosine
        + config.retrieval_margin_score_weight * margin
    )


def _lightglue_match_strength_v3(
    match: Mapping[str, Any], config: WeightedMappingV3Config
) -> float:
    if config.enable_fixation_saliency:
        weak_mass = config.weighted_inlier_mass_threshold
        zero_mass = config.lightglue_weighted_mass_zero_ratio * weak_mass
        full_mass = config.lightglue_weighted_mass_full_ratio * weak_mass
        mass_strength = _clip01_v3(
            (finite_score(match.get("weighted_local_inlier_mass"), 0.0) - zero_mass)
            / (full_mass - zero_mass)
        )
        ratio_strength = _clip01_v3(
            (
                finite_score(match.get("weighted_inlier_ratio"), 0.0)
                - config.weighted_inlier_ratio_threshold
            )
            / (config.lightglue_ratio_full - config.weighted_inlier_ratio_threshold)
        )
        return _clip01_v3(
            config.lightglue_weighted_mass_score_weight * mass_strength
            + config.lightglue_weighted_ratio_score_weight * ratio_strength
        )

    weak = float(config.visual_weak_inliers)
    count_zero = config.lightglue_zero_support_fraction * weak
    count_full = max(weak + 1.0, config.lightglue_full_support_multiplier * weak)
    count_strength = _clip01_v3(
        (finite_score(match.get("region_local_inlier_count"), 0.0) - count_zero)
        / (count_full - count_zero)
    )
    ratio_strength = _clip01_v3(
        (finite_score(match.get("region_local_inlier_ratio"), 0.0) - config.lightglue_ratio_floor)
        / (config.lightglue_ratio_full - config.lightglue_ratio_floor)
    )
    return _clip01_v3(
        config.lightglue_count_weight * count_strength
        + config.lightglue_ratio_weight * ratio_strength
    )


def _lightglue_strength_v3(
    row: Mapping[str, Any] | None,
    label: str,
    config: WeightedMappingV3Config,
) -> float:
    if not isinstance(row, Mapping):
        return 0.0
    matches = [
        match
        for match in row.get("matches", [])
        if isinstance(match, Mapping) and str(match.get("aoi")) == label
    ]
    if not matches:
        return 0.0
    if config.enable_fixation_saliency:
        best = max(
            matches,
            key=lambda match: (
                finite_score(match.get("weighted_local_inlier_mass"), 0.0),
                finite_score(match.get("region_local_inlier_count"), 0.0),
            ),
        )
        if str(best.get("attribution_status", "")).upper() == "PERIPHERAL_ONLY":
            return 0.0
    else:
        best = max(
            matches,
            key=lambda match: (
                finite_score(match.get("region_local_inlier_count"), 0.0),
                finite_score(match.get("region_local_inlier_ratio"), 0.0),
                finite_score(match.get("raw_inlier_count"), 0.0),
            ),
        )
    return _lightglue_match_strength_v3(best, config)


def _spatial_multiplier_v3(
    audit_row: Mapping[str, Any] | None, config: WeightedMappingV3Config
) -> float:
    support = _clip01_v3(audit_row.get("spatial_support_score", 0.0)) if audit_row else 0.0
    return config.spatial_support_floor + (1.0 - config.spatial_support_floor) * support


def _object_evidence_row_v3(
    frame: int,
    region_id: str,
    dino: Mapping[str, Any] | None,
    local: Mapping[str, Any] | None,
    audit: Mapping[str, Any] | None,
    config: WeightedMappingV3Config,
) -> list[dict[str, Any]]:
    """Build per-object AOI rows with explicit V3 scoring policy values."""
    labels = {
        str(row.get("top_aoi"))
        for row in (dino,)
        if isinstance(row, Mapping) and row.get("top_aoi") not in {None, "", "none", "None"}
    }
    if isinstance(local, Mapping):
        labels.update(
            str(match.get("aoi"))
            for match in local.get("matches", [])
            if isinstance(match, Mapping) and match.get("aoi") not in {None, "", "none", "None"}
        )
    spatial = _spatial_multiplier_v3(audit, config)
    rows: list[dict[str, Any]] = []
    for label in sorted(labels):
        dino_strength = _top_label_strength_v3(
            dino,
            label,
            cosine_floor=config.dino_score_cosine_floor,
            cosine_full=config.dino_score_cosine_full,
            margin_floor=config.dino_score_margin_floor,
            margin_full=config.dino_score_margin_full,
            config=config,
        )
        lightglue_strength = _lightglue_strength_v3(local, label, config)
        geometry_present = lightglue_strength >= config.geometry_source_minimum
        dino_present = dino_strength > config.evidence_source_presence_floor
        source_count = sum((dino_present, geometry_present))
        identity_score = (
            config.dino_evidence_weight * dino_strength
            + config.lightglue_evidence_weight * lightglue_strength
        )
        score = identity_score * spatial
        geometry_status = (
            str(local.get("geometry_status", "UNAVAILABLE"))
            if isinstance(local, Mapping)
            else "UNAVAILABLE"
        )
        verified_aois = local.get("verified_aois", []) if isinstance(local, Mapping) else []
        if config.enable_fixation_saliency:
            visually_verified = bool(
                geometry_status.upper() == "VERIFIED"
                and (
                    str(local.get("verified_aoi", "none")) == label
                    or isinstance(verified_aois, (list, tuple, set))
                    and label in verified_aois
                )
            )
        else:
            visually_verified = bool(
                geometry_status == "VERIFIED"
                and isinstance(local, Mapping)
                and str(local.get("verified_aoi", "none")) == label
            )
        rows.append(
            {
                "frame_index": frame,
                "region_id": region_id,
                "aoi": label,
                "spatial_multiplier": spatial,
                "dino_strength": dino_strength,
                "lightglue_strength": lightglue_strength,
                "geometry_strength": lightglue_strength,
                "geometry_source_present": geometry_present,
                "geometry_status": geometry_status,
                "identity_source_count": source_count,
                "identity_score": identity_score,
                "object_aoi_score": score,
                "visually_verified": visually_verified,
                "usable": (
                    source_count >= config.object_identity_min_sources
                    and score >= config.frame_score_minimum
                ),
            }
        )
    return rows


def _candidate_frame_index_v3(item: Mapping[str, Any]) -> int:
    candidate = item.get("candidate")
    if isinstance(candidate, Mapping):
        value = candidate.get("frame_index", item.get("frame_index"))
    else:
        value = getattr(candidate, "frame_index", item.get("frame_index"))
    if value is None:
        raise ValueError("shortlisted row is missing candidate.frame_index")
    return int(value)


def _weighted_fusion_parameters_v3(
    config: WeightedMappingV3Config,
) -> dict[str, float | int]:
    """Return the stable V2 P6/P7 manifest values from the explicit V3 config."""
    return {
        "dino_evidence_weight": config.dino_evidence_weight,
        "lightglue_evidence_weight": config.lightglue_evidence_weight,
        "spatial_support_floor": config.spatial_support_floor,
        "object_identity_min_sources": config.object_identity_min_sources,
        "frame_score_minimum": config.frame_score_minimum,
        "matched_score_minimum": config.matched_score_minimum,
        "matched_margin_minimum": config.matched_margin_minimum,
        "matched_min_support_frames": config.matched_min_support_frames,
        "ambiguous_margin_maximum": config.ambiguous_margin_maximum,
        "lightglue_zero_support_fraction": config.lightglue_zero_support_fraction,
        "lightglue_full_support_multiplier": config.lightglue_full_support_multiplier,
        "lightglue_ratio_floor": config.lightglue_ratio_floor,
        "lightglue_ratio_full": config.lightglue_ratio_full,
        "lightglue_count_weight": config.lightglue_count_weight,
        "lightglue_ratio_weight": config.lightglue_ratio_weight,
        "geometry_source_minimum": config.geometry_source_minimum,
        "geometry_confidence_medium": config.geometry_confidence_medium,
        "geometry_confidence_high": config.geometry_confidence_high,
    }


def reconcile_and_fuse_v3(
    shortlisted: Sequence[Mapping[str, Any]],
    p4s_audit: Sequence[Mapping[str, Any]],
    dino_rows: Sequence[Mapping[str, Any]],
    lightglue_rows: Sequence[Mapping[str, Any]],
    config: WeightedMappingV3Config,
    progress_callback: Any | None = None,
    *,
    fixation_frame_count: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fuse stable V3 object evidence, keeping source and tie order stable.

    ``fixation_frame_count`` is the number of video frames the fixation spans
    (not the evaluated subset). Fixations at or below
    ``short_fixation_full_eval_max_frames`` may match on a single supporting
    frame when that frame clears ``short_fixation_matched_score_minimum``.
    """
    dino_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row for row in dino_rows
    }
    local_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row for row in lightglue_rows
    }
    audit_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row
        for row in p4s_audit
        if row.get("selected")
    }

    frame_rows: list[dict[str, Any]] = []
    for completed, item in enumerate(shortlisted, start=1):
        frame = _candidate_frame_index_v3(item)
        object_evidence: list[dict[str, Any]] = []
        for hypothesis in item.get("p4s_hypotheses", []):
            region_id = str(hypothesis["region_id"])
            key = (frame, region_id)
            object_evidence.extend(
                _object_evidence_row_v3(
                    frame,
                    region_id,
                    dino_by_key.get(key),
                    local_by_key.get(key),
                    audit_by_key.get(key),
                    config,
                )
            )
        representatives: dict[str, dict[str, Any]] = {}
        for row in object_evidence:
            if not row["usable"]:
                continue
            previous = representatives.get(row["aoi"])
            if previous is None or row["object_aoi_score"] > previous["object_aoi_score"]:
                representatives[row["aoi"]] = row
        ranked = sorted(
            representatives.values(),
            key=lambda row: row["object_aoi_score"],
            reverse=True,
        )
        frame_row = {
            "frame_index": frame,
            "object_evidence": object_evidence,
            "representative_by_aoi": representatives,
            "top_aoi": ranked[0]["aoi"] if ranked else "none",
            "top_score": ranked[0]["object_aoi_score"] if ranked else 0.0,
            "runner_up_aoi": ranked[1]["aoi"] if len(ranked) > 1 else "none",
            "runner_up_score": ranked[1]["object_aoi_score"] if len(ranked) > 1 else 0.0,
        }
        frame_rows.append(frame_row)
        if progress_callback is not None:
            progress_callback(completed, len(shortlisted), frame)

    scores_by_aoi: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for frame_row in frame_rows:
        for label, representative in frame_row["representative_by_aoi"].items():
            scores_by_aoi[label].append(representative)
    summary: list[dict[str, Any]] = []
    for label, rows in scores_by_aoi.items():
        object_scores = [finite_score(row.get("object_aoi_score"), 0.0) for row in rows]
        geometry_scores = [finite_score(row.get("lightglue_strength"), 0.0) for row in rows]
        summary.append(
            {
                "aoi": label,
                "mean_score": float(np.mean(object_scores)) if object_scores else 0.0,
                "support_frames": len(rows),
                "coverage_ratio": len(rows) / max(1, len(frame_rows)),
                "mean_geometry_score": float(np.mean(geometry_scores)) if geometry_scores else 0.0,
                "median_geometry_score": float(np.median(geometry_scores)) if geometry_scores else 0.0,
                "max_geometry_score": max(geometry_scores) if geometry_scores else 0.0,
                "geometry_support_frames": sum(
                    score >= config.geometry_source_minimum for score in geometry_scores
                ),
                "strong_geometry_frames": sum(
                    score >= config.strong_geometry_support_threshold for score in geometry_scores
                ),
                "supporting_frames": [row["frame_index"] for row in rows],
            }
        )
    summary.sort(key=lambda row: row["mean_score"], reverse=True)
    top = summary[0] if summary else None
    runner = summary[1] if len(summary) > 1 else None
    margin = (
        top["mean_score"] - runner["mean_score"]
        if top and runner
        else top["mean_score"] if top else 0.0
    )

    # Short-fixation relief: over-segmented smooth-pursuit segments may span a
    # single video frame, which can never reach matched_min_support_frames.
    # Such fixations may match on one supporting frame, but that frame must
    # clear a raised score bar so the relaxation cannot amplify noise.
    full_eval_limit = max(0, int(config.short_fixation_full_eval_max_frames))
    is_short_fixation = (
        fixation_frame_count is not None and fixation_frame_count <= full_eval_limit
    )
    single_frame_match = (
        is_short_fixation and top is not None and top["support_frames"] <= 1
    )
    required_support = 1 if single_frame_match else config.matched_min_support_frames
    score_minimum = (
        config.short_fixation_matched_score_minimum
        if single_frame_match
        else config.matched_score_minimum
    )

    # The stable script delegates P6 to the V2 fusion policy when fixation
    # saliency is disabled. Preserve its final statuses, <= near-tie boundary,
    # and manifest schema while sourcing every policy value from V3 config.
    if not config.enable_fixation_saliency:
        if top is None:
            final = {
                "status": "NOT_MATCHED",
                "label": "none",
                "confidence": "LOW",
                "reason": "no_usable_multi_source_object_hypothesis",
            }
        elif (
            top["support_frames"] >= required_support
            and top["mean_score"] >= score_minimum
            and margin >= config.matched_margin_minimum
        ):
            mean_geometry = top["mean_geometry_score"]
            if mean_geometry >= config.geometry_confidence_high:
                confidence = "HIGH"
            elif mean_geometry >= config.geometry_confidence_medium:
                confidence = "MEDIUM"
            else:
                confidence = "LOW"
            final = {
                "status": "MATCHED",
                "label": top["aoi"],
                "confidence": confidence,
                "reason": "multi_source_weighted_object_evidence",
            }
            if single_frame_match:
                final["match_rule"] = "short_fixation_single_frame"
        elif runner is not None and margin <= config.ambiguous_margin_maximum:
            final = {
                "status": "AMBIGUOUS",
                "label": f"{top['aoi']}/{runner['aoi']}",
                "confidence": "LOW",
                "reason": "near_tied_weighted_object_evidence",
            }
        else:
            final = {
                "status": "AMBIGUOUS",
                "label": top["aoi"],
                "confidence": "LOW",
                "reason": "insufficient_weighted_score_margin_or_temporal_support",
            }
        return frame_rows, {
            "fusion_policy": "weighted_object_evidence_v1",
            "parameters": _weighted_fusion_parameters_v3(config),
            "aoi_summary": summary,
            "top_aoi": top["aoi"] if top else "none",
            "runner_up_aoi": runner["aoi"] if runner else "none",
            "score_margin": margin,
            "final": final,
        }

    if top is None:
        final = {
            "status": "NOT_MATCHED",
            "label": "none",
            "confidence": "LOW",
            "reason": "no_usable_multi_source_object_hypothesis",
        }
    elif (
        top["support_frames"] >= required_support
        and top["mean_score"] >= score_minimum
        and margin >= config.matched_margin_minimum
    ):
        mean_geometry = top["mean_geometry_score"]
        if mean_geometry >= config.geometry_confidence_high:
            confidence = "HIGH"
        elif mean_geometry >= config.geometry_confidence_medium:
            confidence = "MEDIUM"
        else:
            confidence = "LOW"
        final = {
            "status": "MATCHED",
            "label": top["aoi"],
            "confidence": confidence,
            "reason": "multi_source_weighted_object_evidence",
        }
        if single_frame_match:
            final["match_rule"] = "short_fixation_single_frame"
    elif runner is not None and margin < config.ambiguous_margin_maximum:
        final = {
            "status": "AMBIGUOUS",
            "label": top["aoi"],
            "runner_up": runner["aoi"],
            "confidence": "LOW",
            "reason": "aoi_margin_below_threshold",
        }
    else:
        final = {
            "status": "NOT_MATCHED",
            "label": "none",
            "confidence": "LOW",
            "reason": "top_score_or_margin_below_threshold",
        }

    return frame_rows, {
        "summary": summary,
        "aoi_summary": summary,
        "final": final,
        "top_aoi": top["aoi"] if top else "none",
        "top_score": top["mean_score"] if top else 0.0,
        "margin": margin,
    }


def _sparse_confidence_policy_v3(config: WeightedMappingV3Config) -> dict[str, Any]:
    """Expose stable confidence/routing policy without experimental gate fields."""
    return {
        "name": "fixation_saliency_weighted_evidence_v3",
        "version": "v3_fixation_saliency_v1" if config.enable_fixation_saliency else "v3_evidence_scheduling_v1",
        "calibration_status": "saliency_weighted_active" if config.enable_fixation_saliency else "provisional_baseline",
        "enable_fixation_saliency": config.enable_fixation_saliency,
        "saliency_parameters": {
            "sigma_min_ratio": config.saliency_sigma_min_ratio,
            "sigma_max_ratio": config.saliency_sigma_max_ratio,
            "focus_blur_ksize": config.focus_background_blur_ksize,
            "focus_attenuation": config.focus_background_attenuation,
            "weighted_inlier_mass_threshold": config.weighted_inlier_mass_threshold,
            "weighted_inlier_ratio_threshold": config.weighted_inlier_ratio_threshold,
            "saliency_attribution_min_center_mass": config.saliency_attribution_min_center_mass,
        } if config.enable_fixation_saliency else None,
        "routing_thresholds": {
            name: getattr(config, name)
            for name in (
                "skip_dino_cosine", "skip_dino_margin",
                "skip_spatial_support", "competitor_spatial_ratio",
                "defer_dino_cosine", "defer_dino_margin",
                "reference_union_top_k",
                "confidence_min_consistent_frames",
            )
        },
        "geometry_view_policy": config.geometry_view_policy,
        "rescue_budget": {
            "max_deferred_candidates_per_frame": config.max_deferred_candidates_per_frame,
            "max_deferred_candidates_per_fixation": config.max_deferred_candidates_per_fixation,
            "max_rescue_rounds": config.max_rescue_rounds,
        },
        "geometry_confidence_medium_threshold": float(config.sparse_geometry_medium_threshold),
        "geometry_confidence_high_threshold": float(config.sparse_geometry_high_threshold),
        "skipped_sufficient_is_distinct_from_deferred": True,
        "deferred_and_unavailable_are_not_failures_or_ood_proof": True,
        "geometry_score_is_not_final_confidence": True,
        "identity_resolution_required_for_high": True,
        "partial_geometry_cannot_be_complete_verified": True,
        "saliency_weighted_spatial_attribution": config.enable_fixation_saliency,
    }


def apply_sparse_geometry_confidence_v3(
    frames: Sequence[Mapping[str, Any]],
    fusion: Mapping[str, Any],
    config: WeightedMappingV3Config,
    local: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Rate confidence from verified geometry and preserve sparse-route meaning."""
    result = dict(fusion)
    legacy_summary = fusion.get("aoi_summary")
    policy = _sparse_confidence_policy_v3(config)
    if not isinstance(legacy_summary, list):
        result["sparse_geometry_confidence"] = {
            "policy": policy,
            "applied": False,
            "reason": "missing_aoi_summary",
        }
        return result

    def row_frame_index(row: Mapping[str, Any]) -> int | Any:
        value = row.get("frame_index")
        try:
            return int(value)
        except (TypeError, ValueError):
            return value

    def geometry_score(row: Mapping[str, Any]) -> float:
        return finite_score(row.get("lightglue_strength"), 0.0)

    def geometry_status(row: Mapping[str, Any]) -> str:
        return str(row.get("geometry_status") or "UNAVAILABLE").upper()

    def key_for(row: Mapping[str, Any]) -> tuple[int, str]:
        return int(row["frame_index"]), str(row["region_id"])

    def route_for(row: Mapping[str, Any]) -> Mapping[str, Any]:
        route = row.get("routing", {})
        return route if isinstance(route, Mapping) else {}

    def local_for(row: Mapping[str, Any]) -> Mapping[str, Any]:
        return local_by_key.get(key_for(row), {})

    def explicitly_verified_for_aoi(row: Mapping[str, Any], label: str) -> bool:
        visual_flag = row.get("visually_verified")
        visual_verified = visual_flag is True or (
            isinstance(visual_flag, np.bool_) and bool(visual_flag)
        )
        verified_aoi = str(row.get("verified_aoi", "none"))
        verified_aois = row.get("verified_aois", [])
        return (
            visual_verified
            or verified_aoi == label
            or isinstance(verified_aois, (list, tuple, set))
            and label in verified_aois
        )

    representatives_by_aoi: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for frame in frames:
        representatives = frame.get("representative_by_aoi", {})
        if not isinstance(representatives, Mapping):
            continue
        for label, row in representatives.items():
            if isinstance(row, Mapping):
                representatives_by_aoi[str(label)].append(row)

    local_by_key = {
        (int(row["frame_index"]), str(row["region_id"])): row
        for row in local
    }
    updated_summary: list[dict[str, Any]] = []
    confidence_by_aoi: dict[str, dict[str, Any]] = {}

    for legacy in legacy_summary:
        if not isinstance(legacy, Mapping):
            continue
        label = str(legacy.get("aoi", "none"))
        rows = representatives_by_aoi.get(label, [])
        evaluated_rows = [
            row for row in rows if geometry_status(row) not in {"SKIPPED", "UNAVAILABLE"}
        ]
        skipped_rows = [row for row in rows if geometry_status(row) == "SKIPPED"]
        unavailable_rows = [row for row in rows if geometry_status(row) == "UNAVAILABLE"]
        verified_rows = [
            row for row in evaluated_rows
            if geometry_status(row) == "VERIFIED" and explicitly_verified_for_aoi(row, label)
        ]

        representatives_by_frame = {
            int(row["frame_index"]): row for row in rows if row.get("frame_index") is not None
        }

        def local_spatial_support(row: Mapping[str, Any]) -> float:
            route = route_for(local_for(row))
            if "spatial_support_score" in route:
                return finite_score(route.get("spatial_support_score"), 0.0)
            return finite_score(local_for(row).get("spatial_support_score"), 0.0)

        def relevant_candidate(candidate: Mapping[str, Any]) -> bool:
            try:
                representative = representatives_by_frame.get(int(candidate["frame_index"]))
            except (KeyError, TypeError, ValueError):
                return False
            if representative is None:
                return False
            if str(candidate.get("region_id")) == str(representative.get("region_id")):
                return True
            representative_support = local_spatial_support(representative)
            route = route_for(candidate)
            candidate_support = finite_score(
                route.get("spatial_support_score", candidate.get("spatial_support_score")), 0.0
            )
            return candidate_support >= max(
                config.spatial_shortlist_min_support,
                representative_support * config.competitor_spatial_ratio,
            )

        related_local = [row for row in local if relevant_candidate(row)]
        representative_keys = {key_for(row) for row in rows}
        conflict_rows = [
            row for row in related_local
            if key_for(row) in representative_keys
            and (
                str(row.get("geometry_status", "")).upper() == "CONFLICT"
                or (
                    str(row.get("geometry_status", "")).upper() == "VERIFIED"
                    and str(row.get("verified_aoi", "none")) != label
                )
            )
        ]
        spatial_attribution_candidates = [
            row for row in related_local
            if key_for(row) not in representative_keys
            and (
                str(row.get("geometry_status", "")).upper() == "CONFLICT"
                or row.get("routing_action") == "DEFER"
                or (
                    str(row.get("geometry_status", "")).upper() == "VERIFIED"
                    and str(row.get("verified_aoi", "none")) != label
                )
            )
        ]
        unresolved_candidates = [
            row for row in related_local
            if key_for(row) in representative_keys
            and str(row.get("geometry_status", "")).upper() == "UNAVAILABLE"
        ]
        deferred_candidates = [row for row in related_local if row.get("routing_action") == "DEFER"]
        identity_unresolved_rows = [
            row for row in rows
            if route_for(local_for(row)).get("identity_audit", {}).get("status") != "resolved"
        ]
        sufficient_rows = [
            row for row in skipped_rows
            if local_for(row).get("reason") == "sufficient_identity_evidence"
            and route_for(local_for(row)).get("sufficient_aoi") == label
        ]
        sufficient_keys = {key_for(row) for row in sufficient_rows}
        verified_keys = {key_for(row) for row in verified_rows}
        resolved_rows = [
            row for row in rows
            if key_for(row) in sufficient_keys
            or (
                key_for(row) in verified_keys
                and finite_score(row.get("identity_source_count"), 0.0) >= 2
                and geometry_score(row) >= config.sparse_geometry_high_threshold
            )
        ]

        evaluated_scores = [geometry_score(row) for row in evaluated_rows]
        support_frame_count = len(rows)
        evaluated_count = len(evaluated_rows)
        verified_count = len(verified_rows)
        evaluated_coverage = evaluated_count / max(1, support_frame_count)
        verified_coverage = verified_count / max(1, support_frame_count)
        verified_evaluated_coverage = verified_count / max(1, evaluated_count)
        evaluated_mean = float(np.mean(evaluated_scores)) if evaluated_scores else 0.0
        evaluated_median = float(np.median(evaluated_scores)) if evaluated_scores else 0.0
        all_support_mean = finite_score(legacy.get("mean_geometry_score"), 0.0)
        skip_reasons = [str(local_for(row).get("reason", "unknown")) for row in skipped_rows]
        reason_counts = {reason: skip_reasons.count(reason) for reason in sorted(set(skip_reasons))}

        updated = dict(legacy)
        updated.update(
            {
                "sufficient_evidence_frames": len(sufficient_rows),
                "sufficient_evidence_coverage": len(sufficient_rows) / max(1, len(rows)),
                "resolved_multisource_coverage": len(resolved_rows) / max(1, len(rows)),
                "skip_reasons": reason_counts,
                "all_support_geometry_mean": all_support_mean,
                "geometry_evaluated_frames": evaluated_count,
                "geometry_skipped_frames": len(skipped_rows),
                "geometry_unavailable_frames": len(unavailable_rows),
                "geometry_verified_frames": verified_count,
                "geometry_conflict_frames": len({row_frame_index(row) for row in conflict_rows}),
                "geometry_conflict_candidates": [
                    {
                        "frame_index": row.get("frame_index"),
                        "region_id": row.get("region_id"),
                        "verified_aoi": row.get("verified_aoi"),
                    }
                    for row in conflict_rows
                ],
                "unresolved_candidate_count": len(unresolved_candidates),
                "deferred_candidate_count": len(deferred_candidates),
                "identity_resolution_unavailable_frames": len(identity_unresolved_rows),
                "deferred_candidates": [
                    {
                        "frame_index": row.get("frame_index"),
                        "region_id": row.get("region_id"),
                        "reason": row.get("reason"),
                    }
                    for row in deferred_candidates
                ],
                "spatial_attribution_candidates": [
                    {
                        "frame_index": row.get("frame_index"),
                        "region_id": row.get("region_id"),
                        "verified_aoi": row.get("verified_aoi"),
                        "routing_action": row.get("routing_action"),
                    }
                    for row in spatial_attribution_candidates
                ],
                "relevant_geometry_candidates": [
                    {"frame_index": row.get("frame_index"), "region_id": row.get("region_id")}
                    for row in related_local
                ],
                "geometry_evaluation_coverage": float(evaluated_coverage),
                "geometry_verified_coverage": float(verified_coverage),
                "geometry_verified_evaluated_coverage": float(verified_evaluated_coverage),
                "evaluated_geometry_mean": evaluated_mean,
                "evaluated_geometry_median": evaluated_median,
                "geometry_evaluated_frame_list": [row_frame_index(row) for row in evaluated_rows],
                "geometry_skipped_frame_list": [row_frame_index(row) for row in skipped_rows],
                "geometry_unavailable_frame_list": [row_frame_index(row) for row in unavailable_rows],
                "geometry_verified_frame_list": [row_frame_index(row) for row in verified_rows],
                "geometry_conflict_frame_list": sorted(
                    {row_frame_index(row) for row in conflict_rows}
                ),
            }
        )

        if conflict_rows:
            confidence, confidence_reason = "LOW", "geometry_conflict_present"
        elif spatial_attribution_candidates or any(
            row.get("reason") == "spatial_attribution_ambiguity" for row in deferred_candidates
        ):
            confidence, confidence_reason = "AMBIGUOUS", "unresolved_spatial_attribution_ambiguity"
        elif unresolved_candidates or unavailable_rows:
            confidence = "MEDIUM" if sufficient_rows or resolved_rows else "LOW"
            confidence_reason = "verification_unavailable_not_failure"
        elif deferred_candidates:
            confidence = "MEDIUM" if sufficient_rows or resolved_rows else "LOW"
            confidence_reason = "deferred_identity_evidence_not_failure"
        elif (
            len(resolved_rows) == len(rows) == len(frames)
            and len(rows) >= config.confidence_min_consistent_frames
            and not identity_unresolved_rows
            and all(
                frame.get("top_aoi") == label
                and finite_score(frame.get("top_score"), 0.0)
                - finite_score(frame.get("runner_up_score"), 0.0)
                >= config.matched_margin_minimum
                for frame in frames
            )
        ):
            confidence, confidence_reason = "HIGH", "consistent_multiframe_multisource_evidence"
        elif sufficient_rows or resolved_rows:
            confidence = "MEDIUM"
            confidence_reason = (
                "identity_resolution_unavailable"
                if identity_unresolved_rows
                else "partial_multisource_resolution"
            )
        elif evaluated_mean >= float(config.sparse_geometry_medium_threshold):
            confidence, confidence_reason = "MEDIUM", "evaluated_geometry_meets_medium_threshold"
        else:
            confidence, confidence_reason = "LOW", "evaluated_geometry_below_medium_threshold"

        updated["sparse_geometry_confidence"] = confidence
        updated["sparse_geometry_confidence_reason"] = confidence_reason
        updated_summary.append(updated)
        confidence_by_aoi[label] = {
            "confidence": confidence,
            "reason": confidence_reason,
            "evaluated_geometry_mean": evaluated_mean,
            "geometry_evaluation_coverage": evaluated_coverage,
            "geometry_verified_frames": verified_count,
        }

    result["aoi_summary"] = updated_summary
    result["sparse_geometry_confidence"] = {
        "policy": policy,
        "applied": True,
        "by_aoi": confidence_by_aoi,
        "candidate_decisions": [
            {
                "frame_index": row.get("frame_index"),
                "region_id": row.get("region_id"),
                "initial_routing_action": row.get("initial_routing_action", row.get("routing_action")),
                "routing_action": row.get("routing_action"),
                "decision": row.get("decision"),
                "reason": row.get("reason"),
                "geometry_complete": row.get("geometry_complete"),
                "error_stage": row.get("error_stage"),
            }
            for row in local
        ],
    }

    original_final = fusion.get("final")
    final = dict(original_final) if isinstance(original_final, Mapping) else original_final
    top_aoi = str(fusion.get("top_aoi", "none"))
    top_confidence = confidence_by_aoi.get(top_aoi)
    if isinstance(final, dict) and str(final.get("status")) == "MATCHED" and top_confidence:
        prior_final = dict(final)
        final["confidence"] = top_confidence["confidence"]
        final["confidence_reason"] = top_confidence["reason"]
        if top_confidence["confidence"] == "AMBIGUOUS":
            final["pre_resolution_final"] = prior_final
            final.update(
                status="AMBIGUOUS",
                confidence="LOW",
                reason="unresolved_spatial_attribution_ambiguity",
                resolution_note="candidate identities retained; attribution requires more evidence",
            )
    if final is not None:
        result["final"] = final
    return result
