"""Semantic spatial attribution, sample ranking, and fixation evidence aggregation."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

from headgaze_v01.application.aoi.composite.contracts import (
    AoiStrategyKind,
    CompositeMappingConfig,
    ResolvedAoiBinding,
    StrategyFixationEvidence,
)
from headgaze_v01.application.aoi.composite.pretrained_provider import DetectedObject
from headgaze_v01.application.aoi.composite.source_inputs import CanonicalGazeSample
from headgaze_v01.application.aoi.review_hint import DOMINANT_OBJECT_REASON_PREFIX


@dataclass(frozen=True)
class SampleCandidateObject:
    sample_id: str
    frame_idx: int
    object_id: str
    raw_class: str
    class_id: int
    detector_score: float
    geometry_quality: float
    spatial_support: float
    match_score: float
    evidence_origin: str = "direct_detection"  # "direct_detection" | "not_evaluated"


@dataclass(frozen=True)
class RawClassEvidence:
    raw_class: str
    support_frames_count: int
    support_time_ms: float
    avg_detector_score: float
    avg_match_score: float
    candidate_object_ids: tuple[str, ...]


# Box plausibility ---------------------------------------------------------
#
# A pretrained road-scene detector (BDD100K) has no class for the ego cabin,
# dashboard or a phone.  When the head-mounted camera looks down or sideways
# it often frames the whole cabin as one low-confidence "car".  These rules
# reject boxes whose geometry/confidence is implausible for a road object.

BOX_REJECT_OVERSIZED = "oversized"
BOX_REJECT_EDGE_LARGE = "edge_large"
BOX_REJECT_LARGE_LOW_CONF = "large_low_conf"


def box_plausibility(
    obj: DetectedObject,
    config: Optional[CompositeMappingConfig],
    image_width: int,
    image_height: int,
) -> Optional[str]:
    """Return the rejection reason for an implausible box, or None when it is usable.

    Needs the real frame size; with an unknown size (0) no box is rejected.
    """
    if image_width <= 0 or image_height <= 0:
        return None
    cfg = config or CompositeMappingConfig()
    x1, y1, x2, y2 = (float(v) for v in obj.bbox_xyxy)
    frame_area = float(image_width) * float(image_height)
    area_fraction = max(0.0, x2 - x1) * max(0.0, y2 - y1) / frame_area

    max_fraction = float(cfg.pretrained_max_box_area_fraction or 0.0)
    if 0.0 < max_fraction < 1.0 and area_fraction > max_fraction:
        return BOX_REJECT_OVERSIZED

    edge_fraction = float(cfg.pretrained_edge_box_area_fraction or 0.0)
    if edge_fraction > 0.0 and area_fraction > edge_fraction:
        margin = float(cfg.pretrained_edge_margin_px)
        touches_left = x1 <= margin
        touches_top = y1 <= margin
        touches_right = x2 >= image_width - margin
        touches_bottom = y2 >= image_height - margin
        edges = int(touches_left) + int(touches_top) + int(touches_right) + int(touches_bottom)
        if touches_bottom or edges >= 2:
            return BOX_REJECT_EDGE_LARGE

    large_fraction = float(cfg.pretrained_large_box_area_fraction or 0.0)
    if (
        large_fraction > 0.0
        and area_fraction > large_fraction
        and float(obj.confidence) < float(cfg.pretrained_large_box_min_conf)
    ):
        return BOX_REJECT_LARGE_LOW_CONF
    return None


# Gaussian gaze support ----------------------------------------------------
#
# Spatial support is the Gaussian gaze mass inside a box, the same kernel
# form as the Frame-AOI saliency field.  The sigma is the gaze uncertainty:
#   * "fixed_px": ``pretrained_gaze_sigma_px`` (default 25 px ~ 1.3 deg at
#     1080p, eye-tracker + scene->action sync error);
#   * "v3_roi": the V3 saliency sigma rule (fixation/weighted_core_v3.
#     ContinuousSaliencyField with default WeightedMappingV3Config): a
#     gaze-centred square ROI of side 0.60 * min(W, H); sigma = clip(0.08 *
#     diag, max(12 px, 0.05 * diag), 0.35 * diag) -> ~73 px at 1080p.  That
#     scale is meant for weighting reference-match keypoints and, measured on
#     recording 790, attaches many gazes on empty road to nearby vehicles.
# Constants are kept here so composite does not depend on the V3 runtime.

_V3_ROI_RATIO = 0.60
_V3_CORE_RADIUS_RATIO = 0.08
_V3_SIGMA_MIN_RATIO = 0.05
_V3_SIGMA_MAX_RATIO = 0.35
_V3_UNCERTAINTY_FLOOR_PX = 12.0


def gaze_sigma_px(
    config: Optional[CompositeMappingConfig],
    image_width: int,
    image_height: int,
) -> Optional[float]:
    """Gaze uncertainty sigma in pixels, or None for the legacy point-in-box test."""
    cfg = config or CompositeMappingConfig()
    mode = str(getattr(cfg, "pretrained_gaze_sigma_mode", "fixed_px") or "fixed_px").lower()
    if mode == "binary" or image_width <= 0 or image_height <= 0:
        return None
    if mode == "v3_roi":
        side = _V3_ROI_RATIO * float(min(image_width, image_height))
        diag = math.hypot(side, side)
        nominal = _V3_CORE_RADIUS_RATIO * diag
        lo = max(_V3_UNCERTAINTY_FLOOR_PX, _V3_SIGMA_MIN_RATIO * diag)
        hi = _V3_SIGMA_MAX_RATIO * diag
        return float(min(max(nominal, lo), hi))
    sigma = float(getattr(cfg, "pretrained_gaze_sigma_px", 25.0) or 0.0)
    return sigma if sigma > 0.0 else None


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def gaussian_box_support(
    x: float,
    y: float,
    bbox_xyxy: Sequence[float],
    sigma: float,
) -> float:
    """Normalised Gaussian gaze mass inside an axis-aligned box, in [0, 1].

    The Gaussian mass of the box is divided, per axis, by the mass the same
    box would capture when centred on the gaze.  So a gaze in the middle of
    the box scores ~1 whatever the box size (a 30 px traffic sign is not
    penalised for being small), a gaze on the box edge scores ~0.5 for a
    large box, and a gaze just outside a box keeps some support that decays
    on the scale of the gaze uncertainty.
    """
    x1, y1, x2, y2 = (float(v) for v in bbox_xyxy)
    if x2 <= x1 or y2 <= y1 or sigma <= 0.0:
        return 0.0
    support = 1.0
    for g, lo, hi in ((float(x), x1, x2), (float(y), y1, y2)):
        mass = _phi((hi - g) / sigma) - _phi((lo - g) / sigma)
        half = (hi - lo) / 2.0
        best = _phi(half / sigma) - _phi(-half / sigma)
        if best <= 1e-12:
            return 0.0
        support *= max(0.0, min(1.0, mass / best))
    return float(support)


def sample_box_support(
    x: float,
    y: float,
    bbox_xyxy: Sequence[float],
    sigma: Optional[float],
) -> float:
    """Spatial support of one gaze sample for a box (legacy binary when sigma is None)."""
    if sigma is None:
        x1, y1, x2, y2 = bbox_xyxy
        return 1.0 if (x1 <= x <= x2 and y1 <= y <= y2) else 0.0
    return gaussian_box_support(x, y, bbox_xyxy, sigma)


def rank_sample_objects(
    sample: CanonicalGazeSample,
    frame_objects: Sequence[DetectedObject],
    config: Optional[CompositeMappingConfig] = None,
    image_width: int = 1920,
    image_height: int = 1080,
) -> tuple[SampleCandidateObject, ...]:
    """Spatially gate and rank detected objects for one gaze sample into Top-K candidates.

    Implausible boxes (see :func:`box_plausibility`) are skipped.  Spatial
    support is the Gaussian gaze support (:func:`gaussian_box_support`) when
    the frame size is known and ``pretrained_gaze_sigma_mode`` is not
    ``"binary"``, otherwise the legacy point-in-box test.
    """
    if not sample.gaze_valid or not sample.in_bounds:
        return ()

    cfg = config or CompositeMappingConfig()
    x = sample.x_px
    y = sample.y_px
    sigma = gaze_sigma_px(cfg, image_width, image_height)
    min_support = float(cfg.pretrained_min_spatial_support) if sigma is not None else 1.0

    candidates: list[SampleCandidateObject] = []
    for obj in frame_objects:
        if box_plausibility(obj, cfg, image_width, image_height) is not None:
            continue
        spatial_support = sample_box_support(x, y, obj.bbox_xyxy, sigma)
        if spatial_support <= 0.0 or spatial_support < min_support:
            continue
        geom_quality = 1.0 if obj.geometry_kind == "SAM_REFINED" else 0.8
        w_det = cfg.pretrained_w_detector
        w_geom = cfg.pretrained_w_geometry
        match_score = spatial_support * (w_det * obj.confidence + w_geom * geom_quality)

        candidates.append(
            SampleCandidateObject(
                sample_id=sample.sample_id,
                frame_idx=sample.frame_idx,
                object_id=obj.object_id,
                raw_class=obj.class_name,
                class_id=obj.class_id,
                detector_score=obj.confidence,
                geometry_quality=geom_quality,
                spatial_support=spatial_support,
                match_score=match_score,
            )
        )

    # Sort descending by match_score
    candidates.sort(key=lambda item: item.match_score, reverse=True)
    return tuple(candidates[: cfg.pretrained_top_k])


def filtered_frame_objects(
    detected_frames: Sequence[tuple[int, Sequence[DetectedObject]]],
    config: Optional[CompositeMappingConfig],
    image_width: int,
    image_height: int,
) -> list[dict]:
    """Audit rows for every detection rejected by :func:`box_plausibility`."""
    rows: list[dict] = []
    if image_width <= 0 or image_height <= 0:
        return rows
    frame_area = float(image_width) * float(image_height)
    for frame_idx, objects in detected_frames:
        for obj in objects:
            reason = box_plausibility(obj, config, image_width, image_height)
            if reason is None:
                continue
            x1, y1, x2, y2 = (float(v) for v in obj.bbox_xyxy)
            rows.append(
                {
                    "frame_idx": int(frame_idx),
                    "object_id": obj.object_id,
                    "class_name": obj.class_name,
                    "confidence": float(obj.confidence),
                    "bbox_xyxy": [x1, y1, x2, y2],
                    "area_fraction": round(max(0.0, x2 - x1) * max(0.0, y2 - y1) / frame_area, 4),
                    "reason": reason,
                }
            )
    return rows


def aggregate_fixation_evidence(
    fixation_id: str,
    samples: Sequence[CanonicalGazeSample],
    sample_candidates: Mapping[str, Sequence[SampleCandidateObject]],
    config: Optional[CompositeMappingConfig] = None,
) -> tuple[RawClassEvidence, ...]:
    """Aggregate sample-level candidate objects into class-level evidence across distinct frames."""
    if not samples:
        return ()

    # Group by raw class across unique video frames (prevent high-frequency duplicates inflating count)
    class_frames: dict[str, dict[int, list[SampleCandidateObject]]] = {}
    total_samples = len(samples)
    duration_ms = float(samples[-1].t_session_us - samples[0].t_session_us) / 1000.0 if total_samples > 1 else 10.0

    for sample in samples:
        cands = sample_candidates.get(sample.sample_id, ())
        for cand in cands:
            class_frames.setdefault(cand.raw_class, {}).setdefault(cand.frame_idx, []).append(cand)

    raw_evidences: list[RawClassEvidence] = []
    for raw_class, frame_dict in class_frames.items():
        unique_frames = len(frame_dict)
        # Average top candidate score per frame
        frame_match_scores = [max(c.match_score for c in c_list) for c_list in frame_dict.values()]
        frame_det_scores = [max(c.detector_score for c in c_list) for c_list in frame_dict.values()]

        avg_match = sum(frame_match_scores) / float(unique_frames) if unique_frames > 0 else 0.0
        avg_det = sum(frame_det_scores) / float(unique_frames) if unique_frames > 0 else 0.0

        all_obj_ids = tuple(sorted({c.object_id for c_list in frame_dict.values() for c in c_list}))

        # Estimate support time proportional to supporting frames
        support_time = duration_ms * (float(unique_frames) / max(len(set(s.frame_idx for s in samples)), 1))

        raw_evidences.append(
            RawClassEvidence(
                raw_class=raw_class,
                support_frames_count=unique_frames,
                support_time_ms=support_time,
                avg_detector_score=avg_det,
                avg_match_score=avg_match,
                candidate_object_ids=all_obj_ids,
            )
        )

    raw_evidences.sort(key=lambda e: e.avg_match_score, reverse=True)
    return tuple(raw_evidences)


def map_semantic_aoi(
    fixation_key: tuple[str, str, str, str],
    raw_evidences: Sequence[RawClassEvidence],
    enabled_semantic_bindings: Sequence[ResolvedAoiBinding],
    config: Optional[CompositeMappingConfig] = None,
) -> tuple[StrategyFixationEvidence, ...]:
    """Map raw class detections to defined semantic AOIs without silently dropping dominant out-of-library classes."""
    cfg = config or CompositeMappingConfig()
    if not raw_evidences or not enabled_semantic_bindings:
        # No detection or no bindings
        return (
            StrategyFixationEvidence(
                fixation_key=fixation_key,
                strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
                aoi_id="",
                native_status="NOT_MATCHED",
                reason="No candidate semantic objects detected",
            ),
        )

    # Check top-1 raw detection
    top_raw = raw_evidences[0]

    # Map each enabled semantic AOI to raw class evidences
    aoi_matches: list[tuple[ResolvedAoiBinding, RawClassEvidence]] = []
    for b in enabled_semantic_bindings:
        if not b.semantic_binding:
            continue
        accepted_classes = set(b.semantic_binding.raw_class_names) | {b.semantic_binding.canonical_semantic_key}
        # Find best matching raw evidence
        matching_ev = next((ev for ev in raw_evidences if ev.raw_class in accepted_classes), None)
        if matching_ev is not None:
            aoi_matches.append((b, matching_ev))

    if not aoi_matches:
        # Dominant detection was outside library classes
        return (
            StrategyFixationEvidence(
                fixation_key=fixation_key,
                strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
                aoi_id="",
                native_status="NOT_MATCHED",
                native_score=top_raw.avg_match_score,
                reason=f"Top detected class '{top_raw.raw_class}' is outside defined library AOIs",
                candidate_object_ids=top_raw.candidate_object_ids,
                raw_class=top_raw.raw_class,
            ),
        )

    # Sort matching AOIs by their raw evidence score
    aoi_matches.sort(key=lambda pair: pair[1].avg_match_score, reverse=True)

    # Check if dominant top-1 detection was not among the library matches
    # (i.e. top raw class belongs to an unmapped class, do NOT silently promote lower match!)
    best_matching_raw = aoi_matches[0][1]
    if top_raw.raw_class != best_matching_raw.raw_class and top_raw.avg_match_score > best_matching_raw.avg_match_score:
        return (
            StrategyFixationEvidence(
                fixation_key=fixation_key,
                strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
                aoi_id=aoi_matches[0][0].aoi_id,
                native_status="NOT_MATCHED",
                native_score=best_matching_raw.avg_match_score,
                reason=f"{DOMINANT_OBJECT_REASON_PREFIX} '{top_raw.raw_class}' ({top_raw.avg_match_score:.2f}) beats library match '{best_matching_raw.raw_class}' ({best_matching_raw.avg_match_score:.2f})",
                raw_class=top_raw.raw_class,
            ),
        )

    results: list[StrategyFixationEvidence] = []
    for idx, (binding, ev) in enumerate(aoi_matches):
        score = ev.avg_match_score
        is_above_threshold = score >= cfg.pretrained_min_score

        if idx == 0:
            margin = (
                score - aoi_matches[1][1].avg_match_score
                if len(aoi_matches) > 1
                else 1.0
            )
            if not is_above_threshold:
                status = "NOT_MATCHED"
                reason = f"Score {score:.3f} below threshold {cfg.pretrained_min_score:.3f}"
            elif len(aoi_matches) > 1 and margin < cfg.pretrained_lead_margin:
                status = "AMBIGUOUS"
                reason = f"Margin {margin:.3f} below lead margin {cfg.pretrained_lead_margin:.3f}"
            else:
                status = "MATCHED"
                reason = ""
        else:
            status = "NOT_MATCHED"
            margin = 0.0
            reason = "Subordinate to top semantic candidate"

        results.append(
            StrategyFixationEvidence(
                fixation_key=fixation_key,
                strategy_kind=AoiStrategyKind.PRETRAINED_YOLO,
                aoi_id=binding.aoi_id,
                native_status=status,
                native_score=score,
                native_margin=margin,
                support_frames=ev.support_frames_count,
                support_time_ms=ev.support_time_ms,
                candidate_object_ids=ev.candidate_object_ids,
                reason=reason,
                geometry_kind="BBOX_FALLBACK",
                analysis_source_id=binding.analysis_source_id,
                model_asset_id=binding.semantic_binding.model_asset_id if binding.semantic_binding else None,
                model_revision=binding.semantic_binding.model_revision if binding.semantic_binding else None,
                raw_class=ev.raw_class,
            )
        )

    return tuple(results)
