"""Samplewise fixation mapper."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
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
    _timed_call,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    _apply_candidate_quality,
    _bounded_confidence,
    _samplewise_transform_window,
    base_result,
    cotracker_required_for_mode,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_global import (
    map_fixation_global_keyframe,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_keyframe import (
    map_fixation_keyframe_mast3r,
)
from headgaze_v01.application.gaze_transfer.frame_quality import scan_fixation_frame_quality
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.geometry import (
    _gaze_near_visual_controls,
    apply_normalized_transform_to_samples,
    transfer_gaze_local,
)
from headgaze_v01.application.gaze_transfer.logging_io import (
    CsvLogger,
    fixation_mapping_summary_row,
)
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
    merge_visual_control_track_frame,
    rank_visual_control_seed_candidates,
    select_visual_control_pairs,
)


def map_fixation_samplewise(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: CorrespondenceMatcher,
    cotracker: PointTracker,
    logger: CsvLogger,
    run_stats: dict[str, Any],
    correspondence_cache: dict[tuple[int, int], CorrespondenceSet],
    quality_cache: dict[tuple[str, int], FrameQuality],
    motion_cache: dict[tuple[str, int], HeadMotionMetrics],
    frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
    anchor_id: int,
    frame_readers: Optional[dict[str, VideoFrameReader]] = None,
    prefetch_executor: Optional[ThreadPoolExecutor] = None,
    cross_fixation_cache: Optional[list[dict[str, Any]]] = None,
    imu_intervals: Optional[list[tuple[float, float, float]]] = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Map each actual gaze sample using its own paired frame geometry.

    MASt3R correspondences are cached only for exact frame pairs inside this
    fixation. Every sample then fits/applies local support at its own gaze
    coordinate. The optional CoTracker mode carries local visual controls,
    never a gaze-point trajectory, and reinitializes after motion, support,
    visibility, or transform-quality failures.
    """
    if (
        str(config.mapping_mode) == "cross_fixation_keyframe_mast3r"
        and bool(getattr(config, "global_keyframe_enabled", False))
        and cross_fixation_cache is not None
    ):
        return map_fixation_global_keyframe(
            fixation_id,
            group,
            scene_meta,
            action_meta,
            config,
            mast3r,
            logger,
            run_stats,
            quality_cache,
            motion_cache,
            frame_cache,
            anchor_id,
            frame_readers=frame_readers,
            cross_fixation_cache=cross_fixation_cache,
            prefetch_executor=prefetch_executor,
            imu_intervals=imu_intervals,
        )
    if str(config.mapping_mode) in {"keyframe_mast3r", "cross_fixation_keyframe_mast3r"}:
        return map_fixation_keyframe_mast3r(
            fixation_id,
            group,
            scene_meta,
            action_meta,
            config,
            mast3r,
            logger,
            run_stats,
            quality_cache,
            motion_cache,
            frame_cache,
            anchor_id,
            frame_readers=frame_readers,
            prefetch_executor=prefetch_executor,
            cross_fixation_cache=(
                cross_fixation_cache
                if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r"
                else None
            ),
            imu_intervals=imu_intervals,
        )
    del correspondence_cache, prefetch_executor
    ordered = group.sort_values("timestamp")
    segment = FixationSegment.from_group(fixation_id, ordered)
    results = [base_result(row) for _, row in ordered.iterrows()]
    candidates = _timed_call(
        run_stats,
        "fixation_quality_scan_samplewise",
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
    candidate_by_pair = {(item.scene_frame, item.action_frame): item for item in candidates}
    run_stats["fixation_quality_scans"] = int(run_stats.get("fixation_quality_scans", 0)) + len(candidates)
    run_stats["samplewise_pair_count"] = int(run_stats.get("samplewise_pair_count", 0)) + len(candidates)
    for result, (_, row) in zip(results, ordered.iterrows()):
        result["analysis_source_id"] = config.analysis_source_id
        result["mapping_mode"] = str(config.mapping_mode)
        result["mapping_transform_id"] = f"fixation:{int(fixation_id)}:sample:{int(row.get('sample_id', -1))}"
        _apply_candidate_quality(result, candidate_by_pair.get((int(row["scene_frame"]), int(row["action_frame"]))))

    # The dictionary is deliberately local to this fixation. A new fixation
    # always obtains fresh MASt3R features even if its first pair repeats.
    fixation_correspondences: dict[tuple[int, int], Optional[CorrespondenceSet]] = {}
    control_state: Optional[dict[str, Any]] = None
    control_refreshes = 0
    control_mode = str(config.mapping_mode) == "visual_control_cotracker" and cotracker_required_for_mode(config)
    control_radius = max(float(config.local_match_radius), *[float(value) for value in config.local_match_radii])
    counters: Counter[str] = Counter()

    def local_correspondences(pair: tuple[int, int]) -> tuple[Optional[CorrespondenceSet], str]:
        if pair in fixation_correspondences:
            return fixation_correspondences[pair], "exact_frame_pair_cache"
        scene_frame = _cached_frame(scene_meta.path, pair[0], frame_cache, frame_readers)
        action_frame = _cached_frame(action_meta.path, pair[1], frame_cache, frame_readers)
        if scene_frame is None or action_frame is None:
            fixation_correspondences[pair] = None
            return None, "frame_unreadable"
        run_stats["samplewise_match_attempts"] = int(run_stats.get("samplewise_match_attempts", 0)) + 1
        try:
            corr = _timed_call(
                run_stats,
                "mast3r_samplewise_match",
                mast3r.match,
                scene_frame,
                action_frame,
                timing_sink=run_stats,
                timing_context={
                    "fixation_id": int(fixation_id),
                    "mapping_mode": str(config.mapping_mode),
                    "scene_frame": int(pair[0]),
                    "action_frame": int(pair[1]),
                },
                _fixation_id=int(fixation_id),
                _timing_details={"sample_frame_pair": f"{pair[0]}:{pair[1]}"},
            )
        except Exception as exc:
            fixation_correspondences[pair] = None
            run_stats["samplewise_match_failures"] = int(run_stats.get("samplewise_match_failures", 0)) + 1
            logger.error(
                "mast3r_samplewise_match",
                f"Per-sample MASt3R frame-pair match failed: {type(exc).__name__}: {exc}",
                fixation_id=int(fixation_id),
                scene_frame=int(pair[0]),
                action_frame=int(pair[1]),
            )
            return None, f"mast3r_match_error:{type(exc).__name__}"
        if corr is None or not len(corr.scene_xy):
            fixation_correspondences[pair] = None
            run_stats["samplewise_match_failures"] = int(run_stats.get("samplewise_match_failures", 0)) + 1
            return None, "mast3r_no_correspondences"
        fixation_correspondences[pair] = corr
        run_stats["samplewise_match_successes"] = int(run_stats.get("samplewise_match_successes", 0)) + 1
        run_stats.setdefault("correspondence_counts", []).append(int(len(corr.scene_xy)))
        return corr, "mast3r_frame_pair_refreshed"

    def seed_local_control_state(
        pair: tuple[int, int],
        sample_xy: np.ndarray,
        corr: CorrespondenceSet,
        candidate: Optional[AnchorCandidate],
        seed_rank: int = 0,
    ) -> tuple[Optional[dict[str, Any]], str]:
        nonlocal control_refreshes
        if not control_mode or not bool(getattr(cotracker, "available", False)):
            return None, "cotracker_unavailable_or_disabled"
        if control_refreshes >= max(int(config.visual_control_max_refreshes_per_fixation), 0):
            return None, "refresh_budget_exhausted"
        if candidate is None or not candidate.pair_quality_ok:
            return None, "motion_qc"
        scene_points, action_points, control_confidence = select_visual_control_pairs(corr, config, sample_xy)
        if len(scene_points) < 4:
            return None, "poor_support"
        scene_start, scene_end = _samplewise_transform_window(
            pair[0], scene_meta.fps, scene_meta.frame_count, config.cotracker_window_sec
        )
        action_start, action_end = _samplewise_transform_window(
            pair[1], action_meta.fps, action_meta.frame_count, config.cotracker_window_sec
        )
        scene_frames = [
            _cached_frame(scene_meta.path, index, frame_cache, frame_readers)
            for index in range(scene_start, scene_end + 1)
        ]
        action_frames = [
            _cached_frame(action_meta.path, index, frame_cache, frame_readers)
            for index in range(action_start, action_end + 1)
        ]
        if any(frame is None for frame in scene_frames + action_frames):
            return None, "occlusion_or_unreadable_frame"
        scene_anchor_index = pair[0] - scene_start
        action_anchor_index = pair[1] - action_start
        if not (0 <= scene_anchor_index < len(scene_frames) and 0 <= action_anchor_index < len(action_frames)):
            return None, "control_window_error"
        control_refreshes += 1
        run_stats["visual_control_seed_attempts"] = int(run_stats.get("visual_control_seed_attempts", 0)) + 1
        run_stats["cotracker_control_attempts"] = int(run_stats.get("cotracker_control_attempts", 0)) + 2
        try:
            scene_tracks = _timed_call(
                run_stats,
                "cotracker_scene_visual_controls",
                cotracker.track_control_points_bidirectional,
                scene_frames,
                scene_anchor_index,
                scene_points,
                _fixation_id=int(fixation_id),
            )
            action_tracks = _timed_call(
                run_stats,
                "cotracker_action_visual_controls",
                cotracker.track_control_points_bidirectional,
                action_frames,
                action_anchor_index,
                action_points,
                _fixation_id=int(fixation_id),
            )
        except Exception as exc:
            run_stats["cotracker_control_failures"] = int(run_stats.get("cotracker_control_failures", 0)) + 1
            logger.error(
                "cotracker_visual_controls",
                f"Paired visual-control tracking failed: {type(exc).__name__}: {exc}",
                fixation_id=int(fixation_id),
                scene_frame=int(pair[0]),
                action_frame=int(pair[1]),
            )
            return None, f"cotracker_error:{type(exc).__name__}"
        if scene_tracks is None or action_tracks is None:
            run_stats["cotracker_control_failures"] = int(run_stats.get("cotracker_control_failures", 0)) + 1
            return None, "control_track_unavailable"
        run_stats["cotracker_control_successes"] = int(run_stats.get("cotracker_control_successes", 0)) + 1
        return {
            "fixation_id": int(fixation_id),
            "seed_sample_id": int(candidate.sample_id),
            "seed_anchor_score": float(candidate.anchor_score),
            "seed_rank": int(seed_rank),
            "scene_anchor_frame": int(pair[0]),
            "action_anchor_frame": int(pair[1]),
            "scene_start": int(scene_start),
            "action_start": int(action_start),
            "scene_anchor_index": int(scene_anchor_index),
            "action_anchor_index": int(action_anchor_index),
            "scene_tracks": scene_tracks,
            "action_tracks": action_tracks,
            "anchor_gaze_uv": np.asarray(sample_xy, dtype=np.float32) / np.asarray(
                [scene_meta.width, scene_meta.height], dtype=np.float32
            ),
            "scene_points": scene_points,
            "action_points": action_points,
            "control_confidence": control_confidence,
        }, "fixation_boundary"

    # CoTracker mode chooses its initial control bundle from the best-ranked
    # stable pair in the fixation, with a bounded number of match/track retries.
    # Default sample-wise MASt3R intentionally does no anchor selection.
    if control_mode and bool(getattr(cotracker, "available", False)):
        seed_candidates = rank_visual_control_seed_candidates(
            candidates, config.max_anchor_candidates
        )
        run_stats["visual_control_seed_candidate_count"] = int(
            run_stats.get("visual_control_seed_candidate_count", 0)
        ) + len(seed_candidates)
        for seed_rank, seed_candidate in enumerate(seed_candidates, start=1):
            row = ordered.iloc[int(seed_candidate.sample_position)]
            pair = (int(seed_candidate.scene_frame), int(seed_candidate.action_frame))
            sample_xy = np.asarray([row["gaze_x"], row["gaze_y"]], dtype=np.float32)
            corr, match_reason = local_correspondences(pair)
            if corr is None:
                run_stats["visual_control_seed_retries"] = int(
                    run_stats.get("visual_control_seed_retries", 0)
                ) + 1
                continue
            seeded, seed_reason = seed_local_control_state(
                pair, sample_xy, corr, seed_candidate, seed_rank=seed_rank
            )
            if seeded is not None:
                control_state = seeded
                run_stats["visual_control_seed_selected"] = int(
                    run_stats.get("visual_control_seed_selected", 0)
                ) + 1
                run_stats["visual_control_selected_seed_sample_ids"] = list(
                    run_stats.get("visual_control_selected_seed_sample_ids", [])
                ) + [int(seed_candidate.sample_id)]
                logger.log(
                    "visual_control_seed",
                    "Selected highest-ranked stable gaze-local control reference",
                    fixation_id=int(fixation_id),
                    sample_id=int(seed_candidate.sample_id),
                    candidate_rank=int(seed_rank),
                    candidate_count=len(seed_candidates),
                    anchor_score=float(seed_candidate.anchor_score),
                    scene_frame=int(pair[0]),
                    action_frame=int(pair[1]),
                )
                break
            run_stats["visual_control_seed_retries"] = int(
                run_stats.get("visual_control_seed_retries", 0)
            ) + 1
            run_stats["visual_control_seed_failures"] = int(
                run_stats.get("visual_control_seed_failures", 0)
            ) + 1
            if seed_reason == "cotracker_unavailable_or_disabled":
                break

    def try_control_update(
        row: pd.Series,
        pair: tuple[int, int],
        candidate: Optional[AnchorCandidate],
    ) -> tuple[Optional[LocalTransfer], str, Optional[dict[str, Any]]]:
        nonlocal control_state
        if not control_mode:
            return None, "samplewise_frame_pair", None
        if control_state is None:
            return None, "fixation_boundary", None
        if control_state["fixation_id"] != int(fixation_id):
            return None, "fixation_boundary", None
        stable = bool(candidate is not None and candidate.pair_quality_ok and candidate.head_motion.valid)
        if not stable:
            return None, "motion_qc", None
        scene_index = int(pair[0]) - int(control_state["scene_start"])
        action_index = int(pair[1]) - int(control_state["action_start"])
        if not (
            0 <= scene_index < len(control_state["scene_tracks"]["forward_xy"])
            and 0 <= action_index < len(control_state["action_tracks"]["forward_xy"])
        ):
            return None, "control_window_expired", None
        scene_frame_controls = merge_visual_control_track_frame(
            control_state["scene_tracks"],
            scene_index,
            (scene_meta.width, scene_meta.height),
            max_fb_error_px=config.cotracker_max_fb_error_px,
            minimum_confidence=config.cotracker_min_conf,
            anchor_index=control_state["scene_anchor_index"],
            max_track_step_px=config.max_track_step_px,
        )
        action_frame_controls = merge_visual_control_track_frame(
            control_state["action_tracks"],
            action_index,
            (action_meta.width, action_meta.height),
            max_fb_error_px=config.cotracker_max_fb_error_px,
            minimum_confidence=config.cotracker_min_conf,
            anchor_index=control_state["action_anchor_index"],
            max_track_step_px=config.max_track_step_px,
        )
        if not _gaze_near_visual_controls(
            np.asarray([row["gaze_x"], row["gaze_y"]], dtype=np.float32),
            scene_frame_controls["points"][scene_frame_controls["valid"]],
            (scene_meta.width, scene_meta.height),
            control_radius,
        ):
            return None, "poor_support", None
        support_mask = np.asarray(scene_frame_controls["valid"], dtype=bool) & np.asarray(
            action_frame_controls["valid"], dtype=bool
        )
        support_count = int(support_mask.sum())
        if support_count < 4:
            return None, "occlusion" if support_count < len(support_mask) else "poor_support", None
        run_stats["visual_control_fit_attempts"] = int(run_stats.get("visual_control_fit_attempts", 0)) + 1
        fit = _timed_call(
            run_stats,
            "visual_control_transform_fit",
            fit_visual_control_transform,
            scene_frame_controls["points"][support_mask],
            action_frame_controls["points"][support_mask],
            np.minimum(
                scene_frame_controls["confidence"][support_mask],
                action_frame_controls["confidence"][support_mask],
            ),
            (scene_meta.width, scene_meta.height),
            (action_meta.width, action_meta.height),
            config,
            _fixation_id=int(fixation_id),
            _timing_details={"support_count": support_count},
        )
        if fit["matrix"] is None or not fit["geometry_ok"]:
            run_stats["visual_control_fit_failures"] = int(run_stats.get("visual_control_fit_failures", 0)) + 1
            return None, "geometry_error", fit
        gaze_xy = np.asarray([row["gaze_x"], row["gaze_y"]], dtype=np.float32)
        mapped = apply_normalized_transform_to_samples(
            gaze_xy / np.asarray([scene_meta.width, scene_meta.height], dtype=np.float32),
            fit["matrix"],
            (action_meta.width, action_meta.height),
            homography=fit["model"] == "homography",
        )
        if not np.isfinite(mapped).all():
            return None, "geometry_error", fit
        local_transfer = LocalTransfer(
            action_xy=np.asarray(mapped, dtype=np.float32).reshape(2),
            valid=bool(fit["confidence"] >= config.min_mast3r_conf),
            method=fit["model"],
            match_confidence=float(fit["confidence"]),
            local_match_count=int(fit["support_count"]),
            local_inlier_count=int(fit["inlier_count"]),
            local_residual_norm=float(fit["residual_norm"]),
            transform_model=str(fit["model"]),
            transform_matrix=np.asarray(fit["matrix"], dtype=np.float32),
        )
        fit["direction"] = f"scene:{scene_frame_controls['direction']};action:{action_frame_controls['direction']}"
        fit["support_count"] = support_count
        fit["reference_sample_id"] = int(control_state["seed_sample_id"])
        fit["reference_rank"] = int(control_state["seed_rank"])
        fit["track_step_px"] = float(
            max(
                np.nanmax(scene_frame_controls["track_step_px"]),
                np.nanmax(action_frame_controls["track_step_px"]),
            )
        )
        return local_transfer, "stable_views", fit

    action_xy = np.full((len(results), 2), np.nan, dtype=np.float32)
    direct_mask = np.zeros(len(results), dtype=bool)
    mapped_mask = np.zeros(len(results), dtype=bool)
    state_sources = np.full(len(results), "UNMAPPED", dtype=object)
    state_status = np.full(len(results), "UNMAPPED", dtype=object)
    for index, ((_, row), result) in enumerate(zip(ordered.iterrows(), results)):
        pair = (int(row["scene_frame"]), int(row["action_frame"]))
        candidate = candidate_by_pair.get(pair)
        sample_xy = np.asarray([safe_float(row.get("gaze_x")), safe_float(row.get("gaze_y"))], dtype=np.float32)
        refresh_reason = "samplewise_frame_pair"
        fit_metrics: Optional[dict[str, Any]] = None
        transfer: Optional[LocalTransfer] = None
        mapping_source = "UNMAPPED"
        mapping_status = "UNMAPPED"
        mapping_reason = ""
        transform_source = "mast3r_local"
        used_control_update = False

        valid_input = bool(row.get("valid_input", row.get("gaze_valid", False))) and np.isfinite(sample_xy).all()
        if not valid_input:
            mapping_reason = "invalid_gaze_sample"
            refresh_reason = "invalid_gaze"
        elif not (0 <= pair[0] < scene_meta.frame_count and 0 <= pair[1] < action_meta.frame_count):
            mapping_reason = "frame_out_of_range"
            refresh_reason = "geometry_error"
        else:
            if control_mode:
                transfer, refresh_reason, fit_metrics = try_control_update(row, pair, candidate)
                used_control_update = transfer is not None
            if transfer is None:
                corr, corr_reason = local_correspondences(pair)
                refresh_reason = refresh_reason if refresh_reason not in {"samplewise_frame_pair", "stable_views"} else corr_reason
                if corr is not None:
                    transfer = _timed_call(
                        run_stats,
                        "mast3r_samplewise_local_transfer",
                        transfer_gaze_local,
                        sample_xy,
                        corr,
                        config,
                        _fixation_id=int(fixation_id),
                        _timing_details={"sample_id": int(row.get("sample_id", -1))},
                    )
                    if control_mode:
                        seeded, seed_reason = seed_local_control_state(pair, sample_xy, corr, candidate)
                        if seeded is not None:
                            control_state = seeded
                            refresh_reason = seed_reason
                        elif refresh_reason in {"samplewise_frame_pair", "mast3r_frame_pair_refreshed"}:
                            refresh_reason = seed_reason
                else:
                    mapping_reason = corr_reason
            else:
                transform_source = "visual_control_cotracker"
                run_stats["cotracker_control_updated_samples"] = int(
                    run_stats.get("cotracker_control_updated_samples", 0)
                ) + 1

        if transfer is not None:
            has_candidate = bool(np.isfinite(transfer.action_xy).all())
            frame_quality_ok = bool(candidate is not None and candidate.pair_quality_ok)
            evidence = bool(transfer.valid and frame_quality_ok)
            if has_candidate:
                action_xy[index] = np.asarray(transfer.action_xy, dtype=np.float32)
                mapped_mask[index] = True
                if evidence:
                    mapping_source = (
                        "VISUAL_CONTROL_COTRACKER_AFFINE"
                        if used_control_update and transfer.method == "affine"
                        else "VISUAL_CONTROL_COTRACKER_HOMOGRAPHY"
                        if used_control_update
                        else f"SAMPLEWISE_MAST3R_{transfer.method.upper()}"
                    )
                    mapping_status = "MAPPED"
                    mapping_reason = "samplewise_local_transform" if not used_control_update else "tracked_visual_control_transform"
                    state_sources[index] = mapping_source
                    state_status[index] = mapping_status
                else:
                    mapping_source = (
                        "VISUAL_CONTROL_COTRACKER_LOW_CONFIDENCE"
                        if used_control_update
                        else "SAMPLEWISE_MAST3R_LOW_CONFIDENCE"
                    )
                    mapping_status = "MANUAL_REVIEW_REQUIRED"
                    if not transfer.valid:
                        mapping_reason = "below_local_transform_confidence"
                    elif not frame_quality_ok:
                        mapping_reason = "frame_or_motion_quality_gate"
                    state_sources[index] = mapping_source
                    state_status[index] = mapping_status
                direct_mask[index] = not used_control_update
                result.update(
                    {
                        "action_gaze_x": float(action_xy[index, 0]),
                        "action_gaze_y": float(action_xy[index, 1]),
                        "action_gaze_x_raw": float(action_xy[index, 0]),
                        "action_gaze_y_raw": float(action_xy[index, 1]),
                        "transfer_source": "cotracker" if used_control_update else "mast3r",
                        "mapping_source": mapping_source,
                        "mapping_status": mapping_status,
                        "mapping_reason": mapping_reason,
                        "confidence_level": "HIGH" if evidence else "VERY_LOW",
                        "mapping_confidence": _bounded_confidence(transfer.match_confidence),
                        "manual_review_required": not evidence,
                        "evidence_backed": evidence,
                        "candidate_available": True,
                        "mapping_method": f"samplewise_{transfer.method}",
                        "tracking_quality": "accepted" if evidence else "low_confidence",
                        "track_confidence": safe_float(transfer.match_confidence) if used_control_update else float("nan"),
                        "match_confidence": safe_float(transfer.match_confidence),
                        "local_match_count": int(transfer.local_match_count),
                        "local_inlier_count": int(transfer.local_inlier_count),
                        "local_residual_norm": safe_float(transfer.local_residual_norm),
                        "nearest_match_distance": safe_float(transfer.nearest_match_distance),
                        "local_match_radius_used": safe_float(transfer.local_match_radius_used),
                        "valid": evidence and bool(row.get("gaze_valid", False)),
                    }
                )
            else:
                mapping_source = "UNMAPPED"
                mapping_status = "UNMAPPED"
                mapping_reason = mapping_reason or (
                    "local_transform_below_confidence" if not transfer.valid else "transform_prediction_out_of_bounds"
                )
                state_sources[index] = mapping_source
                state_status[index] = mapping_status

        if not result.get("candidate_available", False):
            result.update(
                {
                    "mapping_source": mapping_source,
                    "mapping_status": mapping_status,
                    "mapping_reason": mapping_reason or "samplewise_transform_unavailable",
                    "confidence_level": "UNAVAILABLE",
                    "mapping_confidence": 0.0,
                    "manual_review_required": False,
                    "evidence_backed": False,
                    "candidate_available": False,
                    "mapping_method": "samplewise_unmapped",
                    "tracking_quality": "rejected",
                    "valid": False,
                }
            )
            state_sources[index] = "UNMAPPED"
            state_status[index] = "UNMAPPED"
            run_stats["samplewise_unmapped_samples"] = int(run_stats.get("samplewise_unmapped_samples", 0)) + 1
        result.update(
            {
                "mapping_mode": str(config.mapping_mode),
                "mapping_transform_source": transform_source if transfer is not None else "unavailable",
                "mapping_transform_model": str(transfer.transform_model or transfer.method) if transfer is not None else "",
                "mapping_transform_refresh_reason": refresh_reason,
                "mapping_transform_reused": bool(used_control_update),
                "mapping_transform_id": (
                    f"fixation:{int(fixation_id)}:visual-control-seed:{int((fit_metrics or {}).get('reference_sample_id'))}:rank:{int((fit_metrics or {}).get('reference_rank', 0))}"
                    if used_control_update and fit_metrics is not None and fit_metrics.get("reference_sample_id") is not None
                    else result.get("mapping_transform_id", "")
                ),
                "mapping_transform_support_count": int(
                    (fit_metrics or {}).get("support_count", transfer.local_match_count if transfer is not None else 0)
                ),
                "mapping_transform_inlier_count": int(
                    (fit_metrics or {}).get("inlier_count", transfer.local_inlier_count if transfer is not None else 0)
                ),
                "mapping_transform_residual_norm": safe_float(
                    (fit_metrics or {}).get("residual_norm", transfer.local_residual_norm if transfer is not None else float("nan"))
                ),
                "mapping_transform_inlier_ratio": safe_float((fit_metrics or {}).get("inlier_ratio")),
                "mapping_transform_held_out_residual_norm": safe_float((fit_metrics or {}).get("held_out_residual_norm")),
                "mapping_transform_track_step_px": safe_float((fit_metrics or {}).get("track_step_px")),
                "mapping_transform_track_direction": str((fit_metrics or {}).get("direction", "")),
                "mapping_transform_failure_reason": "" if transfer is not None and np.isfinite(transfer.action_xy).all() else (mapping_reason or "transform_unavailable"),
            }
        )
        counters[str(refresh_reason)] += 1
        if used_control_update:
            run_stats["cotracker_propagated_samples"] = int(run_stats.get("cotracker_propagated_samples", 0)) + 1
            run_stats["visual_control_update_count"] = int(run_stats.get("visual_control_update_count", 0)) + 1

    for key, count in counters.items():
        run_stats.setdefault("samplewise_refresh_reason_counts", Counter())[key] += int(count)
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
            "samplewise_match_pairs": int(len(fixation_correspondences)),
            "samplewise_refresh_reason_counts": json.dumps(dict(sorted(counters.items())), ensure_ascii=False),
            "visual_control_update_count": int(sum(bool(row.get("mapping_transform_reused", False)) for row in results)),
            "visual_control_available": bool(control_mode),
            "visual_control_seed_sample_id": (
                int(control_state["seed_sample_id"]) if control_state is not None else None
            ),
            "visual_control_seed_candidate_rank": (
                int(control_state["seed_rank"]) if control_state is not None else None
            ),
            "visual_control_seed_anchor_score": (
                float(control_state["seed_anchor_score"]) if control_state is not None else float("nan")
            ),
            "visual_control_refresh_attempts": int(control_refreshes),
        }
    )
    run_stats["samplewise_samples"] = int(run_stats.get("samplewise_samples", 0)) + len(results)
    run_stats["samplewise_unmapped_samples"] = int(run_stats.get("samplewise_unmapped_samples", 0)) + 0
    return results, summary, anchor_id
