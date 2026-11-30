"""Global-keyframe fixation mapper."""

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
    _bump_stat,
    _timed_call,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    _apply_candidate_quality,
    _bounded_confidence,
    base_result,
)
from headgaze_v01.application.gaze_transfer.frame_quality import scan_fixation_frame_quality
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.geometry import (
    _sample_time_seconds,
    transfer_gaze_local,
)
from headgaze_v01.application.gaze_transfer.keyframes import (
    _correspondences_from_keyframe_controls,
    _global_keyframe_bank,
    _global_keyframe_motion_trigger,
    _global_keyframe_postfixation_snapshot,
)
from headgaze_v01.application.gaze_transfer.logging_io import (
    CsvLogger,
    fixation_mapping_summary_row,
)
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    CorrespondenceSet,
    FixationMappingState,
    FixationSegment,
    FrameQuality,
    HeadMotionMetrics,
    LocalTransfer,
    VideoMeta,
)


def map_fixation_global_keyframe(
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
    cross_fixation_cache: Optional[list[Any]] = None,
    prefetch_executor: Optional[ThreadPoolExecutor] = None,
    imu_intervals: Optional[list[tuple[float, float, float]]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Map samples through the run-level, time-driven keyframe bank.

    Same contract as ``map_fixation_keyframe_mast3r``: a fresh MASt3R keyframe
    is requested only when the latest keyframe is older than the refresh
    interval and the token bucket allows it. Other samples reuse the latest
    keyframe through a direct paired LK jump, a local gaze fit, and the same
    result vocabulary. The MASt3R CPU view prefetcher is not used here.
    """
    del prefetch_executor  # The global bank does not use the per-fixation view prefetcher.
    ordered = group.sort_values("timestamp")
    segment = FixationSegment.from_group(fixation_id, ordered)
    results = [base_result(row) for _, row in ordered.iterrows()]
    candidates = _timed_call(
        run_stats,
        "fixation_quality_scan_global_keyframe",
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

    bank = _global_keyframe_bank(cross_fixation_cache if cross_fixation_cache is not None else [], config, run_stats)
    max_side = int(config.keyframe_flow_max_side)
    max_age = max(float(config.global_keyframe_max_age_sec), 0.0)
    match_cache: dict[tuple[int, int], Optional[CorrespondenceSet]] = {}
    attempts_before = int(run_stats.get("keyframe_mast3r_match_attempts", 0))
    keyframe_requests = 0
    lk_track_calls = 0
    motion_detected = False
    accepted_cross_origin: Optional[dict[str, Any]] = None
    reason_counts: Counter[str] = Counter()
    action_xy = np.full((len(results), 2), np.nan, dtype=np.float32)
    direct_mask = np.zeros(len(results), dtype=bool)
    state_sources = np.full(len(results), "UNMAPPED", dtype=object)
    state_status = np.full(len(results), "UNMAPPED", dtype=object)
    # Paired control points used by the latest fit; the last mapped sample's
    # controls become this fixation's post-fixation snapshot.
    last_fit_controls: Optional[tuple[np.ndarray, np.ndarray, np.ndarray]] = None
    last_snapshot_source: Optional[dict[str, Any]] = None

    def call_mast3r(pair: tuple[int, int], video_time_sec: float) -> Optional[CorrespondenceSet]:
        scene_bgr = _cached_frame(scene_meta.path, pair[0], frame_cache, frame_readers)
        action_bgr = _cached_frame(action_meta.path, pair[1], frame_cache, frame_readers)
        if scene_bgr is None or action_bgr is None:
            return None
        bank.spend()
        _bump_stat(run_stats, "keyframe_mast3r_match_attempts")
        _bump_stat(run_stats, "samplewise_match_attempts")
        started = time.perf_counter()
        corr: Optional[CorrespondenceSet] = None
        try:
            corr = _timed_call(
                run_stats,
                "mast3r_global_keyframe",
                mast3r.match,
                scene_bgr,
                action_bgr,
                timing_sink=run_stats,
                timing_context={
                    "fixation_id": int(fixation_id),
                    "mapping_mode": str(config.mapping_mode),
                    "scene_frame": int(pair[0]),
                    "action_frame": int(pair[1]),
                },
                _fixation_id=int(fixation_id),
                _timing_details={"frame_pair": f"{pair[0]}:{pair[1]}", "global_keyframe": True},
            )
        except Exception as exc:
            corr = None
            logger.error(
                "mast3r_global_keyframe",
                f"Global keyframe MASt3R match failed: {type(exc).__name__}: {exc}",
                fixation_id=int(fixation_id),
                scene_frame=int(pair[0]),
                action_frame=int(pair[1]),
            )
        bank.record_mast3r_call(time.perf_counter() - started, video_time_sec)
        if corr is None or not len(corr.scene_xy):
            _bump_stat(run_stats, "keyframe_mast3r_match_failures")
            _bump_stat(run_stats, "samplewise_match_failures")
            return None
        _bump_stat(run_stats, "keyframe_mast3r_match_successes")
        _bump_stat(run_stats, "samplewise_match_successes")
        run_stats.setdefault("correspondence_counts", []).append(int(len(corr.scene_xy)))
        return corr

    def new_keyframe(pair: tuple[int, int], video_time_sec: float, sample_id: int) -> Optional[dict[str, Any]]:
        """Request MASt3R at ``pair`` and store the result as a keyframe."""
        nonlocal keyframe_requests
        if pair not in match_cache:
            if not bank.can_spend():
                _bump_stat(run_stats, "global_keyframe_budget_deferrals")
                return None
            keyframe_requests += 1
            match_cache[pair] = call_mast3r(pair, video_time_sec)
        corr = match_cache[pair]
        if corr is None:
            return None
        scene_gray = bank.gray(scene_meta.path, pair[0], frame_cache, frame_readers, max_side)
        action_gray = bank.gray(action_meta.path, pair[1], frame_cache, frame_readers, max_side)
        return bank.add_keyframe(
            pair,
            video_time_sec,
            corr,
            int(fixation_id),
            sample_id,
            source_grays={str(scene_meta.path): scene_gray, str(action_meta.path): action_gray},
        )

    def fit_keyframe(
        keyframe: dict[str, Any],
        pair: tuple[int, int],
        gaze_xy: np.ndarray,
        sample_id: int,
    ) -> Optional[LocalTransfer]:
        """Track keyframe controls to ``pair`` and fit the gaze locally; None when support is insufficient."""
        nonlocal lk_track_calls, last_fit_controls
        cache_key = (int(keyframe["id"]), int(pair[0]), int(pair[1]))
        tracked = bank.cached_track(cache_key)
        if tracked is None:
            lk_track_calls += 1
            scene_pts, scene_ok = _timed_call(
                run_stats,
                "global_keyframe_lk_scene",
                bank.track,
                keyframe,
                scene_meta.path,
                int(keyframe["pair"][0]),
                int(pair[0]),
                keyframe["scene_xy"],
                scene_meta,
                config,
                frame_cache,
                frame_readers,
                _fixation_id=int(fixation_id),
            )
            action_pts, action_ok = _timed_call(
                run_stats,
                "global_keyframe_lk_action",
                bank.track,
                keyframe,
                action_meta.path,
                int(keyframe["pair"][1]),
                int(pair[1]),
                keyframe["action_xy"],
                action_meta,
                config,
                frame_cache,
                frame_readers,
                _fixation_id=int(fixation_id),
            )
            tracked = (scene_pts, scene_ok, action_pts, action_ok)
            bank.store_track(cache_key, tracked)
        scene_pts, scene_ok, action_pts, action_ok = tracked
        paired = np.asarray(scene_ok, dtype=bool) & np.asarray(action_ok, dtype=bool)
        if int(paired.sum()) < max(4, int(config.keyframe_min_control_points)):
            return None
        paired_scene = np.asarray(scene_pts, dtype=np.float32)[paired]
        paired_action = np.asarray(action_pts, dtype=np.float32)[paired]
        paired_confidence = np.asarray(keyframe["confidence"], dtype=np.float32)[paired]
        last_fit_controls = (paired_scene, paired_action, paired_confidence)
        corr_t = _correspondences_from_keyframe_controls(
            keyframe["corr"],
            paired_scene,
            paired_action,
            paired_confidence,
        )
        return _timed_call(
            run_stats,
            "global_keyframe_gaze_local_fit",
            transfer_gaze_local,
            gaze_xy,
            corr_t,
            config,
            _fixation_id=int(fixation_id),
            _timing_details={"sample_id": int(sample_id), "source": "global_keyframe"},
        )

    for index, ((_, row), result) in enumerate(zip(ordered.iterrows(), results)):
        pair = (int(row["scene_frame"]), int(row["action_frame"]))
        sample_id = int(row.get("sample_id", -1))
        candidate = candidate_by_pair.get(pair)
        gaze_xy = np.asarray([safe_float(row.get("gaze_x")), safe_float(row.get("gaze_y"))], dtype=np.float32)
        valid_input = bool(row.get("valid_input", row.get("gaze_valid", False))) and np.isfinite(gaze_xy).all()
        time_sec = _sample_time_seconds(row)
        time_ok = math.isfinite(time_sec)
        if time_ok:
            bank.observe(time_sec)

        if time_ok and candidate is not None and _global_keyframe_motion_trigger(
            candidate, config, imu_intervals, time_sec
        ):
            bank.invalidate_before(time_sec)
            _bump_stat(run_stats, "global_keyframe_motion_invalidations")
            motion_detected = True

        keyframe: Optional[dict[str, Any]] = None
        age = math.inf
        if time_ok:
            keyframe = bank.best_keyframe(time_sec)
            if keyframe is not None:
                age = time_sec - float(keyframe["time_sec"])
            if keyframe is None or age > bank.refresh_interval_sec():
                refreshed = new_keyframe(pair, time_sec, sample_id)
                if refreshed is not None:
                    keyframe, age = refreshed, 0.0

        transfer: Optional[LocalTransfer] = None
        failure_reason = ""
        refresh_reason = "keyframe_unavailable"
        if not valid_input:
            failure_reason = "invalid_gaze_sample"
            refresh_reason = "invalid_gaze"
        elif not (0 <= pair[0] < scene_meta.frame_count and 0 <= pair[1] < action_meta.frame_count):
            failure_reason = "frame_out_of_range"
            refresh_reason = "geometry_error"
        elif keyframe is None:
            failure_reason = "global_keyframe_unavailable"
        else:
            transfer = fit_keyframe(keyframe, pair, gaze_xy, sample_id)
            if (transfer is None or not transfer.valid) and age > 0.0 and pair not in match_cache and bank.can_spend():
                refreshed = new_keyframe(pair, time_sec, sample_id)
                if refreshed is not None:
                    _bump_stat(run_stats, "global_keyframe_failure_refreshes")
                    keyframe, age = refreshed, 0.0
                    transfer = fit_keyframe(keyframe, pair, gaze_xy, sample_id)
            if transfer is None:
                failure_reason = "global_keyframe_poor_tracked_support"

        mapped = transfer is not None and bool(np.isfinite(transfer.action_xy).all())
        if mapped:
            assert transfer is not None and keyframe is not None
            action_xy[index] = np.asarray(transfer.action_xy, dtype=np.float32)
            exact_pair = bool(tuple(keyframe["pair"]) == pair and age == 0.0)
            same_fixation = int(keyframe["fixation_id"]) == int(fixation_id)
            used_keyframe_controls = not exact_pair
            used_lk_propagation = not exact_pair
            accepted_cross_fixation_reuse = bool(not exact_pair and not same_fixation)
            frame_quality_ok = bool(candidate is not None and candidate.pair_quality_ok)
            stale = bool(age > max_age)
            evidence = bool(transfer.valid and frame_quality_ok and not stale)
            method = transfer.method.upper()
            mapping_source = (
                f"CROSS_FIXATION_LK_{method}"
                if accepted_cross_fixation_reuse
                else f"KEYFRAME_LK_{method}"
                if used_keyframe_controls
                else f"KEYFRAME_MAST3R_{method}"
            )
            mapping_status = "MAPPED" if evidence else "MANUAL_REVIEW_REQUIRED"
            mapping_reason = (
                "global_keyframe_stale_budget_exhausted"
                if stale
                else "cross_fixation_lk_local_transform"
                if evidence and accepted_cross_fixation_reuse
                else "keyframe_lk_local_transform"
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
            refresh_reason = "global_keyframe_new" if exact_pair else "global_keyframe_reused"
            origin = {
                "origin_fixation_id": int(keyframe["fixation_id"]),
                "seed_sample_id": int(keyframe["sample_id"]),
                "origin_scene_frame": int(keyframe["pair"][0]),
                "origin_action_frame": int(keyframe["pair"][1]),
                "origin_time_sec": float(keyframe["time_sec"]),
            }
            result.update(
                {
                    "action_gaze_x": float(action_xy[index, 0]),
                    "action_gaze_y": float(action_xy[index, 1]),
                    "action_gaze_x_raw": float(action_xy[index, 0]),
                    "action_gaze_y_raw": float(action_xy[index, 1]),
                    "transfer_source": (
                        "optical_flow_controls"
                        if accepted_cross_fixation_reuse
                        else "optical_flow_controls"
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
                    "candidate_available": True,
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
                    "mapping_transform_source": (
                        "cross_fixation_lk_controls"
                        if accepted_cross_fixation_reuse
                        else "keyframe_lk_controls"
                        if used_lk_propagation
                        else "mast3r_keyframe_controls"
                        if used_keyframe_controls
                        else "mast3r_keyframe"
                    ),
                    "mapping_transform_model": str(transfer.transform_model or transfer.method),
                    "mapping_transform_refresh_reason": refresh_reason,
                    "mapping_transform_reused": bool(used_keyframe_controls),
                    "mapping_transform_id": (
                        f"global_keyframe:{int(keyframe['id'])}:fixation:{int(keyframe['fixation_id'])}"
                        f":sample:{int(keyframe['sample_id'])}"
                    ),
                    "mapping_transform_support_count": int(transfer.local_match_count),
                    "mapping_transform_inlier_count": int(transfer.local_inlier_count),
                    "mapping_transform_residual_norm": safe_float(transfer.local_residual_norm),
                    "mapping_transform_inlier_ratio": float("nan"),
                    "mapping_transform_held_out_residual_norm": float("nan"),
                    "mapping_transform_track_step_px": float("nan"),
                    "mapping_transform_track_direction": (
                        "cross_fixation_paired_lk_forward_backward"
                        if accepted_cross_fixation_reuse
                        else "paired_lk_forward_backward"
                        if used_lk_propagation
                        else "keyframe_controls"
                        if used_keyframe_controls
                        else "keyframe"
                    ),
                    "mapping_transform_failure_reason": "" if evidence else (failure_reason or mapping_reason),
                    "mapping_transform_global_keyframe_age_sec": float(age),
                    "mapping_transform_cross_fixation_reused": bool(accepted_cross_fixation_reuse),
                    "mapping_transform_cross_fixation_rejection_reason": "",
                    **(
                        {
                            "mapping_transform_origin_fixation_id": origin["origin_fixation_id"],
                            "mapping_transform_origin_seed_sample_id": origin["seed_sample_id"],
                            "mapping_transform_origin_scene_frame": origin["origin_scene_frame"],
                            "mapping_transform_origin_action_frame": origin["origin_action_frame"],
                            "mapping_transform_origin_time_sec": origin["origin_time_sec"],
                            "mapping_transform_reuse_age_sec": float(age),
                            "mapping_transform_cross_fixation_source_fixation_id": origin["origin_fixation_id"],
                        }
                        if accepted_cross_fixation_reuse
                        else {}
                    ),
                }
            )
            if accepted_cross_fixation_reuse:
                accepted_cross_origin = origin
            if last_fit_controls is not None:
                last_snapshot_source = {
                    "controls": last_fit_controls,
                    "sample_id": sample_id,
                    "pair": pair,
                    "time_sec": time_sec,
                    "transform_id": str(result.get("mapping_transform_id") or ""),
                    "seed_sample_id": int(keyframe["sample_id"]),
                    "mapping_status": mapping_status,
                }
            if used_keyframe_controls:
                _bump_stat(run_stats, "keyframe_reused_samples")
                if used_lk_propagation:
                    _bump_stat(run_stats, "keyframe_flow_reuse_samples")
                if accepted_cross_fixation_reuse:
                    _bump_stat(run_stats, "cross_fixation_reused_samples")
            else:
                _bump_stat(run_stats, "keyframe_direct_samples")
        else:
            if transfer is not None:
                failure_reason = failure_reason or "local_transform_unavailable"
            mapping_reason = failure_reason or "global_keyframe_transform_unavailable"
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
                    "mapping_transform_global_keyframe_age_sec": float(age) if math.isfinite(age) else float("nan"),
                }
            )
            state_sources[index] = "UNMAPPED"
            state_status[index] = "UNMAPPED"
            _bump_stat(run_stats, "samplewise_unmapped_samples")
        result["mapping_mode"] = str(config.mapping_mode)
        result.setdefault("mapping_transform_cross_fixation_reused", False)
        result["mapping_transform_cross_fixation_rejection_reason"] = ""
        reason_counts[str(refresh_reason)] += 1

    run_stats["samplewise_samples"] = int(run_stats.get("samplewise_samples", 0)) + len(results)
    run_stats.setdefault("keyframe_refresh_reason_counts", Counter()).update(reason_counts)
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
    snapshot = _global_keyframe_postfixation_snapshot(
        int(fixation_id), last_snapshot_source, ordered
    )
    if snapshot is not None:
        summary["_postfixation_visual_controls"] = snapshot
    origin = accepted_cross_origin or {}
    summary.update(
        {
            "mapping_mode": str(config.mapping_mode),
            "keyframe_mast3r_match_calls": int(run_stats.get("keyframe_mast3r_match_attempts", 0) - attempts_before),
            "keyframe_reused_samples": int(sum(bool(row.get("mapping_transform_reused", False)) for row in results)),
            "keyframe_refresh_attempts": int(keyframe_requests),
            "keyframe_lk_frame_steps": int(lk_track_calls),
            "keyframe_refresh_reason_counts": json.dumps(dict(sorted(reason_counts.items())), ensure_ascii=False),
            "keyframe_seed_sample_id": None,
            "keyframe_seed_candidate_rank": None,
            "keyframe_seed_anchor_score": float("nan"),
            "cross_fixation_seeded": bool(accepted_cross_origin is not None),
            "cross_fixation_reused_samples": int(
                sum(bool(row.get("mapping_transform_cross_fixation_reused", False)) for row in results)
            ),
            "cross_fixation_seed_rejections": json.dumps({}, ensure_ascii=False),
            "cross_fixation_seed_sample_id": origin.get("seed_sample_id"),
            "cross_fixation_origin_fixation_id": origin.get("origin_fixation_id"),
            "cross_fixation_origin_sample_id": origin.get("seed_sample_id"),
            "cross_fixation_origin_scene_frame": origin.get("origin_scene_frame"),
            "cross_fixation_origin_action_frame": origin.get("origin_action_frame"),
            "cross_fixation_origin_time_sec": origin.get("origin_time_sec"),
            "cross_fixation_max_age_sec": float(config.cross_fixation_max_age_sec),
            "cross_fixation_max_propagations_per_fixation": int(config.cross_fixation_max_propagations_per_fixation),
            "cross_fixation_requires_control_hull": bool(getattr(config, "cross_fixation_requires_control_hull", False)),
            "cross_fixation_consecutive_reuses": 0,
            "cross_fixation_large_motion_detected": bool(motion_detected),
            "cross_fixation_propagation_attempts": 0,
            "global_keyframe_interval_sec": float(bank.refresh_interval_sec()),
            "global_keyframe_bank_size": int(len(bank.keyframes)),
        }
    )
    return results, summary, anchor_id
