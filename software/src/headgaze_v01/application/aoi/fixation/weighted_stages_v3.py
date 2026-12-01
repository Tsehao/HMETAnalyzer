"""Software-native P1/P2 stages copied from the stable AOI Mapping V3 path.

The stage contracts intentionally mirror the stable script's candidate and ROI
fields so the proposal/retrieval phases do not need Test_Mapping imports.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

from headgaze_v01.application.aoi.fixation.contracts import WeightedMappingV3Config
from headgaze_v01.application.aoi.fixation.weighted_context_v3 import (
    WeightedMappingV3FixationContext,
)
from headgaze_v01.application.aoi.fixation.geometry import (
    build_gaze_core_mask,
    compute_gaussian_gaze_probability_map,
    compute_mask_core_iou,
    compute_signed_mask_distance,
)


_TEMPORAL_STABILITY_SHORTLIST_SIZE = 2
_SELECTION_MODE = "temporal_diverse"
_P4S_GAZE_CORE_RADIUS_RATIO = 0.05


@dataclass(frozen=True, slots=True)
class CandidateFrameV3:
    frame_index: int
    rank: int
    source_gaze_xy: tuple[float, float]
    working_gaze_xy: tuple[float, float]
    selected: bool
    temporal_bin: int
    gaze_instability: float
    legacy_rank: int
    legacy_selected: bool
    temporal_diverse_selected: bool


@dataclass(frozen=True, slots=True)
class GazeContextROIMetaV3:
    frame_index: int
    gaze_x: float
    gaze_y: float
    bbox_x0: int
    bbox_y0: int
    bbox_x1: int
    bbox_y1: int
    requested_side_px: int
    actual_width_px: int
    actual_height_px: int
    clipped_left: bool
    clipped_right: bool
    clipped_top: bool
    clipped_bottom: bool
    roi_ratio: float

    @property
    def local_gaze_x(self) -> float:
        return float(self.gaze_x - self.bbox_x0)

    @property
    def local_gaze_y(self) -> float:
        return float(self.gaze_y - self.bbox_y0)


def coverage_ratio_v3(mode: str) -> float:
    ratios = {"fast": 1.0, "medium": 0.5, "slow": 0.25}
    try:
        return ratios[mode]
    except KeyError as exc:
        raise ValueError(f"Unknown coverage_mode: {mode!r}") from exc


def _local_quality(frame: np.ndarray, gaze: Sequence[float]) -> float:
    height, width = frame.shape[:2]
    x, y = int(round(float(gaze[0]))), int(round(float(gaze[1])))
    radius = max(18, min(height, width) // 10)
    roi = frame[
        max(0, y - radius) : min(height, y + radius),
        max(0, x - radius) : min(width, x + radius),
    ]
    if roi.size == 0:
        return 0.0
    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)
    sharpness = math.log1p(float(cv2.Laplacian(gray, cv2.CV_32F).var()))
    contrast = math.log1p(float(gray.std()))
    return 0.7 * sharpness + 0.3 * contrast


def _rank_frames_neutral(
    frames: Sequence[np.ndarray],
    gazes: Sequence[Sequence[float]],
    indices: Sequence[int],
    *,
    top_k: int,
) -> list[int]:
    if not (len(frames) == len(gazes) == len(indices)):
        raise ValueError("frame/gaze/index lengths differ")
    raw = np.asarray(
        [_local_quality(frame, gaze) for frame, gaze in zip(frames, gazes, strict=True)],
        dtype=float,
    )
    low = float(raw.min(initial=0.0))
    high = float(raw.max(initial=0.0))
    quality = np.full(len(raw), 0.5) if high - low < 1e-8 else (raw - low) / (high - low)
    target = max(1, min(int(top_k), len(indices)))
    gap = max(1, len(indices) // max(2, target * 2))
    ordered = sorted(range(len(indices)), key=lambda index: (-float(quality[index]), int(indices[index])))
    selected: list[int] = []
    for ordinal in ordered:
        if all(abs(ordinal - chosen) >= gap for chosen in selected):
            selected.append(ordinal)
        if len(selected) == target:
            break
    for ordinal in ordered:
        if ordinal not in selected:
            selected.append(ordinal)
        if len(selected) == target:
            break
    return [int(indices[index]) for index in selected]


def _gaze_instability(
    frame_indices: Sequence[int],
    gaze_by_frame: dict[int, tuple[float, float]],
    *,
    frame_width: int,
    frame_height: int,
) -> dict[int, float]:
    ordered = sorted(int(index) for index in frame_indices)
    diagonal = max(1.0, float(math.hypot(frame_width, frame_height)))
    result: dict[int, float] = {}
    for ordinal, frame_index in enumerate(ordered):
        gaze_x, gaze_y = gaze_by_frame[frame_index]
        distances: list[float] = []
        if ordinal > 0:
            previous_x, previous_y = gaze_by_frame[ordered[ordinal - 1]]
            distances.append(math.hypot(gaze_x - previous_x, gaze_y - previous_y))
        if ordinal + 1 < len(ordered):
            next_x, next_y = gaze_by_frame[ordered[ordinal + 1]]
            distances.append(math.hypot(gaze_x - next_x, gaze_y - next_y))
        result[frame_index] = (sum(distances) / len(distances) if distances else 0.0) / diagonal
    return result


def _split_temporal_bins(indices: Sequence[int], bins: int) -> list[list[int]]:
    if bins <= 1 or len(indices) <= 1:
        return [list(indices)]
    return [part.tolist() for part in np.array_split(np.asarray(indices), min(bins, len(indices))) if len(part)]


def select_candidate_frames_v3(
    context: WeightedMappingV3FixationContext,
    config: WeightedMappingV3Config,
) -> list[CandidateFrameV3]:
    """Stable AOI-neutral clarity ranking plus temporal-diverse selection."""
    indices = list(context.frame_indices)
    if not indices:
        raise ValueError("fixation context contains no frames")
    frames = [context.frames[index] for index in indices]
    gazes = [context.working_gaze_by_frame[index] for index in indices]
    full_eval_limit = max(0, int(config.short_fixation_full_eval_max_frames))
    if len(indices) <= full_eval_limit:
        # Short fixations must be evaluated on every frame: with coverage
        # subsampling they can yield a single evaluated frame and could then
        # never satisfy the matched_min_support_frames gate.
        selected_count = len(indices)
    else:
        selected_count = max(1, math.ceil(len(indices) * coverage_ratio_v3(config.coverage_mode)))
    neutral_order = _rank_frames_neutral(frames, gazes, indices, top_k=len(indices))
    neutral_rank = {frame: rank for rank, frame in enumerate(neutral_order, start=1)}
    instability = _gaze_instability(
        indices,
        dict(context.working_gaze_by_frame),
        frame_width=context.working_width,
        frame_height=context.working_height,
    )

    legacy_selected = set(neutral_order[:selected_count])
    temporal_bins = _split_temporal_bins(sorted(indices), selected_count)
    bin_by_frame: dict[int, int] = {}
    temporal_selected: list[int] = []
    for bin_index, frames_in_bin in enumerate(temporal_bins):
        for frame_index in frames_in_bin:
            bin_by_frame[frame_index] = bin_index
        shortlist = sorted(frames_in_bin, key=lambda frame: neutral_rank[frame])[
            :_TEMPORAL_STABILITY_SHORTLIST_SIZE
        ]
        temporal_selected.append(
            min(shortlist, key=lambda frame: (instability[frame], neutral_rank[frame]))
        )
    temporal_selected_set = set(temporal_selected)
    active_selected_set = temporal_selected_set if _SELECTION_MODE == "temporal_diverse" else legacy_selected

    active_rank: dict[int, int] = {}
    chosen_order = [frame for frame in neutral_order if frame in active_selected_set]
    active_rank.update({frame: rank for rank, frame in enumerate(chosen_order, start=1)})
    remaining_order = [frame for frame in neutral_order if frame not in active_selected_set]
    active_rank.update(
        {
            frame: rank
            for rank, frame in enumerate(remaining_order, start=len(chosen_order) + 1)
        }
    )

    candidates = [
        CandidateFrameV3(
            frame_index=frame_index,
            rank=active_rank[frame_index],
            source_gaze_xy=context.source_gaze_by_frame[frame_index],
            working_gaze_xy=context.working_gaze_by_frame[frame_index],
            selected=frame_index in active_selected_set,
            temporal_bin=bin_by_frame.get(frame_index, 0),
            gaze_instability=instability.get(frame_index, 0.0),
            legacy_rank=neutral_rank[frame_index],
            legacy_selected=frame_index in legacy_selected,
            temporal_diverse_selected=frame_index in temporal_selected_set,
        )
        for frame_index in indices
    ]
    candidates.sort(key=lambda candidate: (0 if candidate.selected else 1, candidate.rank))
    return candidates


def _centered_square_bbox(
    center_xy: tuple[float, float], side_px: int, frame_width: int, frame_height: int
) -> tuple[int, int, int, int]:
    center_x, center_y = center_xy
    side = int(round(side_px))
    half = side / 2.0
    x0, y0 = int(round(center_x - half)), int(round(center_y - half))
    x1, y1 = x0 + side, y0 + side
    if x0 < 0:
        x1 += -x0
        x0 = 0
    if x1 > frame_width:
        x0 -= x1 - frame_width
        x1 = frame_width
    x0, x1 = max(0, x0), min(frame_width, x1)
    if y0 < 0:
        y1 += -y0
        y0 = 0
    if y1 > frame_height:
        y0 -= y1 - frame_height
        y1 = frame_height
    y0, y1 = max(0, y0), min(frame_height, y1)
    return x0, y0, x1, y1


def build_phase2_rois_v3(
    context: WeightedMappingV3FixationContext,
    candidates: Sequence[CandidateFrameV3],
    config: WeightedMappingV3Config,
    *,
    progress_callback: Callable[[int, int, int], Any] | None = None,
) -> list[tuple[CandidateFrameV3, GazeContextROIMetaV3, np.ndarray]]:
    selected = [candidate for candidate in candidates if candidate.selected]
    rois: list[tuple[CandidateFrameV3, GazeContextROIMetaV3, np.ndarray]] = []
    for completed, candidate in enumerate(selected, start=1):
        frame = context.frames[candidate.frame_index]
        height, width = frame.shape[:2]
        gaze_x, gaze_y = context.working_gaze_by_frame[candidate.frame_index]
        side = int(round(config.gaze_context_roi_ratio * min(width, height)))
        ideal_x0 = int(round(gaze_x - side / 2.0))
        ideal_y0 = int(round(gaze_y - side / 2.0))
        x0, y0, x1, y1 = _centered_square_bbox((gaze_x, gaze_y), side, width, height)
        roi_image = frame[y0:y1, x0:x1].copy()
        meta = GazeContextROIMetaV3(
            frame_index=candidate.frame_index,
            gaze_x=gaze_x,
            gaze_y=gaze_y,
            bbox_x0=x0,
            bbox_y0=y0,
            bbox_x1=x1,
            bbox_y1=y1,
            requested_side_px=side,
            actual_width_px=x1 - x0,
            actual_height_px=y1 - y0,
            clipped_left=ideal_x0 < 0,
            clipped_right=ideal_x0 + side > width,
            clipped_top=ideal_y0 < 0,
            clipped_bottom=ideal_y0 + side > height,
            roi_ratio=config.gaze_context_roi_ratio,
        )
        rois.append((candidate, meta, roi_image))
        if progress_callback is not None:
            progress_callback(completed, len(selected), candidate.frame_index)
    return rois


def _is_automatic_source(row: Mapping[str, Any]) -> bool:
    """True for detector proposals; gaze prompts and saliency rings are built around the gaze."""
    source = str(row["proposal_source"])
    return "GAZE_CONDITIONED" not in source and source != "GAZE_SALIENCY"


def spatial_shortlist_v3(
    phase4_results: Sequence[dict[str, Any]],
    config: WeightedMappingV3Config,
    progress_callback: Callable[[int, int, int], Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Stable V3 P4S shortlist with its V3 settings passed explicitly.

    The math and stable radius are the same as the V2 spatial phase called by
    the Test_Mapping V3 script. Unlike the old helper, all exposed shortlist
    limits come from the immutable V3 run config.
    """
    shortlisted: list[dict[str, Any]] = []
    audit_rows: list[dict[str, Any]] = []
    for completed, item in enumerate(phase4_results, start=1):
        candidate = item["candidate"]
        roi_meta = item["roi_meta"]
        roi_height, roi_width = item["roi_image"].shape[:2]
        gaze_xy = (float(roi_meta.local_gaze_x), float(roi_meta.local_gaze_y))
        roi_diagonal = max(1.0, float(math.hypot(roi_width, roi_height)))
        core_radius_px = _P4S_GAZE_CORE_RADIUS_RATIO * roi_diagonal
        gaussian = compute_gaussian_gaze_probability_map(
            (roi_height, roi_width), gaze_xy, core_radius_px
        )
        core_mask = build_gaze_core_mask((roi_height, roi_width), gaze_xy, core_radius_px)
        ranked: list[dict[str, Any]] = []
        hypotheses_by_region: dict[str, dict[str, Any]] = {}
        for hypothesis in item.get("hypotheses", []):
            if hypothesis.get("structure_status", "PASS") != "PASS":
                continue
            region_id = str(hypothesis.get("region_id", ""))
            if not region_id:
                continue
            hypotheses_by_region[region_id] = hypothesis
            mask = np.asarray(hypothesis.get("mask"), dtype=bool)
            if mask.shape != (roi_height, roi_width):
                raise ValueError(
                    f"P4S mask shape {mask.shape} differs from ROI {(roi_height, roi_width)}"
                )
            bbox = tuple(int(value) for value in hypothesis.get("bbox", hypothesis.get("refined_bbox", (0, 0, 0, 0))))
            if len(bbox) != 4:
                raise ValueError(f"P4S region {region_id} has no XYWH bbox")
            signed_px, _, inside = compute_signed_mask_distance(gaze_xy, mask, bbox)
            signed_norm = float(signed_px / roi_diagonal)
            normalized_distance = max(0.0, signed_norm)
            gaze_mass = float(gaussian[mask].sum()) if mask.any() else 0.0
            core_coverage = float((mask & core_mask).sum() / max(1, int(core_mask.sum())))
            object_core = float((mask & core_mask).sum() / max(1, int(mask.sum())))
            core_iou = compute_mask_core_iou(mask, core_mask)
            if inside:
                relation = "DIRECT_GAZE_OVERLAP"
            elif core_coverage > 0.0 or object_core > 0.0:
                relation = "CORE_OVERLAP"
            elif normalized_distance <= 0.15:
                relation = "NEAR_GAZE"
            else:
                relation = "DISTANT"
            support = (
                0.45 * float(inside)
                + 0.25 * core_coverage
                + 0.20 * max(0.0, 1.0 - normalized_distance / 0.35)
                + 0.10 * gaze_mass
            )
            ranked.append(
                {
                    "region_id": region_id,
                    "proposal_source": str(hypothesis.get("proposal_source", "")),
                    "spatial_relation": relation,
                    "spatial_support_score": float(support),
                    "normalized_gaze_to_mask_distance": float(normalized_distance),
                    "normalized_region_support": float(support),
                    "gaze_mass": gaze_mass,
                    "core_coverage_ratio": core_coverage,
                    "object_core_ratio": object_core,
                    "core_iou": core_iou,
                    "_mask": mask,
                }
            )
        ranked.sort(key=lambda row: row["spatial_support_score"], reverse=True)
        selected_ids: set[str] = {
            str(row["region_id"])
            for row in ranked
            if row["spatial_relation"] in {"DIRECT_GAZE_OVERLAP", "CORE_OVERLAP"}
        }
        selected_ids.update(
            str(row["region_id"])
            for row in ranked[: config.spatial_shortlist_max_per_frame]
        )
        selected_ids.update(
            str(row["region_id"])
            for row in ranked
            if row["normalized_region_support"] >= config.spatial_shortlist_min_support
        )
        final_rows: list[dict[str, Any]] = []
        for row in ranked:
            if str(row["region_id"]) in selected_ids and len(final_rows) < config.spatial_shortlist_max_per_frame:
                final_rows.append(row)
        reasons = {str(row["region_id"]): "retained_base_spatial_policy" for row in final_rows}
        retained_ids = {str(row["region_id"]) for row in final_rows}
        automatic = [
            row
            for row in ranked
            if _is_automatic_source(row)
            and str(row["region_id"]) not in retained_ids
            and row["normalized_gaze_to_mask_distance"]
            <= config.automatic_source_max_normalized_distance
        ]
        for row in automatic[: max(0, config.automatic_source_diversity_max_per_frame)]:
            final_rows.append(row)
            reasons[str(row["region_id"])] = "retained_automatic_source_diversity"

        final_ids = {str(row["region_id"]) for row in final_rows}
        for row in ranked:
            region_id = str(row["region_id"])
            if region_id in final_ids:
                continue
            if (
                _is_automatic_source(row)
                and row["normalized_gaze_to_mask_distance"]
                > config.automatic_source_max_normalized_distance
            ):
                reasons[region_id] = "automatic_source_not_spatially_plausible"
            else:
                reasons[region_id] = "outside_diverse_spatial_shortlist"

        shortlisted.append(
            {
                **item,
                "p4s_ranked": ranked,
                "p4s_hypotheses": [
                    hypotheses_by_region[str(row["region_id"])] for row in final_rows
                ],
            }
        )
        for row in ranked:
            audit_rows.append(
                {
                    "frame_index": int(candidate.frame_index),
                    "region_id": row["region_id"],
                    "selected": row["region_id"] in final_ids,
                    "rejection_reason": reasons[row["region_id"]],
                    **{key: value for key, value in row.items() if key != "_mask"},
                }
            )
        if progress_callback is not None:
            progress_callback(completed, len(phase4_results), int(candidate.frame_index))
    return shortlisted, audit_rows


__all__ = [
    "CandidateFrameV3",
    "GazeContextROIMetaV3",
    "build_phase2_rois_v3",
    "coverage_ratio_v3",
    "select_candidate_frames_v3",
    "spatial_shortlist_v3",
]
