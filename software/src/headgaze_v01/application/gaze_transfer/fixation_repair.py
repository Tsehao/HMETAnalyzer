"""Phase-2 fixation repair and secondary-anchor tracking."""

from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Any,
    Iterable,
    Optional,
)
import numpy as np
import pandas as pd

if TYPE_CHECKING:  # annotations only; keeps sync_interfaces out of the runtime import graph
    from headgaze_v01.application.sync_interfaces import (
        CorrespondenceMatcher,
        MatcherFactory,
        PointTracker,
        TrackerFactory,
    )

from headgaze_v01.application.gaze_transfer._shared import (
    _inside_frame_xy,
    _record_execution_duration,
    _timed_call,
    raise_if_cancelled,
)
from headgaze_v01.application.gaze_transfer.frame_reader import read_frame_range
from headgaze_v01.application.gaze_transfer.geometry import (
    _fit_local_affine,
    _fit_local_homography,
    _local_control_indices,
    _predict_local_transform,
)
from headgaze_v01.application.gaze_transfer.logging_io import CsvLogger
from headgaze_v01.application.gaze_transfer.models import (
    Anchor,
    AnchorCandidate,
    Config,
    FixationSegment,
    PipelineCancelled,
    PreparedCoTrackerCPUClip,
    VideoMeta,
)
from headgaze_v01.application.gaze_transfer.track_merge import (
    _contiguous_false_runs,
    _scene_gaze_guard,
    merge_bidirectional_tracks,
    repair_short_internal_gaps,
)


def _repair_edge_gaps_phase2(
    scene_gaze_xy: np.ndarray,
    action_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: Iterable[str],
    *,
    scene_size: tuple[int, int],
    action_size: tuple[int, int],
    max_edge_samples: int,
    max_scene_gaze_jump_norm: float,
) -> dict[str, Any]:
    """Repair only short fixation-edge gaps using a nearest local offset."""
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    action_xy = np.asarray(action_xy, dtype=np.float32).copy()
    mapped_mask = np.asarray(mapped_mask, dtype=bool).copy()
    sources = list(mapping_source)
    n = len(action_xy)
    repaired = np.zeros(n, dtype=bool)
    methods = np.full(n, "", dtype=object)
    gaps = np.full(n, "", dtype=object)
    lengths = np.zeros(n, dtype=np.int64)
    reasons = np.full(n, "", dtype=object)
    runs = _contiguous_false_runs(mapped_mask)
    scene_size_array = np.asarray(scene_size, dtype=np.float64)
    action_size_array = np.asarray(action_size, dtype=np.float64)
    if scene_size_array.shape != (2,) or action_size_array.shape != (2,) or (scene_size_array <= 0).any() or (action_size_array <= 0).any():
        return {"action_xy": action_xy, "mapped_mask": mapped_mask, "repaired_mask": repaired, "mapping_source": sources, "repair_method": methods, "gap_type": gaps, "gap_length": lengths, "repair_reason": reasons}
    for start, end in runs:
        count = end - start
        if count > max(int(max_edge_samples), 0):
            continue
        is_start = start == 0 and end < n and mapped_mask[end]
        is_end = end == n and start > 0 and mapped_mask[start - 1]
        if not (is_start or is_end):
            continue
        reference = end if is_start else start - 1
        target_indices = list(range(start, end))
        if not _scene_gaze_guard(scene_gaze_xy, target_indices, [reference], tuple(scene_size_array.astype(int)), max_scene_gaze_jump_norm):
            gaps[start:end] = "START_EDGE_GAP" if is_start else "END_EDGE_GAP"
            lengths[start:end] = count
            reasons[start:end] = "scene_gaze_jump_guard"
            continue
        for index in target_indices:
            predicted = action_xy[reference] + ((scene_gaze_xy[index] - scene_gaze_xy[reference]) / scene_size_array) * action_size_array
            if not _inside_frame_xy(predicted, (int(action_size_array[0]), int(action_size_array[1]))):
                gaps[index] = "START_EDGE_GAP" if is_start else "END_EDGE_GAP"
                lengths[index] = count
                reasons[index] = "action_bounds_guard"
                continue
            action_xy[index] = predicted.astype(np.float32)
            mapped_mask[index] = True
            repaired[index] = True
            methods[index] = "FIXATION_EDGE_OFFSET_REPAIR"
            sources[index] = "FIXATION_EDGE_OFFSET_REPAIR"
            gaps[index] = "START_EDGE_GAP" if is_start else "END_EDGE_GAP"
            lengths[index] = count
            reasons[index] = "bounded_nearest_mapped_offset"
    return {"action_xy": action_xy, "mapped_mask": mapped_mask, "repaired_mask": repaired, "mapping_source": sources, "repair_method": methods, "gap_type": gaps, "gap_length": lengths, "repair_reason": reasons}


