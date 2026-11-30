"""MASt3R keyframe fixation mapper."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import time
from collections import Counter
from typing import (
    TYPE_CHECKING,
    Any,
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
    _record_execution_timing,
    _timed_call,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    _apply_candidate_quality,
    _bounded_confidence,
    base_result,
)
from headgaze_v01.application.gaze_transfer.frame_quality import (
    detect_fixation_large_head_motion,
    rank_anchor_candidates,
    scan_fixation_frame_quality,
)
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.geometry import (
    _gaze_near_visual_controls,
    _gaze_within_visual_control_hull,
    _sample_time_seconds,
    transfer_gaze_local,
)
from headgaze_v01.application.gaze_transfer.keyframes import (
    _correspondences_from_keyframe_controls,
    _nearest_cached_correspondence_pair,
    _track_keyframe_view_controls,
)
from headgaze_v01.application.gaze_transfer.logging_io import (
    CsvLogger,
    fixation_mapping_summary_row,
)
from headgaze_v01.application.gaze_transfer.mast3r_matcher import _Mast3RViewPrefetcher
from headgaze_v01.application.gaze_transfer.models import (
    AnchorCandidate,
    Config,
    CorrespondenceSet,
    FixationMappingState,
    FixationSegment,
    FrameQuality,
    HeadMotionMetrics,
    LocalTransfer,
    VideoMeta,
)
from headgaze_v01.application.gaze_transfer.track_merge import (
    fit_visual_control_transform,
    rank_visual_control_seed_candidates,
    select_visual_control_pairs,
)


def map_fixation_keyframe_mast3r(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: CorrespondenceMatcher,
    logger: CsvLogger,
    run_stats: dict[str, Any],
    quality_cache: dict[tuple[str, int], FrameQuality],
    motion_cache: dict[tuple[str, int], HeadMotionMetrics],
    frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
    anchor_id: int,
    frame_readers: Optional[dict[str, VideoFrameReader]] = None,
    cross_fixation_cache: Optional[list[dict[str, Any]]] = None,
    prefetch_executor: Optional[ThreadPoolExecutor] = None,
    imu_intervals: Optional[list[tuple[float, float, float]]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Map each sample from MASt3R-seeded controls and checked paired-view LK.

    The initial reference is selected from a short quality-ranked candidate
    list, preferring the earliest sample in that list so sequential propagation
    can cover most of the fixation. The opt-in cross-fixation mode may first
    try a short-lived prior fixation seed, but it must propagate controls in
    both views and pass the same local support and residual checks. Each real
    sample still gets a fresh local gaze fit. Failures trigger a bounded
    exact-pair MASt3R refresh. A failed refresh remains unmapped; no fallback
    coordinate is fabricated.
    """
    ordered = group.sort_values("timestamp")
    segment = FixationSegment.from_group(fixation_id, ordered)
    results = [base_result(row) for _, row in ordered.iterrows()]
    candidates = _timed_call(
        run_stats,
        "fixation_quality_scan_keyframe_mast3r",
        scan_fixation_frame_quality,
        ordered,
        scene_meta,
        action_meta,
        config,
        _fixation_id=int(fixation_id),
        quality_cache=quality_cache,
        motion_cache=motion_cache,
        frame_cache=frame_cache,
        frame_readers=frame_readers,
    )
    candidate_by_pair = {(int(item.scene_frame), int(item.action_frame)): item for item in candidates}
    run_stats["fixation_quality_scans"] = int(run_stats.get("fixation_quality_scans", 0)) + len(candidates)
    run_stats["samplewise_pair_count"] = int(run_stats.get("samplewise_pair_count", 0)) + len(candidates)
    for result, (_, row) in zip(results, ordered.iterrows()):
        sample_id = int(row.get("sample_id", -1))
        result["analysis_source_id"] = config.analysis_source_id
        result["mapping_mode"] = str(config.mapping_mode)
        result["mapping_transform_id"] = f"fixation:{int(fixation_id)}:sample:{sample_id}"
        _apply_candidate_quality(
            result,
            candidate_by_pair.get((int(row["scene_frame"]), int(row["action_frame"]))),
        )

    ordered_frame_pairs = list(
        dict.fromkeys(
            (int(row["scene_frame"]), int(row["action_frame"]))
            for _, row in ordered.iterrows()
        )
    )
    frame_pair_positions = {pair: index for index, pair in enumerate(ordered_frame_pairs)}
    view_prefetcher = (
        _Mast3RViewPrefetcher(
            mast3r,
            prefetch_executor,
            scene_meta.path,
            action_meta.path,
            frame_cache,
            run_stats,
            int(fixation_id),
        )
        if (
            str(config.mapping_mode) in {"keyframe_mast3r", "cross_fixation_keyframe_mast3r"}
            and bool(getattr(config, "enable_mast3r_view_prefetch", True))
            and prefetch_executor is not None
            and callable(getattr(mast3r, "prepare_view_pair", None))
        )
        else None
    )

    def next_likely_pair(pair: tuple[int, int]) -> Optional[tuple[int, int]]:
        index = frame_pair_positions.get(pair)
        if index is None:
            return None
        for candidate_pair in ordered_frame_pairs[index + 1 :]:
            if candidate_pair != pair:
                return candidate_pair
        return None

    match_cache: dict[tuple[int, int], tuple[Optional[CorrespondenceSet], str]] = {}
    control_state: Optional[dict[str, Any]] = None
    postfixation_control_snapshot: Optional[dict[str, Any]] = None
    cross_fixation_seeded = False
    cross_fixation_propagation_attempts = 0
    cross_fixation_rejection_by_sample: dict[int, str] = {}
    refresh_attempts = 0
    match_attempts_before = int(run_stats.get("keyframe_mast3r_match_attempts", 0))
    control_radius = max(float(config.local_match_radius), *[float(value) for value in config.local_match_radii])
    reason_counts: Counter[str] = Counter()
    total_flow_steps = 0
    fixation_end_time_sec = _sample_time_seconds(ordered.iloc[-1]) if len(ordered) else float("nan")

    def match_pair(pair: tuple[int, int], *, refresh: bool) -> tuple[Optional[CorrespondenceSet], str]:
        nonlocal refresh_attempts
        # Exact-pair correspondences are deterministic inputs and stay cached
        # for the whole fixation, including after a local propagation failure.
        # Refresh means matching a new exact frame pair, not repeating an
        # identical heavyweight MASt3R call.
        if pair in match_cache:
            return match_cache[pair]
        if refresh:
            refresh_limit = max(int(config.keyframe_max_refreshes_per_fixation), 0)
            if refresh_attempts >= refresh_limit:
                run_stats["keyframe_refresh_budget_exhaustions"] = int(
                    run_stats.get("keyframe_refresh_budget_exhaustions", 0)
                ) + 1
                return None, "refresh_budget_exhausted"
            refresh_attempts += 1
            run_stats["keyframe_refresh_attempts"] = int(run_stats.get("keyframe_refresh_attempts", 0)) + 1
        scene_frame = _cached_frame(scene_meta.path, pair[0], frame_cache, frame_readers)
        action_frame = _cached_frame(action_meta.path, pair[1], frame_cache, frame_readers)
        if scene_frame is None or action_frame is None:
            match_cache[pair] = (None, "frame_unreadable")
            return match_cache[pair]
        prepared_views = view_prefetcher.take(pair) if view_prefetcher is not None else None
        if view_prefetcher is not None and prepared_views is None:
            run_stats["mast3r_view_prefetch_on_demand"] = int(
                run_stats.get("mast3r_view_prefetch_on_demand", 0)
            ) + 1
        if view_prefetcher is not None:
            view_prefetcher.schedule(next_likely_pair(pair))
        run_stats["keyframe_mast3r_match_attempts"] = int(
            run_stats.get("keyframe_mast3r_match_attempts", 0)
        ) + 1
        run_stats["samplewise_match_attempts"] = int(run_stats.get("samplewise_match_attempts", 0)) + 1
        match_kwargs: dict[str, Any] = {
            "timing_sink": run_stats,
            "timing_context": {
                "fixation_id": int(fixation_id),
                "mapping_mode": str(config.mapping_mode),
                "scene_frame": int(pair[0]),
                "action_frame": int(pair[1]),
            },
        }
        if view_prefetcher is not None:
            match_kwargs["prepared_views"] = prepared_views
        try:
            corr = _timed_call(
                run_stats,
                "mast3r_keyframe_match" if not refresh else "mast3r_keyframe_refresh",
                mast3r.match,
                scene_frame,
                action_frame,
                **match_kwargs,
                _fixation_id=int(fixation_id),
                _timing_details={"frame_pair": f"{pair[0]}:{pair[1]}", "refresh": bool(refresh)},
            )
        except Exception as exc:
            corr = None
            reason = f"mast3r_match_error:{type(exc).__name__}"
            logger.error(
                "mast3r_keyframe_match",
                f"Keyframe MASt3R match failed: {type(exc).__name__}: {exc}",
                fixation_id=int(fixation_id),
                scene_frame=int(pair[0]),
                action_frame=int(pair[1]),
            )
        else:
            reason = "mast3r_no_correspondences" if corr is None or not len(corr.scene_xy) else "mast3r_frame_pair_refreshed"
        if corr is None or not len(corr.scene_xy):
            run_stats["keyframe_mast3r_match_failures"] = int(
                run_stats.get("keyframe_mast3r_match_failures", 0)
            ) + 1
            run_stats["samplewise_match_failures"] = int(run_stats.get("samplewise_match_failures", 0)) + 1
            match_cache[pair] = (None, reason)
            return match_cache[pair]
        run_stats["keyframe_mast3r_match_successes"] = int(
            run_stats.get("keyframe_mast3r_match_successes", 0)
        ) + 1
        run_stats["samplewise_match_successes"] = int(run_stats.get("samplewise_match_successes", 0)) + 1
        run_stats.setdefault("correspondence_counts", []).append(int(len(corr.scene_xy)))
        match_cache[pair] = (corr, reason)
        return match_cache[pair]

    def make_control_state(
        pair: tuple[int, int],
        row: pd.Series,
        corr: CorrespondenceSet,
        candidate: Optional[AnchorCandidate],
        *,
        seed_rank: int,
        state_role: str,
    ) -> tuple[Optional[dict[str, Any]], str]:
        gaze_xy = np.asarray([safe_float(row.get("gaze_x")), safe_float(row.get("gaze_y"))], dtype=np.float32)
        if candidate is None:
            return None, "quality_record_missing"
        scene_points, action_points, confidence = select_visual_control_pairs(corr, config, gaze_xy)
        if len(scene_points) < max(4, int(config.keyframe_min_control_points)):
            return None, "poor_local_support"
        run_stats["keyframe_validation_attempts"] = int(
            run_stats.get("keyframe_validation_attempts", 0)
        ) + 1
        fit = _timed_call(
            run_stats,
            "keyframe_cross_view_validation",
            fit_visual_control_transform,
            scene_points,
            action_points,
            confidence,
            (scene_meta.width, scene_meta.height),
            (action_meta.width, action_meta.height),
            config,
            _fixation_id=int(fixation_id),
            _timing_details={"sample_id": int(row.get("sample_id", -1)), "source": "seed"},
        )
        if not bool(fit.get("geometry_ok", False)):
            run_stats["keyframe_validation_failures"] = int(
                run_stats.get("keyframe_validation_failures", 0)
            ) + 1
            return None, "control_geometry_or_residual"
        run_stats["keyframe_validation_successes"] = int(
            run_stats.get("keyframe_validation_successes", 0)
        ) + 1
        sample_id = int(row.get("sample_id", -1))
        return {
            "pair": (int(pair[0]), int(pair[1])),
            "scene_xy": np.asarray(scene_points, dtype=np.float32),
            "action_xy": np.asarray(action_points, dtype=np.float32),
            "confidence": np.asarray(confidence, dtype=np.float32),
            "template": corr,
            "seed_sample_id": sample_id,
            "seed_rank": int(seed_rank),
            "seed_anchor_score": float(candidate.anchor_score),
            "transform_id": f"fixation:{int(fixation_id)}:keyframe:{state_role}:{sample_id}:{int(seed_rank)}",
            "origin_fixation_id": int(fixation_id),
            "origin_sample_id": sample_id,
            "origin_scene_frame": int(pair[0]),
            "origin_action_frame": int(pair[1]),
            "origin_time_sec": _sample_time_seconds(row),
            "last_sample_time_sec": _sample_time_seconds(row),
            "cross_fixation_reused": False,
            "fit": fit,
        }, "stable_views"

    # Try only a bounded shortlist, selecting the earliest sample within that
    # quality-ranked list for a mostly forward sequential pass.
    ranked_seed_candidates = rank_visual_control_seed_candidates(candidates, config.max_anchor_candidates)
    if not ranked_seed_candidates:
        # Keep an explicit review-only seed path for recordings whose frames
        # all fail the global sharpness/motion screen. Local LK and two-view
        # residual checks still govern reuse, while row-level evidence remains
        # false unless its frame-quality candidate passes the normal gate.
        ranked_seed_candidates = rank_anchor_candidates(candidates)[: max(1, int(config.max_anchor_candidates))]
        if ranked_seed_candidates:
            run_stats["keyframe_low_quality_seed_candidates"] = int(
                run_stats.get("keyframe_low_quality_seed_candidates", 0)
            ) + len(ranked_seed_candidates)
    seed_rank_by_identity = {id(candidate): rank for rank, candidate in enumerate(ranked_seed_candidates, start=1)}
    seed_attempts = sorted(ranked_seed_candidates, key=lambda item: int(item.sample_position))
    run_stats["keyframe_seed_candidates"] = int(run_stats.get("keyframe_seed_candidates", 0)) + len(seed_attempts)
    cross_rejection_counts: Counter[str] = Counter()

    def try_cross_fixation_seed(
        source_state: dict[str, Any],
        seed_candidate: AnchorCandidate,
        seed_row: pd.Series,
    ) -> tuple[Optional[dict[str, Any]], str]:
        nonlocal total_flow_steps, cross_fixation_propagation_attempts
        pair = (int(seed_candidate.scene_frame), int(seed_candidate.action_frame))
        origin_fixation_id = int(source_state.get("origin_fixation_id", -1))
        origin_time_sec = safe_float(source_state.get("origin_time_sec"))
        target_time_sec = _sample_time_seconds(seed_row)
        previous_time_sec = safe_float(source_state.get("last_sample_time_sec"))
        max_age = max(float(config.cross_fixation_max_age_sec), 0.0)
        if origin_fixation_id < 0 or origin_fixation_id == int(fixation_id):
            return None, "source_not_from_prior_fixation"
        if not all(math.isfinite(value) for value in (origin_time_sec, target_time_sec, previous_time_sec)):
            return None, "sample_time_unavailable"
        age_sec = target_time_sec - origin_time_sec
        gap_sec = target_time_sec - previous_time_sec
        if age_sec < 0.0 or gap_sec < 0.0:
            return None, "temporal_order_reversed"
        if age_sec > max_age:
            return None, "origin_seed_too_old"
        if gap_sec > max_age:
            return None, "inter_fixation_gap_exceeded"
        if not getattr(config, "cross_fixation_adaptive_motion_reuse", True):
            if math.isfinite(fixation_end_time_sec) and fixation_end_time_sec >= origin_time_sec:
                if fixation_end_time_sec - origin_time_sec > max_age:
                    return None, "origin_seed_expires_within_fixation"
        scene_frame_limit = max(1, int(math.ceil(max(float(scene_meta.fps), 1.0) * max_age)))
        action_frame_limit = max(1, int(math.ceil(max(float(action_meta.fps), 1.0) * max_age)))
        previous_pair = tuple(int(value) for value in source_state["pair"])
        if abs(pair[0] - previous_pair[0]) > scene_frame_limit or abs(pair[1] - previous_pair[1]) > action_frame_limit:
            return None, "paired_frame_span_exceeded"

        scene_source = np.asarray(source_state["scene_xy"], dtype=np.float32)
        action_source = np.asarray(source_state["action_xy"], dtype=np.float32)
        confidence_source = np.asarray(source_state["confidence"], dtype=np.float32)
        source_mask = (
            np.isfinite(scene_source).all(axis=1)
            & np.isfinite(action_source).all(axis=1)
            & np.isfinite(confidence_source)
        )
        gaze_xy = np.asarray([safe_float(seed_row.get("gaze_x")), safe_float(seed_row.get("gaze_y"))], dtype=np.float32)
        if not _gaze_near_visual_controls(
            gaze_xy,
            scene_source[source_mask],
            (scene_meta.width, scene_meta.height),
            control_radius,
        ):
            return None, "gaze_outside_local_support"
        requires_hull = bool(getattr(config, "cross_fixation_requires_control_hull", False))
        if requires_hull and not _gaze_within_visual_control_hull(gaze_xy, scene_source[source_mask]):
            return None, "gaze_outside_local_hull"
        propagation_budget = max(
            int(config.cross_fixation_max_propagations_per_fixation), 0
        )
        if cross_fixation_propagation_attempts >= propagation_budget:
            return None, "cross_fixation_propagation_budget_exhausted"
        cross_fixation_propagation_attempts += 1
        run_stats["cross_fixation_propagation_attempts"] = int(
            run_stats.get("cross_fixation_propagation_attempts", 0)
        ) + 1
        timing_context = {
            "origin_fixation_id": origin_fixation_id,
            "origin_sample_id": int(source_state.get("origin_sample_id", source_state.get("seed_sample_id", -1))),
            "origin_scene_frame": int(source_state.get("origin_scene_frame", previous_pair[0])),
            "origin_action_frame": int(source_state.get("origin_action_frame", previous_pair[1])),
            "origin_time_sec": origin_time_sec,
            "reuse_age_sec": age_sec,
            "source_fixation_id": int(source_state.get("last_fixation_id", origin_fixation_id)),
            "source_scene_frame": previous_pair[0],
            "source_action_frame": previous_pair[1],
            "target_scene_frame": pair[0],
            "target_action_frame": pair[1],
            "sample_id": int(seed_candidate.sample_id),
        }
        skip_dense_lk = bool(getattr(config, "cross_fixation_skip_dense_lk", True))
        if skip_dense_lk:
            scene_points = scene_source.copy()
            action_points = action_source.copy()
            scene_metrics = {"steps": 0, "reason": "stable"}
            action_metrics = {"steps": 0, "reason": "stable"}
            paired_valid = source_mask.copy()
            flow_steps = 0
        else:
            started = time.perf_counter()
            scene_points, scene_valid, scene_metrics = _timed_call(
                run_stats,
                "cross_fixation_lk_scene_propagation",
                _track_keyframe_view_controls,
                scene_meta.path,
                previous_pair[0],
                pair[0],
                scene_source,
                source_mask,
                scene_meta,
                config,
                frame_cache,
                frame_readers,
                _fixation_id=int(fixation_id),
                _timing_details=timing_context,
            )
            action_points, action_valid, action_metrics = _timed_call(
                run_stats,
                "cross_fixation_lk_action_propagation",
                _track_keyframe_view_controls,
                action_meta.path,
                previous_pair[1],
                pair[1],
                action_source,
                source_mask,
                action_meta,
                config,
                frame_cache,
                frame_readers,
                _fixation_id=int(fixation_id),
                _timing_details=timing_context,
            )
            _record_execution_timing(
                run_stats,
                "cross_fixation_lk_paired_propagation_total",
                started,
                fixation_id=int(fixation_id),
                details=timing_context,
            )
            flow_steps = int(scene_metrics.get("steps", 0)) + int(action_metrics.get("steps", 0))
            run_stats["cross_fixation_lk_frame_steps"] = int(
                run_stats.get("cross_fixation_lk_frame_steps", 0)
            ) + flow_steps
            total_flow_steps += flow_steps
            paired_valid = np.asarray(scene_valid, dtype=bool) & np.asarray(action_valid, dtype=bool)
        minimum = max(4, int(config.keyframe_min_control_points))
        if int(paired_valid.sum()) < minimum:
            flow_reasons = [
                str(metrics.get("reason", ""))
                for metrics in (scene_metrics, action_metrics)
                if str(metrics.get("reason", "")) not in {"", "stable"}
            ]
            return None, flow_reasons[0] if flow_reasons else "paired_support_insufficient"
        scene_points = np.asarray(scene_points, dtype=np.float32)[paired_valid]
        action_points = np.asarray(action_points, dtype=np.float32)[paired_valid]
        confidence = confidence_source[paired_valid]
        if not _gaze_near_visual_controls(
            gaze_xy,
            scene_points,
            (scene_meta.width, scene_meta.height),
            control_radius,
        ):
            return None, "gaze_outside_local_support"
        if requires_hull and not _gaze_within_visual_control_hull(gaze_xy, scene_points):
            return None, "gaze_outside_local_hull"
        propagated_corr = _correspondences_from_keyframe_controls(
            source_state["template"], scene_points, action_points, confidence
        )
        state, reason = make_control_state(
            pair,
            seed_row,
            propagated_corr,
            seed_candidate,
            seed_rank=seed_rank_by_identity[id(seed_candidate)],
            state_role="crossfixation",
        )
        if state is None:
            return None, reason
        for key in (
            "origin_fixation_id",
            "origin_sample_id",
            "origin_scene_frame",
            "origin_action_frame",
            "origin_time_sec",
        ):
            state[key] = source_state.get(key)
        state["last_sample_time_sec"] = target_time_sec
        state["last_fixation_id"] = int(fixation_id)
        state["cross_fixation_reused"] = True
        state["cross_fixation_age_sec"] = float(age_sec)
        state["consecutive_reuse_count"] = int(source_state.get("consecutive_reuse_count", 0)) + 1
        state["cross_fixation_source_fixation_id"] = int(
            source_state.get("last_fixation_id", origin_fixation_id)
        )
        state["transform_id"] = (
            f"fixation:{origin_fixation_id}:sample:{state['origin_sample_id']}"
            f":cross_fixation:{int(fixation_id)}:sample:{int(seed_candidate.sample_id)}"
        )
        return state, "cross_fixation_lk_reused"

    has_large_motion = False
    motion_reasons: str = ""
    can_attempt_cross_fixation_reuse = True
    if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r":
        f_start = _sample_time_seconds(ordered.iloc[0])
        f_end = _sample_time_seconds(ordered.iloc[-1])
        has_large_motion, motion_reasons = detect_fixation_large_head_motion(
            candidates,
            config,
            imu_intervals=imu_intervals,
            fixation_time_range=(f_start, f_end),
        )
        if has_large_motion:
            can_attempt_cross_fixation_reuse = False
            if cross_fixation_cache is not None:
                cross_fixation_cache.clear()
            run_stats["cross_fixation_large_motion_refreshes"] = int(
                run_stats.get("cross_fixation_large_motion_refreshes", 0)
            ) + 1
            cross_rejection_counts["large_head_motion"] += 1
            logger.log(
                "cross_fixation_large_motion",
                f"Fixation {int(fixation_id)} experienced large head motion: {motion_reasons}. Forcing fresh MASt3R seed.",
                fixation_id=int(fixation_id),
                reasons=motion_reasons,
            )
        elif cross_fixation_cache and bool(getattr(config, "cross_fixation_adaptive_motion_reuse", True)):
            last_reuse_count = int(cross_fixation_cache[-1].get("consecutive_reuse_count", 0))
            max_reuse_allowed = max(1, int(config.cross_fixation_max_reuse_fixations))
            if last_reuse_count >= max_reuse_allowed:
                can_attempt_cross_fixation_reuse = False
                run_stats["cross_fixation_max_reuse_reached_refreshes"] = int(
                    run_stats.get("cross_fixation_max_reuse_reached_refreshes", 0)
                ) + 1
                cross_rejection_counts["max_reuse_fixations_reached"] += 1
                logger.log(
                    "cross_fixation_max_reuse_reached",
                    f"Fixation {int(fixation_id)} reached max consecutive cross-fixation reuse ({last_reuse_count} >= {max_reuse_allowed}). Forcing fresh MASt3R seed.",
                    fixation_id=int(fixation_id),
                    consecutive_reuses=last_reuse_count,
                    max_allowed=max_reuse_allowed,
                )

    if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r" and cross_fixation_cache and can_attempt_cross_fixation_reuse:
        for seed_candidate in seed_attempts:
            position = int(seed_candidate.sample_position)
            if position < 0 or position >= len(ordered):
                continue
            seed_row = ordered.iloc[position]
            candidate_reasons: list[str] = []
            # Key-viewpoint Memory Graph (视点记忆图谱):
            # Prioritize the most recent anchor first for temporal continuity; if it is rejected
            # (e.g. gaze shifted outside support), query older cache anchors sorted by spatial proximity to target gaze.
            cache_window = list(cross_fixation_cache[-max(int(config.cross_fixation_cache_size), 1):])
            gaze_target = np.asarray([safe_float(seed_row.get("gaze_x")), safe_float(seed_row.get("gaze_y"))], dtype=np.float32)
            if len(cache_window) > 1 and np.isfinite(gaze_target).all():
                most_recent = cache_window[-1]
                older_anchors = cache_window[:-1]
                def _spatial_dist(st: dict[str, Any]) -> float:
                    pts = np.asarray(st.get("scene_xy", []), dtype=np.float32)
                    if len(pts) > 0 and np.isfinite(pts).all():
                        centroid = np.mean(pts, axis=0)
                        return float(np.linalg.norm(centroid - gaze_target))
                    return float("inf")
                candidate_sources = [most_recent] + sorted(older_anchors, key=_spatial_dist)
            else:
                candidate_sources = list(reversed(cache_window))
            for source_state in candidate_sources:
                run_stats["cross_fixation_seed_attempts"] = int(
                    run_stats.get("cross_fixation_seed_attempts", 0)
                ) + 1
                state, cross_reason = try_cross_fixation_seed(source_state, seed_candidate, seed_row)
                if state is not None:
                    control_state = state
                    cross_fixation_seeded = True
                    run_stats["cross_fixation_seed_successes"] = int(
                        run_stats.get("cross_fixation_seed_successes", 0)
                    ) + 1
                    run_stats.setdefault("cross_fixation_selected_seed_sample_ids", []).append(
                        int(seed_candidate.sample_id)
                    )
                    logger.log(
                        "cross_fixation_keyframe_reuse",
                        "Reused a prior MASt3R seed after paired-view LK and local validation",
                        fixation_id=int(fixation_id),
                        sample_id=int(seed_candidate.sample_id),
                        origin_fixation_id=int(state["origin_fixation_id"]),
                        origin_sample_id=int(state["origin_sample_id"]),
                        origin_scene_frame=int(state["origin_scene_frame"]),
                        origin_action_frame=int(state["origin_action_frame"]),
                        reuse_age_sec=float(state["cross_fixation_age_sec"]),
                    )
                    break
                candidate_reasons.append(cross_reason)
                cross_rejection_counts[cross_reason] += 1
                run_stats["cross_fixation_seed_rejections"] = int(
                    run_stats.get("cross_fixation_seed_rejections", 0)
                ) + 1
            if control_state is not None:
                break
            if candidate_reasons:
                cross_fixation_rejection_by_sample[int(seed_candidate.sample_id)] = ";".join(
                    sorted(set(candidate_reasons))
                )
                reason_counts.update(candidate_reasons)

    if control_state is None:
        for seed_candidate in seed_attempts:
            run_stats["keyframe_seed_attempts"] = int(run_stats.get("keyframe_seed_attempts", 0)) + 1
            position = int(seed_candidate.sample_position)
            if position < 0 or position >= len(ordered):
                continue
            seed_row = ordered.iloc[position]
            pair = (int(seed_candidate.scene_frame), int(seed_candidate.action_frame))
            corr, _ = match_pair(pair, refresh=False)
            if corr is None:
                continue
            control_state, seed_reason = make_control_state(
                pair,
                seed_row,
                corr,
                seed_candidate,
                seed_rank=seed_rank_by_identity[id(seed_candidate)],
                state_role="seed",
            )
            if control_state is not None:
                run_stats["keyframe_seed_successes"] = int(run_stats.get("keyframe_seed_successes", 0)) + 1
                run_stats.setdefault("keyframe_selected_seed_sample_ids", []).append(int(seed_candidate.sample_id))
                logger.log(
                    "keyframe_mast3r_seed",
                    "Selected a stable gaze-local MASt3R keyframe from the ranked fixation candidates",
                    fixation_id=int(fixation_id),
                    sample_id=int(seed_candidate.sample_id),
                    candidate_rank=int(control_state["seed_rank"]),
                    shortlist_size=len(seed_attempts),
                    scene_frame=int(pair[0]),
                    action_frame=int(pair[1]),
                )
                break
            run_stats["keyframe_seed_rejections"] = int(run_stats.get("keyframe_seed_rejections", 0)) + 1
            reason_counts[seed_reason] += 1
    if control_state is None and seed_attempts:
        run_stats["keyframe_seed_failures"] = int(run_stats.get("keyframe_seed_failures", 0)) + 1

    action_xy = np.full((len(results), 2), np.nan, dtype=np.float32)
    direct_mask = np.zeros(len(results), dtype=bool)
    state_sources = np.full(len(results), "UNMAPPED", dtype=object)
    state_status = np.full(len(results), "UNMAPPED", dtype=object)
    for index, ((_, row), result) in enumerate(zip(ordered.iterrows(), results)):
        pair = (int(row["scene_frame"]), int(row["action_frame"]))
        candidate = candidate_by_pair.get(pair)
        gaze_xy = np.asarray([safe_float(row.get("gaze_x")), safe_float(row.get("gaze_y"))], dtype=np.float32)
        valid_input = bool(row.get("valid_input", row.get("gaze_valid", False))) and np.isfinite(gaze_xy).all()
        transfer: Optional[LocalTransfer] = None
        transform_fit: dict[str, Any] = {}
        refresh_reason = "keyframe_unavailable"
        failure_reason = ""
        used_keyframe_controls = False
        used_lk_propagation = False
        used_cross_fixation_propagation = False
        budget_nearest_fallback = False
        corr: Optional[CorrespondenceSet] = None

        if not valid_input:
            failure_reason = "invalid_gaze_sample"
            refresh_reason = "invalid_gaze"
        elif not (0 <= pair[0] < scene_meta.frame_count and 0 <= pair[1] < action_meta.frame_count):
            failure_reason = "frame_out_of_range"
            refresh_reason = "geometry_error"
        else:
            state_for_sample = control_state
            reuse_reason = "keyframe_seed"
            scene_points = action_points = confidence = None
            scene_valid = action_valid = None
            scene_flow_metrics: dict[str, Any] = {"steps": 0, "max_fb_error_px": 0.0, "max_step_px": 0.0}
            action_flow_metrics: dict[str, Any] = {"steps": 0, "max_fb_error_px": 0.0, "max_step_px": 0.0}

            if state_for_sample is not None:
                previous_pair = tuple(int(value) for value in state_for_sample["pair"])
                cross_reuse_failure = ""
                used_cross_fixation_propagation = bool(state_for_sample.get("cross_fixation_reused", False))
                if used_cross_fixation_propagation and previous_pair != pair:
                    origin_time_sec = safe_float(state_for_sample.get("origin_time_sec"))
                    sample_time_sec = _sample_time_seconds(row)
                    previous_time_sec = safe_float(state_for_sample.get("last_sample_time_sec"))
                    max_age = max(float(config.cross_fixation_max_age_sec), 0.0)
                    if not all(math.isfinite(value) for value in (origin_time_sec, sample_time_sec, previous_time_sec)):
                        cross_reuse_failure = "sample_time_unavailable"
                    elif sample_time_sec < origin_time_sec or sample_time_sec < previous_time_sec:
                        cross_reuse_failure = "temporal_order_reversed"
                    elif sample_time_sec - origin_time_sec > max_age:
                        cross_reuse_failure = "origin_seed_too_old"
                    elif sample_time_sec - previous_time_sec > max_age:
                        cross_reuse_failure = "inter_fixation_gap_exceeded"
                    elif (
                        abs(pair[0] - previous_pair[0]) > max(1, int(math.ceil(max(float(scene_meta.fps), 1.0) * max_age)))
                        or abs(pair[1] - previous_pair[1]) > max(1, int(math.ceil(max(float(action_meta.fps), 1.0) * max_age)))
                    ):
                        cross_reuse_failure = "paired_frame_span_exceeded"
                if cross_reuse_failure:
                    reuse_reason = cross_reuse_failure
                    cross_fixation_rejection_by_sample[int(row.get("sample_id", -1))] = cross_reuse_failure
                elif previous_pair == pair:
                    scene_points = np.asarray(state_for_sample["scene_xy"], dtype=np.float32).copy()
                    action_points = np.asarray(state_for_sample["action_xy"], dtype=np.float32).copy()
                    confidence = np.asarray(state_for_sample["confidence"], dtype=np.float32).copy()
                    scene_valid = np.isfinite(scene_points).all(axis=1)
                    action_valid = np.isfinite(action_points).all(axis=1)
                    paired_valid = scene_valid & action_valid
                    scene_points = scene_points[paired_valid]
                    action_points = action_points[paired_valid]
                    confidence = confidence[paired_valid]
                    gaze_near_controls = _gaze_near_visual_controls(
                        gaze_xy,
                        scene_points,
                        (scene_meta.width, scene_meta.height),
                        control_radius,
                    )
                    requires_hull = bool(getattr(config, "cross_fixation_requires_control_hull", False))
                    gaze_inside_cross_hull = (
                        not used_cross_fixation_propagation
                        or not requires_hull
                        or _gaze_within_visual_control_hull(gaze_xy, scene_points)
                    )
                    if gaze_near_controls and gaze_inside_cross_hull:
                        corr = _correspondences_from_keyframe_controls(
                            state_for_sample["template"], scene_points, action_points, confidence
                        )
                        transform_fit = dict(state_for_sample.get("fit") or {})
                        reuse_reason = "keyframe_seed_controls"
                        used_keyframe_controls = True
                    elif gaze_near_controls and not gaze_inside_cross_hull:
                        reuse_reason = "gaze_outside_local_hull"
                    else:
                        reuse_reason = "gaze_outside_local_support"
                else:
                    source_scene_xy = np.asarray(state_for_sample["scene_xy"], dtype=np.float32)
                    source_action_xy = np.asarray(state_for_sample["action_xy"], dtype=np.float32)
                    source_mask = (
                        np.isfinite(source_scene_xy).all(axis=1)
                        & np.isfinite(source_action_xy).all(axis=1)
                        & np.isfinite(np.asarray(state_for_sample["confidence"], dtype=np.float32))
                    )
                    skip_dense_lk = (
                        bool(getattr(config, "cross_fixation_skip_dense_lk", True))
                        and str(config.mapping_mode) == "cross_fixation_keyframe_mast3r"
                    )
                    if skip_dense_lk:
                        scene_points = source_scene_xy.copy()
                        action_points = source_action_xy.copy()
                        scene_flow_metrics = {"steps": 0}
                        action_flow_metrics = {"steps": 0}
                        paired_valid = source_mask.copy()
                    else:
                        started = time.perf_counter()
                        scene_points, scene_valid, scene_flow_metrics = _timed_call(
                            run_stats,
                            "keyframe_lk_scene_propagation",
                            _track_keyframe_view_controls,
                            scene_meta.path,
                            previous_pair[0],
                            pair[0],
                            source_scene_xy,
                            source_mask,
                            scene_meta,
                            config,
                            frame_cache,
                            frame_readers,
                            _fixation_id=int(fixation_id),
                            _timing_details={"sample_id": int(row.get("sample_id", -1)), "from_frame": previous_pair[0], "to_frame": pair[0]},
                        )
                        action_points, action_valid, action_flow_metrics = _timed_call(
                            run_stats,
                            "keyframe_lk_action_propagation",
                            _track_keyframe_view_controls,
                            action_meta.path,
                            previous_pair[1],
                            pair[1],
                            source_action_xy,
                            source_mask,
                            action_meta,
                            config,
                            frame_cache,
                            frame_readers,
                            _fixation_id=int(fixation_id),
                            _timing_details={"sample_id": int(row.get("sample_id", -1)), "from_frame": previous_pair[1], "to_frame": pair[1]},
                        )
                        _record_execution_timing(
                            run_stats,
                            "keyframe_lk_paired_propagation_total",
                            started,
                            fixation_id=int(fixation_id),
                            details={"sample_id": int(row.get("sample_id", -1))},
                        )
                        total_flow_steps += int(scene_flow_metrics.get("steps", 0)) + int(action_flow_metrics.get("steps", 0))
                        paired_valid = np.asarray(scene_valid, dtype=bool) & np.asarray(action_valid, dtype=bool)
                    minimum = max(4, int(config.keyframe_min_control_points))
                    if int(paired_valid.sum()) < minimum:
                        reuse_reason = "occlusion_or_poor_support"
                    else:
                        scene_points = np.asarray(scene_points, dtype=np.float32)[paired_valid]
                        action_points = np.asarray(action_points, dtype=np.float32)[paired_valid]
                        confidence = np.asarray(state_for_sample["confidence"], dtype=np.float32)[paired_valid]
                        if not _gaze_near_visual_controls(
                            gaze_xy,
                            scene_points,
                            (scene_meta.width, scene_meta.height),
                            control_radius,
                        ):
                            reuse_reason = "gaze_outside_local_support"
                        elif (
                            used_cross_fixation_propagation
                            and bool(getattr(config, "cross_fixation_requires_control_hull", False))
                            and not _gaze_within_visual_control_hull(
                                gaze_xy,
                                scene_points,
                            )
                        ):
                            reuse_reason = "gaze_outside_local_hull"
                        else:
                            run_stats["keyframe_validation_attempts"] = int(
                                run_stats.get("keyframe_validation_attempts", 0)
                            ) + 1
                            transform_fit = _timed_call(
                                run_stats,
                                "keyframe_cross_view_validation",
                                fit_visual_control_transform,
                                scene_points,
                                action_points,
                                confidence,
                                (scene_meta.width, scene_meta.height),
                                (action_meta.width, action_meta.height),
                                config,
                                _fixation_id=int(fixation_id),
                                _timing_details={"sample_id": int(row.get("sample_id", -1)), "source": "lk_controls"},
                            )
                            if not bool(transform_fit.get("geometry_ok", False)):
                                run_stats["keyframe_validation_failures"] = int(
                                    run_stats.get("keyframe_validation_failures", 0)
                                ) + 1
                                reuse_reason = "control_residual_or_geometry"
                            else:
                                run_stats["keyframe_validation_successes"] = int(
                                    run_stats.get("keyframe_validation_successes", 0)
                                ) + 1
                                corr = _correspondences_from_keyframe_controls(
                                    state_for_sample["template"],
                                    scene_points,
                                    action_points,
                                    confidence,
                                )
                                used_keyframe_controls = True
                                used_lk_propagation = True
                                reuse_reason = "keyframe_lk_reused"

            # A seed at this exact pair can fit its selected MASt3R controls
            # directly. For a propagated pair, always refit around this gaze.
            if used_keyframe_controls and corr is not None:
                run_stats["keyframe_local_transfer_calls"] = int(
                    run_stats.get("keyframe_local_transfer_calls", 0)
                ) + 1
                transfer = _timed_call(
                    run_stats,
                    "keyframe_gaze_local_fit",
                    transfer_gaze_local,
                    gaze_xy,
                    corr,
                    config,
                    _fixation_id=int(fixation_id),
                    _timing_details={"sample_id": int(row.get("sample_id", -1)), "source": "lk_controls"},
                )
                if transfer.valid and np.isfinite(transfer.action_xy).all():
                    state_for_sample["pair"] = pair
                    state_for_sample["scene_xy"] = np.asarray(scene_points, dtype=np.float32)
                    state_for_sample["action_xy"] = np.asarray(action_points, dtype=np.float32)
                    state_for_sample["confidence"] = np.asarray(confidence, dtype=np.float32)
                    state_for_sample["fit"] = transform_fit
                    state_for_sample["template"] = corr
                    state_for_sample["last_sample_time_sec"] = _sample_time_seconds(row)
                    state_for_sample["last_fixation_id"] = int(fixation_id)
                    control_state = state_for_sample
                    refresh_reason = "keyframe_lk_reused"
                else:
                    reuse_reason = "local_transform_failure"
                    used_keyframe_controls = False
                    transfer = None

            if not used_keyframe_controls:
                refresh_reason = reuse_reason
                state_was_available = state_for_sample is not None
                if used_cross_fixation_propagation and reuse_reason:
                    cross_fixation_rejection_by_sample[int(row.get("sample_id", -1))] = reuse_reason
                    used_cross_fixation_propagation = False
                if state_was_available and pair != tuple(int(value) for value in state_for_sample["pair"]):
                    # Tracking/QC/local-fit failure makes the old state stale;
                    # the next usable sample must establish a fresh reference.
                    control_state = None
                is_refresh = bool(state_was_available or control_state is None)
                corr, match_reason = match_pair(pair, refresh=is_refresh)
                if corr is None and match_reason == "refresh_budget_exhausted":
                    run_stats["keyframe_budget_samplewise_fallbacks"] = int(
                        run_stats.get("keyframe_budget_samplewise_fallbacks", 0)
                    ) + 1
                    if bool(getattr(config, "keyframe_budget_exact_fallback", False)):
                        corr, match_reason = match_pair(pair, refresh=False)
                    else:
                        nearest_pair = _nearest_cached_correspondence_pair(match_cache, pair)
                        if nearest_pair is not None:
                            corr = match_cache[nearest_pair][0]
                            match_reason = "refresh_budget_exhausted_nearest_keyframe"
                            budget_nearest_fallback = True
                            run_stats["keyframe_budget_nearest_fallbacks"] = int(
                                run_stats.get("keyframe_budget_nearest_fallbacks", 0)
                            ) + 1
                if corr is not None:
                    run_stats["keyframe_local_transfer_calls"] = int(
                        run_stats.get("keyframe_local_transfer_calls", 0)
                    ) + 1
                    transfer = _timed_call(
                        run_stats,
                        "keyframe_mast3r_local_transfer",
                        transfer_gaze_local,
                        gaze_xy,
                        corr,
                        config,
                        _fixation_id=int(fixation_id),
                        _timing_details={"sample_id": int(row.get("sample_id", -1)), "source": "mast3r_refresh" if is_refresh else "mast3r_initial"},
                    )
                    if not budget_nearest_fallback:
                        candidate_state, seed_reason = make_control_state(
                            pair,
                            row,
                            corr,
                            candidate,
                            seed_rank=(int(control_state["seed_rank"]) if control_state is not None else 0),
                            state_role="refresh",
                        )
                        if candidate_state is not None:
                            control_state = candidate_state
                            run_stats["keyframe_refresh_successes"] = int(
                                run_stats.get("keyframe_refresh_successes", 0)
                            ) + int(is_refresh)
                            if not is_refresh:
                                refresh_reason = "keyframe_seed"
                        else:
                            if is_refresh:
                                run_stats["keyframe_refresh_seed_failures"] = int(
                                    run_stats.get("keyframe_refresh_seed_failures", 0)
                                ) + 1
                            reason_counts[seed_reason] += 1
                            if not refresh_reason or refresh_reason == "keyframe_unavailable":
                                refresh_reason = seed_reason
                else:
                    failure_reason = match_reason
                    if is_refresh:
                        run_stats["keyframe_refresh_failures"] = int(
                            run_stats.get("keyframe_refresh_failures", 0)
                        ) + 1
                if transfer is None:
                    failure_reason = failure_reason or (match_reason if corr is None else "local_transform_unavailable")

        if transfer is not None and np.isfinite(transfer.action_xy).all():
            action_xy[index] = np.asarray(transfer.action_xy, dtype=np.float32)
            candidate_available = True
            frame_quality_ok = bool(candidate is not None and candidate.pair_quality_ok)
            evidence = bool(transfer.valid and frame_quality_ok and not budget_nearest_fallback)
            transform_state = control_state if used_keyframe_controls else None
            accepted_cross_fixation_reuse = bool(
                transform_state is not None
                and transform_state.get("cross_fixation_reused", False)
                and int(transform_state.get("origin_fixation_id", fixation_id)) != int(fixation_id)
            )
            mapping_source = (
                f"CROSS_FIXATION_LK_{transfer.method.upper()}"
                if accepted_cross_fixation_reuse
                else f"KEYFRAME_LK_{transfer.method.upper()}"
                if used_keyframe_controls
                else f"KEYFRAME_MAST3R_{transfer.method.upper()}"
            )
            mapping_status = "MAPPED" if evidence else "MANUAL_REVIEW_REQUIRED"
            mapping_reason = (
                "refresh_budget_exhausted_nearest_keyframe" if budget_nearest_fallback else
                "cross_fixation_lk_local_transform"
                if evidence and accepted_cross_fixation_reuse
                else
                "keyframe_lk_local_transform"
                if evidence and used_keyframe_controls
                else "keyframe_mast3r_local_transform"
                if evidence
                else "below_local_transform_confidence"
                if not transfer.valid
                else "frame_or_motion_quality_gate"
            )
            state_sources[index] = mapping_source
            state_status[index] = mapping_status
            direct_mask[index] = not used_keyframe_controls
            result.update(
                {
                    "action_gaze_x": float(action_xy[index, 0]),
                    "action_gaze_y": float(action_xy[index, 1]),
                    "action_gaze_x_raw": float(action_xy[index, 0]),
                    "action_gaze_y_raw": float(action_xy[index, 1]),
                    "transfer_source": (
                        "optical_flow_controls"
                        if accepted_cross_fixation_reuse
                        else
                        "optical_flow_controls"
                        if used_lk_propagation
                        else "keyframe_controls"
                        if used_keyframe_controls
                        else "mast3r"
                    ),
                    "mapping_source": mapping_source,
                    "mapping_status": mapping_status,
                    "mapping_reason": mapping_reason,
                    "confidence_level": "HIGH" if evidence else "VERY_LOW",
                    "mapping_confidence": _bounded_confidence(transfer.match_confidence),
                    "manual_review_required": not evidence,
                    "evidence_backed": evidence,
                    "candidate_available": candidate_available,
                    "mapping_method": f"keyframe_mast3r_{transfer.method}",
                    "tracking_quality": "accepted" if evidence else "low_confidence",
                    "track_confidence": _bounded_confidence(transfer.match_confidence) if used_keyframe_controls else float("nan"),
                    "match_confidence": safe_float(transfer.match_confidence),
                    "local_match_count": int(transfer.local_match_count),
                    "local_inlier_count": int(transfer.local_inlier_count),
                    "local_residual_norm": safe_float(transfer.local_residual_norm),
                    "nearest_match_distance": safe_float(transfer.nearest_match_distance),
                    "local_match_radius_used": safe_float(transfer.local_match_radius_used),
                    "valid": evidence and bool(row.get("gaze_valid", False)),
                }
            )
            result.update(
                {
                    "mapping_transform_source": (
                        "cross_fixation_lk_controls"
                        if accepted_cross_fixation_reuse
                        else
                        "keyframe_lk_controls"
                        if used_lk_propagation
                        else "mast3r_keyframe_controls"
                        if used_keyframe_controls
                        else "mast3r_keyframe"
                    ),
                    "mapping_transform_model": str(transfer.transform_model or transfer.method),
                    "mapping_transform_refresh_reason": refresh_reason,
                    "mapping_transform_reused": bool(used_keyframe_controls),
                    "mapping_transform_id": (
                        str(transform_state["transform_id"])
                        if transform_state is not None
                        else f"fixation:{int(fixation_id)}:sample:{int(row.get('sample_id', -1))}"
                    ),
                    "mapping_transform_support_count": int(
                        transform_fit.get("support_count", transfer.local_match_count)
                    ),
                    "mapping_transform_inlier_count": int(
                        transform_fit.get("inlier_count", transfer.local_inlier_count)
                    ),
                    "mapping_transform_residual_norm": safe_float(
                        transform_fit.get("residual_norm", transfer.local_residual_norm)
                    ),
                    "mapping_transform_inlier_ratio": safe_float(transform_fit.get("inlier_ratio")),
                    "mapping_transform_held_out_residual_norm": safe_float(
                        transform_fit.get("held_out_residual_norm")
                    ),
                    "mapping_transform_track_step_px": float(
                        max(
                            float(scene_flow_metrics.get("max_step_px", 0.0)),
                            float(action_flow_metrics.get("max_step_px", 0.0)),
                        )
                    ) if used_lk_propagation else float("nan"),
                    "mapping_transform_track_direction": (
                        "cross_fixation_paired_lk_forward_backward"
                        if accepted_cross_fixation_reuse
                        else
                        "paired_lk_forward_backward"
                        if used_lk_propagation
                        else "keyframe_controls"
                        if used_keyframe_controls
                        else "keyframe"
                    ),
                    "mapping_transform_failure_reason": "" if evidence else (failure_reason or mapping_reason),
                    **(
                        {
                            "mapping_transform_cross_fixation_reused": True,
                            "mapping_transform_origin_fixation_id": int(transform_state["origin_fixation_id"]),
                            "mapping_transform_origin_seed_sample_id": int(transform_state["origin_sample_id"]),
                            "mapping_transform_origin_scene_frame": int(transform_state["origin_scene_frame"]),
                            "mapping_transform_origin_action_frame": int(transform_state["origin_action_frame"]),
                            "mapping_transform_origin_time_sec": float(transform_state["origin_time_sec"]),
                            "mapping_transform_reuse_age_sec": max(
                                0.0,
                                _sample_time_seconds(row) - float(transform_state["origin_time_sec"]),
                            ),
                            "mapping_transform_cross_fixation_source_fixation_id": int(
                                transform_state.get("cross_fixation_source_fixation_id", transform_state["origin_fixation_id"])
                            ),
                        }
                        if accepted_cross_fixation_reuse
                        else {"mapping_transform_cross_fixation_reused": False}
                    ),
                }
            )
        else:
            mapping_reason = failure_reason or "keyframe_transform_unavailable"
            result.update(
                {
                    "mapping_source": "UNMAPPED",
                    "mapping_status": "UNMAPPED",
                    "mapping_reason": mapping_reason,
                    "confidence_level": "UNAVAILABLE",
                    "mapping_confidence": 0.0,
                    "manual_review_required": False,
                    "evidence_backed": False,
                    "candidate_available": False,
                    "mapping_method": "keyframe_mast3r_unmapped",
                    "tracking_quality": "rejected",
                    "valid": False,
                    "mapping_transform_source": "unavailable",
                    "mapping_transform_model": "",
                    "mapping_transform_refresh_reason": refresh_reason,
                    "mapping_transform_reused": False,
                    "mapping_transform_failure_reason": mapping_reason,
                }
            )
            state_sources[index] = "UNMAPPED"
            state_status[index] = "UNMAPPED"
            run_stats["samplewise_unmapped_samples"] = int(run_stats.get("samplewise_unmapped_samples", 0)) + 1
        result["mapping_mode"] = str(config.mapping_mode)
        if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r":
            result.setdefault("mapping_transform_cross_fixation_reused", False)
            result["mapping_transform_cross_fixation_rejection_reason"] = cross_fixation_rejection_by_sample.get(
                int(row.get("sample_id", -1)), ""
            )
        reason_counts[str(refresh_reason)] += 1
        # Preserve the latest accepted paired-view control state as additive
        # provenance for a later, separate post-fixation stage.  This capture
        # only copies values already accepted by the existing mapper; it does
        # not fit, propagate, or otherwise change the fixation mapping path.
        if (
            str(config.mapping_mode) == "keyframe_mast3r"
            and transfer is not None
            and np.isfinite(np.asarray(transfer.action_xy, dtype=np.float32)).all()
            and control_state is not None
            and tuple(int(value) for value in control_state.get("pair", ())) == pair
            and int(control_state.get("origin_fixation_id", fixation_id)) == int(fixation_id)
        ):
            scene_controls = np.asarray(control_state.get("scene_xy", []), dtype=np.float64).reshape(-1, 2)
            action_controls = np.asarray(control_state.get("action_xy", []), dtype=np.float64).reshape(-1, 2)
            control_confidence = np.asarray(control_state.get("confidence", []), dtype=np.float64).reshape(-1)
            paired_finite = (
                np.isfinite(scene_controls).all(axis=1)
                & np.isfinite(action_controls).all(axis=1)
                & np.isfinite(control_confidence)
            )
            if int(paired_finite.sum()) >= 4:
                source_time_sec = _sample_time_seconds(row)
                postfixation_control_snapshot = {
                    "schema_version": 1,
                    "fixation_id": int(fixation_id),
                    "source_sample_id": int(row.get("sample_id", -1)),
                    "source_scene_frame": int(pair[0]),
                    "source_action_frame": int(pair[1]),
                    "source_time_sec": source_time_sec,
                    "fixation_last_sample_time_sec": float(fixation_end_time_sec),
                    "sample_tail_age_sec": max(0.0, float(fixation_end_time_sec - source_time_sec))
                    if math.isfinite(fixation_end_time_sec) and math.isfinite(source_time_sec)
                    else None,
                    "control_state_transform_id": str(control_state.get("transform_id") or ""),
                    "seed_sample_id": int(control_state.get("seed_sample_id", -1)),
                    "scene_xy": scene_controls[paired_finite].tolist(),
                    "action_xy": action_controls[paired_finite].tolist(),
                    "confidence": control_confidence[paired_finite].tolist(),
                    "control_count": int(paired_finite.sum()),
                    "source_mapping_status": str(result.get("mapping_status") or ""),
                }
        if used_keyframe_controls and bool(result.get("candidate_available", False)):
            run_stats["keyframe_reused_samples"] = int(run_stats.get("keyframe_reused_samples", 0)) + 1
            if used_lk_propagation:
                run_stats["keyframe_flow_reuse_samples"] = int(
                    run_stats.get("keyframe_flow_reuse_samples", 0)
                ) + 1
            if accepted_cross_fixation_reuse:
                run_stats["cross_fixation_reused_samples"] = int(
                    run_stats.get("cross_fixation_reused_samples", 0)
                ) + 1
        elif bool(result.get("candidate_available", False)):
            run_stats["keyframe_direct_samples"] = int(run_stats.get("keyframe_direct_samples", 0)) + 1

    run_stats["keyframe_lk_frame_steps"] = int(run_stats.get("keyframe_lk_frame_steps", 0)) + total_flow_steps
    run_stats["samplewise_samples"] = int(run_stats.get("samplewise_samples", 0)) + len(results)
    run_stats.setdefault("keyframe_refresh_reason_counts", Counter()).update(reason_counts)
    if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r":
        if cross_fixation_cache is not None:
            if control_state is not None:
                control_state["last_fixation_id"] = int(fixation_id)
                cross_fixation_cache.append(control_state)
                keep = max(int(config.cross_fixation_cache_size), 1)
                del cross_fixation_cache[:-keep]
            elif not getattr(config, "cross_fixation_adaptive_motion_reuse", True):
                cross_fixation_cache.clear()
            run_stats["cross_fixation_cache_entries"] = len(cross_fixation_cache)
        run_stats.setdefault("cross_fixation_rejection_counts", Counter()).update(cross_rejection_counts)
    if len(results) and bool(np.asarray([row.get("valid", False) for row in results], dtype=bool).all()):
        fixation_status = "FULLY_MAPPED"
    elif any(bool(row.get("candidate_available", False)) for row in results):
        fixation_status = "PARTIALLY_MAPPED_LOW_CONFIDENCE"
    else:
        fixation_status = "UNMAPPED"
    state = FixationMappingState(
        fixation_id=int(fixation_id),
        sample_indices=segment.sample_indices,
        anchor_indices=[],
        action_xy=action_xy,
        direct_mask=direct_mask,
        forward_mask=np.zeros(len(results), dtype=bool),
        backward_mask=np.zeros(len(results), dtype=bool),
        repaired_mask=np.zeros(len(results), dtype=bool),
        mapping_source=[str(value) for value in state_sources],
        mapping_status=[str(value) for value in state_status],
        coverage=float(np.mean([bool(row.get("valid", False)) for row in results])) if results else 0.0,
        status=fixation_status,
    )
    summary = fixation_mapping_summary_row(results, state, len(candidates), 0, None)
    summary.update(
        {
            "mapping_mode": str(config.mapping_mode),
            "keyframe_mast3r_match_calls": int(
                run_stats.get("keyframe_mast3r_match_attempts", 0) - match_attempts_before
            ),
            "keyframe_reused_samples": int(
                sum(bool(row.get("mapping_transform_reused", False)) for row in results)
            ),
            "keyframe_refresh_attempts": int(refresh_attempts),
            "keyframe_lk_frame_steps": int(total_flow_steps),
            "keyframe_refresh_reason_counts": json.dumps(dict(sorted(reason_counts.items())), ensure_ascii=False),
            "keyframe_seed_sample_id": int(control_state["seed_sample_id"]) if control_state is not None else None,
            "keyframe_seed_candidate_rank": int(control_state["seed_rank"]) if control_state is not None else None,
            "keyframe_seed_anchor_score": float(control_state["seed_anchor_score"]) if control_state is not None else float("nan"),
        }
    )
    if postfixation_control_snapshot is not None:
        summary["_postfixation_visual_controls"] = postfixation_control_snapshot
    if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r":
        origin_state = control_state or {}
        summary.update(
            {
                "cross_fixation_seeded": bool(cross_fixation_seeded),
                "cross_fixation_reused_samples": int(
                    sum(bool(row.get("mapping_transform_cross_fixation_reused", False)) for row in results)
                ),
                "cross_fixation_seed_rejections": json.dumps(
                    dict(sorted(cross_rejection_counts.items())), ensure_ascii=False
                ),
                "cross_fixation_seed_sample_id": (
                    int(origin_state["seed_sample_id"])
                    if cross_fixation_seeded and origin_state.get("seed_sample_id") is not None
                    else None
                ),
                "cross_fixation_origin_fixation_id": origin_state.get("origin_fixation_id"),
                "cross_fixation_origin_sample_id": origin_state.get("origin_sample_id"),
                "cross_fixation_origin_scene_frame": origin_state.get("origin_scene_frame"),
                "cross_fixation_origin_action_frame": origin_state.get("origin_action_frame"),
                "cross_fixation_origin_time_sec": origin_state.get("origin_time_sec"),
                "cross_fixation_max_age_sec": float(config.cross_fixation_max_age_sec),
                "cross_fixation_max_propagations_per_fixation": int(
                    config.cross_fixation_max_propagations_per_fixation
                ),
                "cross_fixation_requires_control_hull": bool(getattr(config, "cross_fixation_requires_control_hull", False)),
                "cross_fixation_consecutive_reuses": int(origin_state.get("consecutive_reuse_count", 0)),
                "cross_fixation_large_motion_detected": bool(has_large_motion),
                "cross_fixation_propagation_attempts": int(
                    cross_fixation_propagation_attempts
                ),
            }
        )
    if view_prefetcher is not None:
        view_prefetcher.close()
    return results, summary, anchor_id
