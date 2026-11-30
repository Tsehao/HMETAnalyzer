"""Bidirectional track merging, gap repair and visual-control selection."""

from __future__ import annotations

import math
from typing import (
    Any,
    Iterable,
    Optional,
)
import cv2
import numpy as np

from headgaze_v01.application.gaze_transfer._shared import safe_float
from headgaze_v01.application.gaze_transfer.frame_quality import rank_anchor_candidates
from headgaze_v01.application.gaze_transfer.geometry import (
    _fit_local_affine,
    _fit_local_homography,
    _non_degenerate_support,
    _transform_well_conditioned,
    apply_normalized_transform_to_samples,
)
from headgaze_v01.application.gaze_transfer.models import (
    AnchorCandidate,
    Config,
    CorrespondenceSet,
)


def merge_bidirectional_tracks(
    forward_xy: np.ndarray,
    forward_confidence: np.ndarray,
    backward_xy: np.ndarray,
    backward_confidence: np.ndarray,
    *,
    max_disagreement_px: float = 20.0,
    min_confidence: float = 0.5,
    frame_size: Optional[tuple[int, int]] = None,
) -> dict[str, Any]:
    """Merge independent direction passes while retaining their provenance."""
    forward_xy = np.asarray(forward_xy, dtype=np.float32)
    backward_xy = np.asarray(backward_xy, dtype=np.float32)
    forward_confidence = np.asarray(forward_confidence, dtype=np.float32).reshape(-1)
    backward_confidence = np.asarray(backward_confidence, dtype=np.float32).reshape(-1)
    if forward_xy.shape != backward_xy.shape or forward_xy.ndim != 2 or forward_xy.shape[1] != 2:
        raise ValueError("forward_xy and backward_xy must both have shape (n, 2)")
    if len(forward_xy) != len(forward_confidence) or len(backward_xy) != len(backward_confidence):
        raise ValueError("track coordinates and confidence lengths must match")
    forward_valid = np.isfinite(forward_xy).all(axis=1) & np.isfinite(forward_confidence) & (forward_confidence >= min_confidence)
    backward_valid = np.isfinite(backward_xy).all(axis=1) & np.isfinite(backward_confidence) & (backward_confidence >= min_confidence)
    if frame_size is not None:
        width, height = [float(value) for value in frame_size]
        forward_valid &= (forward_xy[:, 0] >= 0) & (forward_xy[:, 0] < width) & (forward_xy[:, 1] >= 0) & (forward_xy[:, 1] < height)
        backward_valid &= (backward_xy[:, 0] >= 0) & (backward_xy[:, 0] < width) & (backward_xy[:, 1] >= 0) & (backward_xy[:, 1] < height)
    both = forward_valid & backward_valid
    fb_error = np.full(len(forward_xy), np.nan, dtype=np.float32)
    fb_error[both] = np.linalg.norm(forward_xy[both] - backward_xy[both], axis=1)
    consistent = both & (fb_error <= float(max_disagreement_px))
    action_xy = np.full_like(forward_xy, np.nan, dtype=np.float32)
    confidence = np.full(len(forward_xy), np.nan, dtype=np.float32)
    valid = np.zeros(len(forward_xy), dtype=bool)
    source = np.full(len(forward_xy), "UNMAPPED", dtype=object)
    status = np.full(len(forward_xy), "UNMAPPED", dtype=object)
    only_forward = forward_valid & ~backward_valid
    only_backward = backward_valid & ~forward_valid
    action_xy[only_forward] = forward_xy[only_forward]
    confidence[only_forward] = forward_confidence[only_forward]
    source[only_forward] = "FIXATION_COTRACKER_FORWARD"
    status[only_forward] = "MAPPED"
    action_xy[only_backward] = backward_xy[only_backward]
    confidence[only_backward] = backward_confidence[only_backward]
    source[only_backward] = "FIXATION_COTRACKER_BACKWARD"
    status[only_backward] = "MAPPED"
    if consistent.any():
        fw = forward_confidence[consistent]
        bw = backward_confidence[consistent]
        denom = np.maximum(fw + bw, 1e-6)
        action_xy[consistent] = (forward_xy[consistent] * fw[:, None] + backward_xy[consistent] * bw[:, None]) / denom[:, None]
        confidence[consistent] = (fw + bw) / 2.0
        source[consistent] = "FIXATION_COTRACKER_MERGED"
        status[consistent] = "MAPPED"
        valid[consistent] = True
    valid[only_forward | only_backward] = True

    conflict = both & ~consistent
    if conflict.any():
        choose_forward = forward_confidence[conflict] >= backward_confidence[conflict]
        conflict_indices = np.flatnonzero(conflict)
        forward_indices = conflict_indices[choose_forward]
        backward_indices = conflict_indices[~choose_forward]
        action_xy[forward_indices] = forward_xy[forward_indices]
        confidence[forward_indices] = forward_confidence[forward_indices]
        source[forward_indices] = "FIXATION_COTRACKER_FORWARD"
        action_xy[backward_indices] = backward_xy[backward_indices]
        confidence[backward_indices] = backward_confidence[backward_indices]
        source[conflict_indices] = np.where(choose_forward, "FIXATION_COTRACKER_FORWARD", "FIXATION_COTRACKER_BACKWARD")
        status[conflict] = "TRACK_CONFLICT"
        valid[conflict] = True
    return {
        "action_xy": action_xy,
        "confidence": confidence,
        "valid": valid,
        "forward_valid": forward_valid,
        "backward_valid": backward_valid,
        "forward_backward_error_px": fb_error,
        "forward_backward_consistent": consistent,
        "track_conflict": conflict,
        "mapping_source": source,
        "mapping_status": status,
    }