def repair_fixation_phase2(
    scene_gaze_xy: np.ndarray,
    timestamps: np.ndarray,
    action_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: Iterable[str],
    *,
    scene_size: tuple[int, int],
    action_size: tuple[int, int],
    config: Config,
) -> dict[str, Any]:
    """Apply guarded local affine/homography, P0, edge, and outlier repairs.

    The transform fits are local to one fixation and one short gap.  They use
    only already mapped, non-repair samples as controls.  When support or
    geometry is insufficient, the P0 bounded repair helper remains the
    fallback; no global transform or unlimited interpolation is attempted.
    """
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    timestamps = np.asarray(timestamps, dtype=np.float64).reshape(-1)
    action_xy = np.asarray(action_xy, dtype=np.float32).copy()
    mapped_mask = np.asarray(mapped_mask, dtype=bool).copy()
    sources = list(mapping_source)
    n = len(action_xy)
    repaired_mask = np.zeros(n, dtype=bool)
    repair_method = np.full(n, "", dtype=object)
    gap_type = np.full(n, "", dtype=object)
    gap_length = np.zeros(n, dtype=np.int64)
    repair_reason = np.full(n, "", dtype=object)
    outlier_mask = np.zeros(n, dtype=bool)
    affine_count = 0
    homography_count = 0

    scene_size_array = np.asarray(scene_size, dtype=np.float64)
    action_size_array = np.asarray(action_size, dtype=np.float64)
    if scene_size_array.shape != (2,) or action_size_array.shape != (2,) or (scene_size_array <= 0).any() or (action_size_array <= 0).any():
        return {"action_xy": action_xy, "mapped_mask": mapped_mask, "repaired_mask": repaired_mask, "mapping_source": sources, "repair_method": repair_method, "gap_type": gap_type, "gap_length": gap_length, "repair_reason": repair_reason, "outlier_mask": outlier_mask, "affine_repair_count": affine_count, "homography_repair_count": homography_count, "outlier_repair_count": 0}

    # Fit local transforms before the P0 offset/interpolation fallback.  A
    # target is accepted only when all controls and the predicted point pass
    # local support, residual, scene-jump, and action-bound checks.
    for start, end in _contiguous_false_runs(mapped_mask):
        if start == 0 or end == n:
            continue
        count = end - start
        left, right = start - 1, end
        duration_ms = float(max(0.0, timestamps[end] - timestamps[start])) if end < len(timestamps) else float("inf")
        is_short = count <= max(int(config.max_internal_repair_gap_samples), 0) or duration_ms <= max(float(config.max_internal_repair_gap_ms), 0.0)
        gap_type[start:end] = "INTERNAL_SHORT_GAP" if is_short else "INTERNAL_LONG_GAP"
        gap_length[start:end] = count
        if not is_short or not _scene_gaze_guard(scene_gaze_xy, range(start, end), [left, right], tuple(scene_size_array.astype(int)), config.max_fixation_scene_gaze_jump_norm):
            repair_reason[start:end] = "long_gap_or_scene_gaze_jump_guard"
            continue
        # Controls are collected around the gap as a whole and must be local
        # to the scene-gaze neighbourhood of each target.  The intersection
        # keeps one fit from spanning an unrelated part of a fixation.
        control_indices = set(_local_control_indices(scene_gaze_xy, mapped_mask, sources, left, tuple(scene_size_array.astype(int)), config.local_repair_radius_norm).tolist())
        control_indices.update(_local_control_indices(scene_gaze_xy, mapped_mask, sources, right, tuple(scene_size_array.astype(int)), config.local_repair_radius_norm).tolist())
        controls = np.asarray(sorted(control_indices), dtype=np.int64)
        scene_norm = scene_gaze_xy[controls] / scene_size_array if len(controls) else np.empty((0, 2), dtype=np.float64)
        action_norm = action_xy[controls] / action_size_array if len(controls) else np.empty((0, 2), dtype=np.float64)
        transform, inliers, residual = _fit_local_affine(scene_norm, action_norm, config)
        method = "FIXATION_LOCAL_AFFINE_REPAIR"
        if transform is None:
            transform, inliers, residual = _fit_local_homography(scene_norm, action_norm, config)
            method = "FIXATION_LOCAL_HOMOGRAPHY_REPAIR"
        if transform is not None:
            predicted_points: list[np.ndarray] = []
            success = True
            for index in range(start, end):
                predicted = _predict_local_transform(
                    scene_gaze_xy[index] / scene_size_array,
                    (int(action_size_array[0]), int(action_size_array[1])),
                    transform,
                    homography=method.endswith("HOMOGRAPHY_REPAIR"),
                )
                if predicted is None:
                    success = False
                    break
                predicted_points.append(predicted)
            if success:
                for index, predicted in zip(range(start, end), predicted_points):
                    action_xy[index] = predicted
                    mapped_mask[index] = True
                    repaired_mask[index] = True
                    repair_method[index] = method
                    sources[index] = method
                    repair_reason[index] = f"local_support={len(controls)};inliers={inliers};residual_norm={residual:.6f}"
                if method.endswith("AFFINE_REPAIR"):
                    affine_count += count
                else:
                    homography_count += count

    # P0's conservative normalized offset/interpolation remains the fallback
    # for unresolved internal short gaps only.
    remaining = repair_short_internal_gaps(
        scene_gaze_xy,
        timestamps,
        action_xy,
        mapped_mask,
        sources,
        scene_size=tuple(scene_size_array.astype(int)),
        action_size=tuple(action_size_array.astype(int)),
        max_gap_samples=config.max_internal_repair_gap_samples,
        max_gap_ms=config.max_internal_repair_gap_ms,
        max_scene_gaze_jump_norm=config.max_fixation_scene_gaze_jump_norm,
    )
    new_repaired = np.asarray(remaining["repaired_mask"], dtype=bool) & ~repaired_mask
    action_xy = remaining["action_xy"]
    mapped_mask = remaining["mapped_mask"]
    sources = list(remaining["mapping_source"])
    repaired_mask |= np.asarray(remaining["repaired_mask"], dtype=bool)
    repair_method[new_repaired] = np.asarray(remaining["repair_method"], dtype=object)[new_repaired]
    gap_type[new_repaired] = np.asarray(remaining["gap_type"], dtype=object)[new_repaired]
    gap_length[new_repaired] = np.asarray(remaining["gap_length"], dtype=np.int64)[new_repaired]
    repair_reason[new_repaired] = "bounded_p0_fallback"

    # Edge repair is deliberately after the internal fallback and remains
    # limited to the explicit three-sample budget.
    edge = _repair_edge_gaps_phase2(
        scene_gaze_xy,
        action_xy,
        mapped_mask,
        sources,
        scene_size=tuple(scene_size_array.astype(int)),
        action_size=tuple(action_size_array.astype(int)),
        max_edge_samples=config.max_edge_repair_samples,
        max_scene_gaze_jump_norm=config.max_fixation_scene_gaze_jump_norm,
    )
    edge_new = np.asarray(edge["repaired_mask"], dtype=bool) & ~repaired_mask
    action_xy = edge["action_xy"]
    mapped_mask = edge["mapped_mask"]
    sources = list(edge["mapping_source"])
    repaired_mask |= np.asarray(edge["repaired_mask"], dtype=bool)
    repair_method[edge_new] = np.asarray(edge["repair_method"], dtype=object)[edge_new]
    gap_type[edge_new] = np.asarray(edge["gap_type"], dtype=object)[edge_new]
    gap_length[edge_new] = np.asarray(edge["gap_length"], dtype=np.int64)[edge_new]
    repair_reason[edge_new] = np.asarray(edge["repair_reason"], dtype=object)[edge_new]

    # Identify and repair only obvious isolated mapping outliers.  A scene
    # gaze jump or a direct anchor is never overwritten by this path.
    valid_original = mapped_mask & np.isfinite(action_xy).all(axis=1)
    for index in range(1, n - 1):
        if not valid_original[index] or repaired_mask[index] or str(sources[index]).startswith("FIXATION_MAST3R"):
            continue
        left = index - 1
        right = index + 1
        if not (valid_original[left] and valid_original[right]):
            continue
        # Require the two neighbours themselves to be locally stable.  This
        # prevents one large spike from making both adjacent samples look
        # like outliers when the loop reaches them.
        if index < 2 or index + 2 >= n or not (valid_original[index - 2] and valid_original[index + 2]):
            continue
        left_neighbour_step = float(np.linalg.norm(action_xy[left] - action_xy[index - 2]))
        right_neighbour_step = float(np.linalg.norm(action_xy[right] - action_xy[index + 2]))
        if left_neighbour_step > float(config.outlier_threshold_px) or right_neighbour_step > float(config.outlier_threshold_px):
            continue
        scene_prediction = (scene_gaze_xy[left] + scene_gaze_xy[right]) / 2.0
        scene_residual = float(np.linalg.norm((scene_gaze_xy[index] - scene_prediction) / scene_size_array))
        action_prediction = (action_xy[left] + action_xy[right]) / 2.0
        action_residual = float(np.linalg.norm(action_xy[index] - action_prediction))
        if scene_residual > float(config.outlier_scene_residual_norm) or action_residual <= float(config.outlier_threshold_px):
            continue
        if not _scene_gaze_guard(scene_gaze_xy, [index], [left, right], tuple(scene_size_array.astype(int)), config.max_fixation_scene_gaze_jump_norm):
            continue
        if not _inside_frame_xy(action_prediction, tuple(action_size_array.astype(int))):
            continue
        action_xy[index] = action_prediction.astype(np.float32)
        repaired_mask[index] = True
        outlier_mask[index] = True
        sources[index] = "FIXATION_OUTLIER_REPAIR"
        repair_method[index] = "FIXATION_OUTLIER_REPAIR"
        gap_type[index] = "ISOLATED_FAILURE"
        gap_length[index] = 1
        repair_reason[index] = f"action_residual_px={action_residual:.3f};scene_residual_norm={scene_residual:.6f}"

    return {
        "action_xy": action_xy,
        "mapped_mask": mapped_mask,
        "repaired_mask": repaired_mask,
        "mapping_source": sources,
        "repair_method": repair_method,
        "gap_type": gap_type,
        "gap_length": gap_length,
        "repair_reason": repair_reason,
        "outlier_mask": outlier_mask,
        "affine_repair_count": int(affine_count),
        "homography_repair_count": int(homography_count),
        "outlier_repair_count": int(outlier_mask.sum()),
    }