def repair_short_internal_gaps(
    scene_gaze_xy: np.ndarray,
    timestamps: np.ndarray,
    action_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: Iterable[str],
    *,
    scene_size: tuple[int, int],
    action_size: tuple[int, int],
    max_gap_samples: int = 5,
    max_gap_ms: float = 150.0,
    max_scene_gaze_jump_norm: float = 0.15,
) -> dict[str, Any]:
    """Repair only bounded internal gaps using normalized scene-gaze offsets.

    Offset predictions use the scene/action dimensions and are therefore not
    a raw pixel-to-pixel addition.  If offset estimates are unavailable, the
    bounded interval falls back to action-space interpolation.  Edge gaps and
    long gaps remain ``UNMAPPED``.
    """
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    timestamps = np.asarray(timestamps, dtype=np.float64).reshape(-1)
    action_xy = np.asarray(action_xy, dtype=np.float32).copy()
    mapped_mask = np.asarray(mapped_mask, dtype=bool).copy()
    sources = list(mapping_source)
    n = len(action_xy)
    if scene_gaze_xy.shape != (n, 2) or len(mapped_mask) != n or len(sources) != n or len(timestamps) != n:
        raise ValueError("fixation arrays must have matching lengths and scene_gaze_xy shape (n, 2)")
    repaired_mask = np.zeros(n, dtype=bool)
    repair_method = np.full(n, "", dtype=object)
    gap_type = np.full(n, "", dtype=object)
    gap_length = np.zeros(n, dtype=np.int64)
    scene_width, scene_height = [float(value) for value in scene_size]
    action_width, action_height = [float(value) for value in action_size]
    if scene_width <= 0 or scene_height <= 0 or action_width <= 0 or action_height <= 0:
        return {
            "action_xy": action_xy,
            "mapped_mask": mapped_mask,
            "repaired_mask": repaired_mask,
            "mapping_source": sources,
            "repair_method": repair_method,
            "gap_type": gap_type,
            "gap_length": gap_length,
        }

    eligible = np.isfinite(scene_gaze_xy).all(axis=1)
    invalid = (~mapped_mask) & eligible
    position = 0
    scene_size_array = np.array([scene_width, scene_height], dtype=np.float64)
    action_size_array = np.array([action_width, action_height], dtype=np.float64)
    while position < n:
        if not invalid[position]:
            position += 1
            continue
        start = position
        while position < n and invalid[position]:
            position += 1
        end = position
        left = start - 1
        right = end
        if left < 0 or right >= n or not mapped_mask[left] or not mapped_mask[right]:
            continue  # edge gap: deliberately fail closed in P0
        gap_count = end - start
        duration_ms = float(max(0.0, timestamps[end] - timestamps[start]))
        is_short = gap_count <= max(int(max_gap_samples), 0) or duration_ms <= max(float(max_gap_ms), 0.0)
        gap_type[start:end] = "INTERNAL_SHORT_GAP" if is_short else "INTERNAL_LONG_GAP"
        gap_length[start:end] = gap_count
        if not is_short:
            continue
        # Do not interpolate across a real, large gaze jump labelled as a
        # fixation.  Compare every missing sample to both reliable endpoints.
        left_delta = np.linalg.norm((scene_gaze_xy[start:end] - scene_gaze_xy[left]) / scene_size_array, axis=1)
        right_delta = np.linalg.norm((scene_gaze_xy[start:end] - scene_gaze_xy[right]) / scene_size_array, axis=1)
        if np.nanmax(np.concatenate([left_delta, right_delta])) > max(float(max_scene_gaze_jump_norm), 0.0):
            gap_type[start:end] = "INTERNAL_GAZE_JUMP"
            continue
        for index in range(start, end):
            alpha = float((timestamps[index] - timestamps[left]) / (timestamps[right] - timestamps[left])) if timestamps[right] != timestamps[left] else float((index - left) / max(right - left, 1))
            alpha = float(np.clip(alpha, 0.0, 1.0))
            predictions: list[np.ndarray] = []
            previous_prediction = action_xy[left] + ((scene_gaze_xy[index] - scene_gaze_xy[left]) / scene_size_array) * action_size_array
            next_prediction = action_xy[right] + ((scene_gaze_xy[index] - scene_gaze_xy[right]) / scene_size_array) * action_size_array
            if np.isfinite(previous_prediction).all():
                predictions.append(previous_prediction)
            if np.isfinite(next_prediction).all():
                predictions.append(next_prediction)
            method = "FIXATION_OFFSET_REPAIR"
            if predictions:
                predicted = np.mean(np.stack(predictions), axis=0)
            else:
                predicted = (1.0 - alpha) * action_xy[left] + alpha * action_xy[right]
                method = "FIXATION_INTERPOLATED"
            inside = bool(np.isfinite(predicted).all() and 0 <= predicted[0] < action_width and 0 <= predicted[1] < action_height)
            if not inside:
                # A repair producing an out-of-view point is not a repair.
                continue
            action_xy[index] = predicted.astype(np.float32)
            mapped_mask[index] = True
            repaired_mask[index] = True
            sources[index] = method
            repair_method[index] = method
    return {
        "action_xy": action_xy,
        "mapped_mask": mapped_mask,
        "repaired_mask": repaired_mask,
        "mapping_source": sources,
        "repair_method": repair_method,
        "gap_type": gap_type,
        "gap_length": gap_length,
    }


def force_complete_fixation_candidates(
    scene_gaze_xy: np.ndarray,
    action_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: np.ndarray,
    mapping_status: np.ndarray,
    mapping_reason: np.ndarray,
    *,
    scene_size: tuple[int, int],
    action_size: tuple[int, int],
    fallback_mapping_confidence: float = 0.05,
) -> dict[str, Any]:
    """Supply a low-confidence coordinate for every unresolved fixation sample.

    This is deliberately the final stage, after every evidence-backed mapping
    and bounded repair has run.  It does not upgrade a candidate to a trusted
    result: every coordinate made here is explicitly marked for manual review
    and receives a very-low numeric confidence.  ``MAPPED`` means that a
    coordinate is available for the synchronized video; ``evidence_backed``
    remains false for these candidates and lets the user decide whether to
    retain them.
    A nearby valid action candidate uses a normalized scene-gaze delta; with
    no usable candidate, the scene-normalized coordinate is projected into the
    action frame.  If the source gaze itself is absent, the only honest
    display candidate is the action-frame centre, again visibly review-only.
    """
    scene = np.asarray(scene_gaze_xy, dtype=np.float64)
    action = np.asarray(action_xy, dtype=np.float32).copy()
    mapped = np.asarray(mapped_mask, dtype=bool).copy()
    sources = np.asarray(mapping_source, dtype=object).copy()
    statuses = np.asarray(mapping_status, dtype=object).copy()
    reasons = np.asarray(mapping_reason, dtype=object).copy()
    if scene.shape != action.shape or scene.ndim != 2 or scene.shape[1] != 2:
        raise ValueError("scene_gaze_xy and action_xy must both have shape (n, 2)")
    if len(mapped) != len(scene):
        raise ValueError("mapped_mask length must match fixation samples")
    forced = np.zeros(len(scene), dtype=bool)
    confidence = np.full(len(scene), np.nan, dtype=np.float32)
    scene_extent = np.maximum(np.asarray(scene_size, dtype=np.float64) - 1.0, 1.0)
    action_extent = np.maximum(np.asarray(action_size, dtype=np.float64) - 1.0, 1.0)
    usable = mapped & np.isfinite(action).all(axis=1)
    for index in np.flatnonzero(~usable):
        if usable.any() and np.isfinite(scene[index]).all():
            candidates = np.flatnonzero(usable & np.isfinite(scene).all(axis=1))
            if len(candidates):
                reference = int(candidates[np.argmin(np.abs(candidates - index))])
                normalized_delta = (scene[index] - scene[reference]) / scene_extent
                candidate_xy = action[reference].astype(np.float64) + normalized_delta * action_extent
                source = "FIXATION_FORCED_NEAREST_OFFSET"
                reason = "fallback_nearest_offset"
            else:
                candidate_xy = (scene[index] / scene_extent) * action_extent
                source = "FIXATION_FORCED_NORMALIZED_FALLBACK"
                reason = "fallback_normalized_projection"
        elif np.isfinite(scene[index]).all():
            candidate_xy = (scene[index] / scene_extent) * action_extent
            source = "FIXATION_FORCED_NORMALIZED_FALLBACK"
            reason = "fallback_normalized_projection"
        else:
            candidate_xy = action_extent / 2.0
            source = "FIXATION_FORCED_FRAME_CENTER_NO_GAZE"
            reason = "fallback_frame_center_no_gaze"
        previous_reason = str(reasons[index] or "").strip()
        if previous_reason and previous_reason != "UNMAPPED":
            reason = f"{previous_reason};{reason}"
        action[index] = np.clip(candidate_xy, [0.0, 0.0], action_extent).astype(np.float32)
        mapped[index] = True
        usable[index] = True
        forced[index] = True
        confidence[index] = float(np.clip(fallback_mapping_confidence, 0.0, 1.0))
        sources[index] = source
        statuses[index] = "MAPPED"
        reasons[index] = reason
    return {
        "action_xy": action,
        "mapped_mask": mapped,
        "mapping_source": sources,
        "mapping_status": statuses,
        "mapping_reason": reasons,
        "mapping_confidence": confidence,
        "forced_mask": forced,
    }