def _track_secondary_anchor(
    ordered: pd.DataFrame,
    segment: FixationSegment,
    anchor: Anchor,
    scene_size: tuple[int, int],
    action_meta: VideoMeta,
    cotracker: PointTracker,
    config: Config,
    candidate_by_pair: dict[tuple[int, int], AnchorCandidate],
    run_stats: dict[str, Any],
    logger: CsvLogger,
    prepared_clip: Optional[PreparedCoTrackerCPUClip] = None,
) -> dict[str, Any]:
    """Run one bounded secondary-anchor bidirectional pass.

    P0 keeps its original in-line tracking path.  This helper is deliberately
    used only by P2 and records the one narrowly-scoped exception that permits
    a validated secondary anchor to carry a short, high-motion edge region:
    frame-quality failure alone is not sufficient to accept a point; the
    model direction, confidence, step, scene-gaze distance, time, and bounds
    must all pass.
    """
    n = len(ordered)
    output: dict[str, Any] = {
        "accepted_mask": np.zeros(n, dtype=bool),
        "quality_override_mask": np.zeros(n, dtype=bool),
        "action_xy": np.full((n, 2), np.nan, dtype=np.float32),
        "forward_xy": np.full((n, 2), np.nan, dtype=np.float32),
        "backward_xy": np.full((n, 2), np.nan, dtype=np.float32),
        "forward_confidence": np.full(n, np.nan, dtype=np.float32),
        "backward_confidence": np.full(n, np.nan, dtype=np.float32),
        "track_confidence": np.full(n, np.nan, dtype=np.float32),
        "fb_error": np.full(n, np.nan, dtype=np.float32),
        "forward_valid": np.zeros(n, dtype=bool),
        "backward_valid": np.zeros(n, dtype=bool),
        "source": np.full(n, "UNMAPPED", dtype=object),
        "status": np.full(n, "UNMAPPED", dtype=object),
        "tracking_rejection": ["" for _ in range(n)],
        "track_step": np.full(n, np.nan, dtype=np.float32),
    }
    if not cotracker.available:
        return output
    valid_action_frames = [
        int(value) for value in segment.action_frames if 0 <= int(value) < action_meta.frame_count
    ]
    if not valid_action_frames:
        return output
    track_start = min(valid_action_frames)
    track_end = max(valid_action_frames)
    expected_length = track_end - track_start + 1
    frames: Optional[list[np.ndarray]] = None
    if prepared_clip is None:
        frames = _timed_call(
            run_stats,
            "cotracker_frames_read_secondary",
            read_frame_range,
            action_meta.path,
            track_start,
            track_end,
            _fixation_id=int(anchor.fixation_id),
        )
        frame_count = len(frames)
    else:
        frame_count = prepared_clip.frame_count
        _record_execution_duration(
            run_stats,
            "cotracker_frames_reused_secondary",
            0.0,
            fixation_id=int(anchor.fixation_id),
            details={"frame_count": frame_count, "start_frame": track_start, "end_frame": track_end},
        )
    if frame_count != expected_length:
        logger.log(
            "cotracker_secondary",
            "Could not read complete action frame range for secondary anchor",
            status="warning",
            fixation_id=int(anchor.fixation_id),
            anchor_id=int(anchor.anchor_id),
            start_frame=track_start,
            end_frame=track_end,
            frames_read=frame_count,
            expected_frames=expected_length,
        )
        return output
    anchor_frame_index = int(anchor.action_frame - track_start)
    if anchor_frame_index < 0 or anchor_frame_index >= frame_count:
        return output
    try:
        run_stats["cotracker_attempts"] = int(run_stats.get("cotracker_attempts", 0)) + 1
        raise_if_cancelled(config, "secondary-anchor tracking")
        tracked = _timed_call(
            run_stats,
            "cotracker_track_secondary",
            cotracker.track_bidirectional,
            frames,
            anchor_frame_index,
            anchor.action_xy,
            **({"cpu_clip": prepared_clip} if prepared_clip is not None else {}),
            _fixation_id=int(anchor.fixation_id),
        )
        raise_if_cancelled(config, "secondary-anchor tracking")
    except PipelineCancelled:
        raise
    except Exception as exc:
        logger.error(
            "cotracker_secondary",
            f"Secondary-anchor tracking failed: {type(exc).__name__}: {exc}",
            fixation_id=int(anchor.fixation_id),
            anchor_id=int(anchor.anchor_id),
        )
        return output
    if tracked is None:
        return output
    merged = merge_bidirectional_tracks(
        tracked["forward_xy"],
        tracked["forward_confidence"],
        tracked["backward_xy"],
        tracked["backward_confidence"],
        max_disagreement_px=config.cotracker_max_fb_error_px,
        min_confidence=config.cotracker_min_conf,
        frame_size=(action_meta.width, action_meta.height),
    )
    run_stats["cotracker_successes"] = int(run_stats.get("cotracker_successes", 0)) + 1
    merged_xy = merged["action_xy"]
    finite_steps = np.isfinite(merged_xy).all(axis=1)
    track_step_by_frame = np.full(len(merged_xy), np.nan, dtype=np.float32)
    if len(merged_xy):
        track_step_by_frame[0] = 0.0 if finite_steps[0] else np.nan
    if len(merged_xy) > 1:
        adjacent = finite_steps[1:] & finite_steps[:-1]
        track_step_by_frame[1:][adjacent] = np.linalg.norm(
            merged_xy[1:][adjacent] - merged_xy[:-1][adjacent], axis=1
        )

    anchor_scene_gaze = np.asarray(segment.scene_gaze_xy[anchor.sample_position], dtype=np.float64)
    for index, (_, row) in enumerate(ordered.iterrows()):
        action_frame = int(row["action_frame"])
        relative = action_frame - track_start
        if relative < 0 or relative >= len(merged["action_xy"]):
            output["tracking_rejection"][index] = "track_frame_out_of_range"
            continue
        output["forward_xy"][index] = tracked["forward_xy"][relative]
        output["backward_xy"][index] = tracked["backward_xy"][relative]
        output["forward_confidence"][index] = tracked["forward_confidence"][relative]
        output["backward_confidence"][index] = tracked["backward_confidence"][relative]
        output["fb_error"][index] = merged["forward_backward_error_px"][relative]
        output["forward_valid"][index] = bool(merged["forward_valid"][relative])
        output["backward_valid"][index] = bool(merged["backward_valid"][relative])
        if not bool(merged["valid"][relative]):
            output["tracking_rejection"][index] = "track_direction_failed_or_low_confidence"
            continue
        step = track_step_by_frame[relative]
        output["track_step"][index] = step
        if np.isfinite(step) and step > float(config.max_track_step_px):
            output["tracking_rejection"][index] = "large_track_step"
            continue
        candidate = candidate_by_pair.get((int(row["scene_frame"]), action_frame))
        quality_ok = bool(candidate is not None and candidate.pair_quality_ok)
        quality_override = False
        if not quality_ok:
            sample_delta = abs(index - int(anchor.sample_position))
            time_delta_ms = abs(float(segment.timestamps[index] - segment.timestamps[anchor.sample_position]))
            if sample_delta > int(config.max_secondary_quality_override_samples) or time_delta_ms > float(config.max_secondary_quality_override_ms):
                output["tracking_rejection"][index] = "secondary_quality_override_scope"
                continue
            # The caller stores the real scene dimensions in attrs for this
            # helper.  A finite normalized comparison is still required.
            current_scene_gaze = np.asarray(segment.scene_gaze_xy[index], dtype=np.float64)
            if not np.isfinite(current_scene_gaze).all() or not np.isfinite(anchor_scene_gaze).all():
                output["tracking_rejection"][index] = "secondary_scene_gaze_unavailable"
                continue
            delta = np.linalg.norm((current_scene_gaze - anchor_scene_gaze) / np.asarray(scene_size, dtype=np.float64))
            if not np.isfinite(delta) or delta > float(config.max_fixation_scene_gaze_jump_norm):
                output["tracking_rejection"][index] = "secondary_scene_gaze_jump_guard"
                continue
            quality_override = True
        output["action_xy"][index] = merged["action_xy"][relative]
        output["track_confidence"][index] = merged["confidence"][relative]
        raw_source = str(merged["mapping_source"][relative])
        if anchor.role == "secondary" and raw_source.startswith("FIXATION_COTRACKER"):
            raw_source = raw_source.replace("FIXATION_COTRACKER", "FIXATION_COTRACKER_SECONDARY", 1)
        output["source"][index] = raw_source
        output["status"][index] = "MAPPED"
        output["accepted_mask"][index] = True
        output["quality_override_mask"][index] = quality_override
        output["tracking_rejection"][index] = "secondary_frame_quality_guarded" if quality_override else ""
        run_stats["cotracker_propagated_samples"] = int(run_stats.get("cotracker_propagated_samples", 0)) + 1
        if quality_override:
            run_stats["secondary_quality_overrides"] = int(run_stats.get("secondary_quality_overrides", 0)) + 1
    return output