def _scene_gaze_guard(
    scene_gaze_xy: np.ndarray,
    target_indices: Iterable[int],
    reference_indices: Iterable[int],
    scene_size: tuple[int, int],
    max_jump_norm: float,
) -> bool:
    """Guard a local repair against a large normalized scene-gaze jump.

    The closest temporal reference is used for edge repairs; internal repairs
    are normally passed both endpoints.  This is deliberately conservative:
    no finite scene-gaze reference means no repair.
    """
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    targets = [int(value) for value in target_indices]
    references = [int(value) for value in reference_indices]
    if not targets or not references or scene_gaze_xy.ndim != 2 or scene_gaze_xy.shape[1] != 2:
        return False
    scene_size_array = np.asarray(scene_size, dtype=np.float64)
    if scene_size_array.shape != (2,) or not np.isfinite(scene_size_array).all() or (scene_size_array <= 0).any():
        return False
    finite_references = [index for index in references if 0 <= index < len(scene_gaze_xy) and np.isfinite(scene_gaze_xy[index]).all()]
    if not finite_references:
        return False
    threshold = max(float(max_jump_norm), 0.0)
    for index in targets:
        if index < 0 or index >= len(scene_gaze_xy) or not np.isfinite(scene_gaze_xy[index]).all():
            return False
        distances = [
            float(np.linalg.norm((scene_gaze_xy[index] - scene_gaze_xy[ref]) / scene_size_array))
            for ref in finite_references
        ]
        if not distances or min(distances) > threshold:
            return False
    return True


def _contiguous_false_runs(mapped_mask: np.ndarray) -> list[tuple[int, int]]:
    """Return half-open runs of false values in a boolean mapping mask."""
    values = np.asarray(mapped_mask, dtype=bool)
    runs: list[tuple[int, int]] = []
    index = 0
    while index < len(values):
        if values[index]:
            index += 1
            continue
        start = index
        while index < len(values) and not values[index]:
            index += 1
        runs.append((start, index))
    return runs


def select_secondary_anchor_candidates(
    candidates: Iterable[AnchorCandidate],
    mapped_mask: np.ndarray,
    primary_position: int,
    config: Config,
) -> list[AnchorCandidate]:
    """Select at most one bounded secondary-anchor region when it is needed.

    A second anchor is not added merely because a fixation is long.  It is
    requested only for the largest unresolved run that is longer than the
    configured edge-repair budget.  The selected candidate must be a
    two-view-quality-approved pair and sufficiently separated from the first
    anchor.  This makes the decision deterministic and testable without model
    execution.
    """
    if int(config.max_fixation_anchor_count) < 2:
        return []
    runs = _contiguous_false_runs(np.asarray(mapped_mask, dtype=bool))
    if not runs:
        return []
    # A short edge gap is handled by the bounded edge repair path; a longer
    # run is an actual visual/motion need for an additional validated anchor.
    need = [run for run in runs if (run[1] - run[0]) > max(int(config.max_edge_repair_samples), 0)]
    if not need:
        return []
    target_start, target_end = max(need, key=lambda run: (run[1] - run[0], -run[0]))
    ranked: list[tuple[tuple[float, ...], AnchorCandidate]] = []
    for candidate in candidates:
        if not candidate.pair_quality_ok:
            continue
        position = int(candidate.sample_position)
        if position == int(primary_position):
            continue
        if abs(position - int(primary_position)) < max(int(config.min_anchor_separation_samples), 1):
            continue
        # A candidate inside the unresolved run is ideal.  For a start/end
        # edge, the closest valid pair immediately outside the run is the
        # re-anchor boundary and is also acceptable.
        if target_start <= position < target_end:
            distance_to_run = 0.0
        else:
            distance_to_run = float(min(abs(position - target_start), abs(position - target_end)))
        if distance_to_run > 2.0:
            continue
        ranked.append(
            (
                (
                    -distance_to_run,
                    safe_float(candidate.anchor_score) if math.isfinite(safe_float(candidate.anchor_score)) else -float("inf"),
                    safe_float(candidate.pair_quality_score) if math.isfinite(safe_float(candidate.pair_quality_score)) else -float("inf"),
                    -abs(position - int(primary_position)),
                ),
                candidate,
            )
        )
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in ranked[:1]]


def select_visual_control_pairs(
    correspondences: CorrespondenceSet,
    config: Config,
    gaze_xy: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Select spatially distributed MASt3R pairs local to this gaze sample."""
    scene_points = np.asarray(correspondences.scene_xy, dtype=np.float32).reshape(-1, 2)
    action_points = np.asarray(correspondences.action_xy, dtype=np.float32).reshape(-1, 2)
    confidence = np.asarray(correspondences.confidence_norm, dtype=np.float32).reshape(-1)
    count = min(len(scene_points), len(action_points), len(confidence))
    if count < 4:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32), np.empty((0,), np.float32)
    scene_points = scene_points[:count]
    action_points = action_points[:count]
    confidence = confidence[:count]
    scene_size = np.asarray(
        [correspondences.scene_transform.original_width, correspondences.scene_transform.original_height],
        dtype=np.float32,
    )
    action_size = np.asarray(
        [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
        dtype=np.float32,
    )
    eligible = (
        np.isfinite(scene_points).all(axis=1)
        & np.isfinite(action_points).all(axis=1)
        & np.isfinite(confidence)
        & (confidence >= float(config.visual_control_min_confidence))
        & (scene_points[:, 0] >= 0)
        & (scene_points[:, 0] < scene_size[0])
        & (scene_points[:, 1] >= 0)
        & (scene_points[:, 1] < scene_size[1])
        & (action_points[:, 0] >= 0)
        & (action_points[:, 0] < action_size[0])
        & (action_points[:, 1] >= 0)
        & (action_points[:, 1] < action_size[1])
    )
    ranked = np.flatnonzero(eligible)
    ranked = ranked[np.argsort(confidence[ranked])[::-1]]
    selected: list[int] = []
    min_separation = max(float(config.visual_control_min_separation_norm), 0.0)
    scene_uv = scene_points / scene_size
    action_uv = action_points / action_size
    gaze_uv = np.asarray(gaze_xy, dtype=np.float32).reshape(2) / scene_size
    local_radius = max(float(config.local_match_radius), *[float(value) for value in config.local_match_radii])
    ranked = ranked[np.linalg.norm(scene_uv[ranked] - gaze_uv[None, :], axis=1) <= local_radius]
    for candidate in ranked:
        if all(
            np.linalg.norm(scene_uv[candidate] - scene_uv[previous]) >= min_separation
            and np.linalg.norm(action_uv[candidate] - action_uv[previous]) >= min_separation
            for previous in selected
        ):
            selected.append(int(candidate))
        if len(selected) >= max(4, int(config.visual_control_max_points)):
            break
    if len(selected) < 4:
        return np.empty((0, 2), np.float32), np.empty((0, 2), np.float32), np.empty((0,), np.float32)
    idx = np.asarray(selected, dtype=np.int64)
    return scene_points[idx], action_points[idx], confidence[idx]


def rank_visual_control_seed_candidates(
    candidates: Iterable[AnchorCandidate],
    max_candidates: int,
) -> list[AnchorCandidate]:
    """Bound retries, prioritizing paired-view stability over fixation position.

    ``rank_anchor_candidates`` remains the deterministic ranking source and
    supplies the anchor-score tie-break. The visual-control seed should be the
    most stable scene/action pair, though, so pair quality takes precedence
    over the fixation-centre preference used by the legacy anchor path.
    """
    stable = [candidate for candidate in candidates if candidate.pair_quality_ok]
    ranked = rank_anchor_candidates(stable)
    ranked.sort(
        key=lambda item: (
            safe_float(item.pair_quality_score)
            if math.isfinite(safe_float(item.pair_quality_score))
            else -float("inf"),
            safe_float(item.anchor_score)
            if math.isfinite(safe_float(item.anchor_score))
            else -float("inf"),
            -int(item.sample_position),
        ),
        reverse=True,
    )
    return ranked[: max(1, int(max_candidates))]


def fit_visual_control_transform(
    scene_points_xy: np.ndarray,
    action_points_xy: np.ndarray,
    control_confidence: np.ndarray,
    scene_size: tuple[int, int],
    action_size: tuple[int, int],
    config: Config,
) -> dict[str, Any]:
    """Fit a guarded frame-local transform from tracked visual control pairs."""
    scene = np.asarray(scene_points_xy, dtype=np.float32).reshape(-1, 2)
    action = np.asarray(action_points_xy, dtype=np.float32).reshape(-1, 2)
    confidence = np.asarray(control_confidence, dtype=np.float32).reshape(-1)
    count = min(len(scene), len(action), len(confidence))
    scene, action, confidence = scene[:count], action[:count], confidence[:count]
    scene_wh = np.asarray(scene_size, dtype=np.float32).reshape(2)
    action_wh = np.asarray(action_size, dtype=np.float32).reshape(2)
    eligible = (
        np.isfinite(scene).all(axis=1)
        & np.isfinite(action).all(axis=1)
        & np.isfinite(confidence)
        & (confidence >= float(config.visual_control_min_track_confidence))
        & (scene[:, 0] >= 0)
        & (scene[:, 0] < scene_wh[0])
        & (scene[:, 1] >= 0)
        & (scene[:, 1] < scene_wh[1])
        & (action[:, 0] >= 0)
        & (action[:, 0] < action_wh[0])
        & (action[:, 1] >= 0)
        & (action[:, 1] < action_wh[1])
    )
    scene = scene[eligible] / scene_wh
    action = action[eligible] / action_wh
    confidence = confidence[eligible]
    failure = {
        "model": "",
        "matrix": None,
        "support_count": int(len(scene)),
        "inlier_count": 0,
        "inlier_ratio": 0.0,
        "residual_norm": float("nan"),
        "held_out_count": 0,
        "held_out_residual_norm": float("nan"),
        "confidence": 0.0,
        "geometry_ok": False,
    }
    if (
        len(scene) < 4
        or not _non_degenerate_support(scene)
        or not _non_degenerate_support(action)
        or float(cv2.contourArea(cv2.convexHull(scene.astype(np.float32))))
        < float(config.visual_control_min_hull_area_norm)
        or float(cv2.contourArea(cv2.convexHull(action.astype(np.float32))))
        < float(config.visual_control_min_hull_area_norm)
    ):
        return failure
    hull = cv2.convexHull(scene.astype(np.float32))
    if len(hull) < 3 or float(cv2.contourArea(hull)) < float(config.visual_control_min_hull_area_norm):
        return failure
    held_out_mask = np.zeros(len(scene), dtype=bool)
    fit_mask = np.ones(len(scene), dtype=bool)
    if len(scene) >= 10:
        held_out_mask = np.arange(len(scene)) % 5 == 0
        if int((~held_out_mask).sum()) >= max(4, int(config.local_homography_min_controls)) and int(held_out_mask.sum()) >= 2:
            fit_mask = ~held_out_mask
        else:
            held_out_mask[:] = False
    fit_scene = scene[fit_mask]
    fit_action = action[fit_mask]
    matrix: Optional[np.ndarray] = None
    inliers = 0
    residual = float("nan")
    model = ""
    homography = False
    if len(fit_scene) >= max(int(config.local_affine_min_controls), 3):
        matrix, inliers, residual = _fit_local_affine(fit_scene, fit_action, config)
        if matrix is not None:
            model = "affine"
    if matrix is None and len(fit_scene) >= max(int(config.local_homography_min_controls), 4):
        matrix, inliers, residual = _fit_local_homography(fit_scene, fit_action, config)
        if matrix is not None:
            model = "homography"
            homography = True
    if matrix is None:
        failure.update(inlier_count=int(inliers), residual_norm=float(residual))
        return failure
    if not _transform_well_conditioned(matrix, scene, homography=homography):
        failure.update(inlier_count=int(inliers), residual_norm=float(residual))
        return failure
    mapped_controls = apply_normalized_transform_to_samples(
        fit_scene, matrix, tuple(int(value) for value in action_wh), homography=homography
    )
    held_out_residual = float("nan")
    held_out_count = int(held_out_mask.sum())
    if held_out_count:
        held_out_pixels = apply_normalized_transform_to_samples(
            scene[held_out_mask], matrix, tuple(int(value) for value in action_wh), homography=homography
        )
        held_out_uv = held_out_pixels / action_wh
        held_out_distances = np.linalg.norm(held_out_uv - action[held_out_mask], axis=1)
        held_out_residual = float(np.median(held_out_distances)) if np.isfinite(held_out_distances).all() else float("inf")
    geometry_ok = bool(
        np.isfinite(mapped_controls).all()
        and np.isfinite(residual)
        and (inliers / max(len(fit_scene), 1)) >= float(config.visual_control_min_inlier_ratio)
        and residual <= (
            float(config.local_homography_max_residual_norm)
            if homography
            else float(config.local_affine_max_residual_norm)
        )
    )
    if held_out_count:
        held_out_limit = (
            float(config.local_homography_max_residual_norm)
            if homography
            else float(config.local_affine_max_residual_norm)
        )
        geometry_ok = geometry_ok and math.isfinite(held_out_residual) and held_out_residual <= held_out_limit * 1.5
    confidence_score = float(
        np.clip(np.mean(confidence) * (inliers / max(len(confidence), 1)) * math.exp(-max(residual, 0.0) / 0.05), 0.0, 1.0)
    ) if math.isfinite(residual) else 0.0
    return {
        "model": model,
        "matrix": matrix,
        "support_count": int(len(scene)),
        "inlier_count": int(inliers),
        "inlier_ratio": float(inliers / max(len(fit_scene), 1)),
        "residual_norm": float(residual),
        "held_out_count": held_out_count,
        "held_out_residual_norm": float(held_out_residual),
        "confidence": confidence_score,
        "geometry_ok": geometry_ok,
    }


def merge_visual_control_track_frame(
    tracks: Mapping[str, np.ndarray],
    frame_index: int,
    frame_size: tuple[int, int],
    *,
    max_fb_error_px: float,
    minimum_confidence: float,
    anchor_index: Optional[int] = None,
    max_track_step_px: float = float("inf"),
) -> dict[str, Any]:
    """Read one directional control track frame with visibility and step gates.

    CoTracker starts each direction at the validated keyframe. Away from that
    keyframe only one direction is available, so this function does not claim
    forward/backward agreement there. Agreement is checked only if both
    predictions actually exist at the requested frame.
    """
    shape = np.asarray(tracks.get("forward_xy", np.empty((0, 0, 2)))).shape
    point_count = shape[1] if len(shape) == 3 else 0
    empty = np.full((point_count, 2), np.nan, dtype=np.float32)
    empty_conf = np.zeros(point_count, dtype=np.float32)
    empty_valid = np.zeros(point_count, dtype=bool)
    if len(shape) != 3 or frame_index < 0 or frame_index >= shape[0]:
        return {"points": empty, "confidence": empty_conf, "valid": empty_valid, "fb_error_px": empty_conf.copy()}
    forward_all = np.asarray(tracks["forward_xy"], dtype=np.float32)
    backward_all = np.asarray(tracks["backward_xy"], dtype=np.float32)
    forward_conf_all = np.asarray(tracks["forward_confidence"], dtype=np.float32)
    backward_conf_all = np.asarray(tracks["backward_confidence"], dtype=np.float32)
    forward_vis_all = np.asarray(tracks["forward_visibility"], dtype=np.float32)
    backward_vis_all = np.asarray(tracks["backward_visibility"], dtype=np.float32)
    center = int(anchor_index) if anchor_index is not None else -1
    if frame_index == center:
        forward = forward_all[frame_index]
        backward = backward_all[frame_index]
        forward_conf = forward_conf_all[frame_index]
        backward_conf = backward_conf_all[frame_index]
        forward_vis = forward_vis_all[frame_index]
        backward_vis = backward_vis_all[frame_index]
        both_directions = np.isfinite(forward).all(axis=1) & np.isfinite(backward).all(axis=1)
        points = empty.copy()
        points[both_directions] = (forward[both_directions] + backward[both_directions]) * 0.5
        points[~both_directions] = np.where(
            np.isfinite(forward[~both_directions]).all(axis=1)[:, None],
            forward[~both_directions],
            backward[~both_directions],
        )
        confidence_each = np.where(
            both_directions,
            np.minimum(forward_conf, backward_conf),
            np.where(np.isfinite(forward).all(axis=1), forward_conf, backward_conf),
        )
        visibility_each = np.where(
            both_directions,
            np.minimum(forward_vis, backward_vis),
            np.where(np.isfinite(forward).all(axis=1), forward_vis, backward_vis),
        )
        errors = np.where(both_directions, np.linalg.norm(forward - backward, axis=1), 0.0)
        direction = "anchor"
    elif center < 0 or frame_index > center:
        points = forward_all[frame_index].copy()
        confidence_each = forward_conf_all[frame_index].copy()
        visibility_each = forward_vis_all[frame_index].copy()
        errors = np.full(point_count, np.nan, dtype=np.float32)
        direction = "forward"
    else:
        points = backward_all[frame_index].copy()
        confidence_each = backward_conf_all[frame_index].copy()
        visibility_each = backward_vis_all[frame_index].copy()
        errors = np.full(point_count, np.nan, dtype=np.float32)
        direction = "backward"
    size = np.asarray(frame_size, dtype=np.float32).reshape(2)
    valid = (
        np.isfinite(points).all(axis=1)
        & np.isfinite(confidence_each)
        & np.isfinite(visibility_each)
        & (confidence_each >= minimum_confidence)
        & (visibility_each >= 0.5)
        & ((~np.isfinite(errors)) | (errors <= max_fb_error_px))
    )
    valid &= (
        (points[:, 0] >= 0)
        & (points[:, 0] < size[0])
        & (points[:, 1] >= 0)
        & (points[:, 1] < size[1])
    )
    if center >= 0 and frame_index != center:
        step_index = frame_index - 1 if frame_index > center else frame_index + 1
        if 0 <= step_index < len(forward_all):
            previous = forward_all[step_index] if direction == "forward" else backward_all[step_index]
            step = np.linalg.norm(points - previous, axis=1)
            valid &= np.isfinite(step) & (step <= max(float(max_track_step_px), 0.0))
        else:
            step = np.full(point_count, np.nan, dtype=np.float32)
    else:
        step = np.zeros(point_count, dtype=np.float32)
    confidence = np.zeros(point_count, dtype=np.float32)
    confidence[valid] = np.clip(confidence_each[valid] * visibility_each[valid], 0.0, 1.0)
    points[~valid] = np.nan
    return {
        "points": points,
        "confidence": confidence,
        "valid": valid,
        "fb_error_px": errors.astype(np.float32),
        "track_step_px": step.astype(np.float32),
        "direction": direction,
    }
