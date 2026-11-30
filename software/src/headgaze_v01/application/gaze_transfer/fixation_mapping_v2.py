"""Fixation-centric v2 mapper."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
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
    raise_if_cancelled,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    _apply_candidate_quality,
    _bounded_confidence,
    _compat_transfer_source,
    _is_low_confidence_mapping,
    base_result,
)
from headgaze_v01.application.gaze_transfer.fixation_repair import (
    _track_secondary_anchor,
    repair_fixation_phase2,
)
from headgaze_v01.application.gaze_transfer.frame_quality import (
    rank_anchor_candidates,
    scan_fixation_frame_quality,
)
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    read_frame_range,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.geometry import transfer_gaze_local
from headgaze_v01.application.gaze_transfer.logging_io import (
    CsvLogger,
    fixation_mapping_summary_row,
)
from headgaze_v01.application.gaze_transfer.models import (
    Anchor,
    AnchorCandidate,
    Config,
    CorrespondenceSet,
    FixationMappingState,
    FixationSegment,
    FrameQuality,
    HeadMotionMetrics,
    LocalTransfer,
    PipelineCancelled,
    PreparedCoTrackerCPUClip,
    VideoMeta,
)
from headgaze_v01.application.gaze_transfer.track_merge import (
    force_complete_fixation_candidates,
    merge_bidirectional_tracks,
    repair_short_internal_gaps,
    select_secondary_anchor_candidates,
)


def map_fixation_v2(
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
    """Map one complete fixation using the V2 P0 sequence."""
    del cross_fixation_cache, imu_intervals
    ordered = group.sort_values("timestamp")
    segment = FixationSegment.from_group(fixation_id, ordered)
    prepared_clip: Optional[PreparedCoTrackerCPUClip] = None
    clip_prefetch_future = None
    prefetch_valid_action_frames = [
        int(value) for value in segment.action_frames if 0 <= int(value) < action_meta.frame_count
    ]
    if (
        cotracker.available
        and prefetch_executor is not None
        and prefetch_valid_action_frames
    ):
        prefetch_start = min(prefetch_valid_action_frames)
        prefetch_end = max(prefetch_valid_action_frames)
        clip_prefetch_future = prefetch_executor.submit(
            cotracker.prepare_video_file_cpu,
            action_meta.path,
            prefetch_start,
            prefetch_end,
            run_stats,
            int(fixation_id),
        )

    def discard_unused_clip_prefetch() -> None:
        if clip_prefetch_future is None:
            return
        if clip_prefetch_future.cancel():
            return
        try:
            clip_prefetch_future.result()
        except Exception:
            # No tracking is attempted on this fallback path; the existing
            # mapping fallback remains authoritative.
            pass

    candidates = _timed_call(
        run_stats,
        "fixation_quality_scan",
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
    candidate_count = len(candidates)
    run_stats["fixation_quality_scans"] = int(run_stats.get("fixation_quality_scans", 0)) + candidate_count
    run_stats["anchor_candidate_count"] = int(run_stats.get("anchor_candidate_count", 0)) + candidate_count
    results = [base_result(row) for _, row in ordered.iterrows()]
    for result, (_, row) in zip(results, ordered.iterrows()):
        result["analysis_source_id"] = config.analysis_source_id
        _apply_candidate_quality(result, candidate_by_pair.get((int(row["scene_frame"]), int(row["action_frame"]))))
        result["anchor_candidate_count"] = candidate_count

    ranked = rank_anchor_candidates(candidates, config.max_anchor_candidates)
    selected_candidate: Optional[AnchorCandidate] = None
    selected_transfer: Optional[LocalTransfer] = None
    attempted_candidates = 0
    for candidate in ranked:
        raise_if_cancelled(config, f"fixation {fixation_id} anchor search")
        if not candidate.pair_quality_ok:
            run_stats["anchor_quality_rejections"] = int(run_stats.get("anchor_quality_rejections", 0)) + 1
            logger.log(
                "anchor_candidate",
                "Rejected ranked anchor candidate by two-view quality gate",
                status="warning",
                fixation_id=int(fixation_id),
                scene_frame=candidate.scene_frame,
                action_frame=candidate.action_frame,
                anchor_score=candidate.anchor_score,
                reason=candidate.reason,
            )
            continue
        attempted_candidates += 1
        run_stats["anchor_candidates_attempted"] = int(run_stats.get("anchor_candidates_attempted", 0)) + 1
        scene_image = _cached_frame(scene_meta.path, candidate.scene_frame, frame_cache, frame_readers)
        action_image = _cached_frame(action_meta.path, candidate.action_frame, frame_cache, frame_readers)
        if scene_image is None or action_image is None:
            run_stats["mast3r_keyframe_failures"] = int(run_stats.get("mast3r_keyframe_failures", 0)) + 1
            logger.log(
                "anchor_candidate",
                "Anchor candidate frame pair was unreadable",
                status="warning",
                fixation_id=int(fixation_id),
                scene_frame=candidate.scene_frame,
                action_frame=candidate.action_frame,
            )
            continue
        cache_key = (candidate.scene_frame, candidate.action_frame)
        try:
            run_stats["mast3r_keyframe_attempts"] = int(run_stats.get("mast3r_keyframe_attempts", 0)) + 1
            if cache_key not in correspondence_cache:
                raise_if_cancelled(config, "MASt3R anchor matching")
                correspondence_cache[cache_key] = _timed_call(
                    run_stats,
                    "mast3r_match_primary",
                    mast3r.match,
                    scene_image,
                    action_image,
                    timing_sink=run_stats,
                    timing_context={
                        "fixation_id": int(fixation_id),
                        "candidate_role": "primary",
                        "scene_frame": candidate.scene_frame,
                        "action_frame": candidate.action_frame,
                    },
                    _fixation_id=int(fixation_id),
                )
                raise_if_cancelled(config, "MASt3R anchor matching")
            correspondence = correspondence_cache[cache_key]
            run_stats["correspondence_counts"].append(len(correspondence.scene_xy))
            row_for_candidate = ordered.iloc[candidate.sample_position]
            transfer = _timed_call(
                run_stats,
                "local_gaze_transfer_primary",
                transfer_gaze_local,
                np.array([row_for_candidate["gaze_x"], row_for_candidate["gaze_y"]], dtype=np.float32),
                correspondence,
                config,
                _fixation_id=int(fixation_id),
            )
            if not transfer.valid or not np.isfinite(transfer.action_xy).all():
                run_stats["mast3r_keyframe_failures"] = int(run_stats.get("mast3r_keyframe_failures", 0)) + 1
                logger.log(
                    "anchor_candidate",
                    "MASt3R correspondence did not pass local gaze-support QC; trying next candidate",
                    status="warning",
                    fixation_id=int(fixation_id),
                    scene_frame=candidate.scene_frame,
                    action_frame=candidate.action_frame,
                    local_match_count=transfer.local_match_count,
                    match_confidence=transfer.match_confidence,
                )
                continue
            selected_candidate = candidate
            selected_transfer = transfer
            break
        except PipelineCancelled:
            raise
        except Exception as exc:
            run_stats["mast3r_keyframe_failures"] = int(run_stats.get("mast3r_keyframe_failures", 0)) + 1
            logger.error(
                "anchor_candidate",
                f"MASt3R anchor candidate failed: {type(exc).__name__}: {exc}",
                fixation_id=int(fixation_id),
                scene_frame=candidate.scene_frame,
                action_frame=candidate.action_frame,
            )

    run_stats["anchor_retries"] = int(run_stats.get("anchor_retries", 0)) + max(0, attempted_candidates - 1)
    if selected_candidate is None or selected_transfer is None:
        run_stats["anchor_failures"] = int(run_stats.get("anchor_failures", 0)) + 1
        # Do not discard a fixation merely because every candidate failed the
        # strict quality gate.  First make one bounded, explicitly low-
        # confidence attempt with the least-bad ranked candidates.  If that
        # still cannot produce a local MASt3R point, the deterministic
        # normalized/nearest-offset fallback below still supplies a coordinate
        # for every sample.  In both cases the user, not the pipeline, decides
        # whether the result is retained.
        fallback_candidate: Optional[AnchorCandidate] = None
        fallback_transfer: Optional[LocalTransfer] = None
        for candidate in ranked:
            raise_if_cancelled(config, f"fixation {fixation_id} low-confidence fallback")
            scene_image = _cached_frame(scene_meta.path, candidate.scene_frame, frame_cache, frame_readers)
            action_image = _cached_frame(action_meta.path, candidate.action_frame, frame_cache, frame_readers)
            if scene_image is None or action_image is None:
                continue
            cache_key = (candidate.scene_frame, candidate.action_frame)
            try:
                run_stats["fallback_anchor_attempts"] = int(run_stats.get("fallback_anchor_attempts", 0)) + 1
                if cache_key not in correspondence_cache:
                    correspondence_cache[cache_key] = _timed_call(
                        run_stats,
                        "mast3r_match_fallback",
                        mast3r.match,
                        scene_image,
                        action_image,
                        timing_sink=run_stats,
                        timing_context={
                            "fixation_id": int(fixation_id),
                            "candidate_role": "fallback",
                            "scene_frame": candidate.scene_frame,
                            "action_frame": candidate.action_frame,
                        },
                        _fixation_id=int(fixation_id),
                    )
                correspondence = correspondence_cache[cache_key]
                row_for_candidate = ordered.iloc[candidate.sample_position]
                transfer = _timed_call(
                    run_stats,
                    "local_gaze_transfer_fallback",
                    transfer_gaze_local,
                    np.array([row_for_candidate["gaze_x"], row_for_candidate["gaze_y"]], dtype=np.float32),
                    correspondence,
                    config,
                    _fixation_id=int(fixation_id),
                )
                if transfer.valid and np.isfinite(transfer.action_xy).all():
                    fallback_candidate = candidate
                    fallback_transfer = transfer
                    run_stats["fallback_anchor_successes"] = int(run_stats.get("fallback_anchor_successes", 0)) + 1
                    logger.log(
                        "anchor_candidate_fallback",
                        "Accepted the least-bad anchor as a low-confidence user-review candidate",
                        status="warning",
                        fixation_id=int(fixation_id),
                        scene_frame=candidate.scene_frame,
                        action_frame=candidate.action_frame,
                        anchor_score=candidate.anchor_score,
                        reason=candidate.reason,
                        mapping_confidence=config.fallback_mapping_confidence,
                    )
                    break
            except PipelineCancelled:
                raise
            except Exception as exc:
                logger.log(
                    "anchor_candidate_fallback",
                    f"Low-confidence fallback candidate failed: {type(exc).__name__}: {exc}",
                    status="warning",
                    fixation_id=int(fixation_id),
                    scene_frame=candidate.scene_frame,
                    action_frame=candidate.action_frame,
                )

        seed_action_xy = np.full((len(results), 2), np.nan, dtype=np.float32)
        seed_mask = np.zeros(len(results), dtype=bool)
        seed_source = np.full(len(results), "UNMAPPED", dtype=object)
        seed_status = np.full(len(results), "UNMAPPED", dtype=object)
        seed_reason = np.asarray(
            [str(result.get("frame_quality_reason") or "NO_VALID_ANCHOR") for result in results],
            dtype=object,
        )
        if fallback_candidate is not None and fallback_transfer is not None:
            seed_position = int(fallback_candidate.sample_position)
            seed_action_xy[seed_position] = fallback_transfer.action_xy.astype(np.float32)
            seed_mask[seed_position] = True
            seed_source[seed_position] = "FIXATION_FALLBACK_MAST3R_ANCHOR"
            seed_status[seed_position] = "MAPPED"
            seed_reason[seed_position] = (
                f"{fallback_candidate.reason or 'quality_gate_rejected'};fallback_quality_override"
            )
        forced = _timed_call(
            run_stats,
            "fixation_fallback_completion",
            force_complete_fixation_candidates,
            segment.scene_gaze_xy,
            seed_action_xy,
            seed_mask,
            seed_source,
            seed_status,
            seed_reason,
            _fixation_id=int(fixation_id),
            scene_size=(scene_meta.width, scene_meta.height),
            action_size=(action_meta.width, action_meta.height),
            fallback_mapping_confidence=config.fallback_mapping_confidence,
        )
        low_confidence_mask = np.asarray(forced["forced_mask"], dtype=bool) | seed_mask
        candidate_mask = np.asarray(forced["mapped_mask"], dtype=bool) & np.isfinite(forced["action_xy"]).all(axis=1)
        for index, result in enumerate(results):
            candidate_xy = forced["action_xy"][index]
            has_candidate = bool(candidate_mask[index])
            source_name = str(forced["mapping_source"][index])
            reason = str(forced["mapping_reason"][index])
            result.update(
                {
                    "mapping_source": source_name if has_candidate else "UNMAPPED",
                    "mapping_status": "MAPPED" if has_candidate else "UNMAPPED",
                    "mapping_reason": reason or "NO_VALID_ANCHOR",
                    "confidence_level": "VERY_LOW",
                    "mapping_confidence": float(
                        forced["mapping_confidence"][index]
                        if np.isfinite(forced["mapping_confidence"][index])
                        else config.fallback_mapping_confidence
                    ),
                    "manual_review_required": bool(has_candidate),
                    "evidence_backed": False,
                    "mapping_method": "low_confidence_fallback" if has_candidate else "unmapped",
                    "tracking_quality": "fallback" if has_candidate else "rejected",
                    "tracking_rejection_reason": "NO_VALID_ANCHOR",
                    "action_gaze_x": float(candidate_xy[0]) if has_candidate else float("nan"),
                    "action_gaze_y": float(candidate_xy[1]) if has_candidate else float("nan"),
                    "action_gaze_x_raw": float(candidate_xy[0]) if has_candidate else float("nan"),
                    "action_gaze_y_raw": float(candidate_xy[1]) if has_candidate else float("nan"),
                    "transfer_source": _compat_transfer_source(source_name) if has_candidate else "invalid",
                    "candidate_available": has_candidate,
                    "valid": bool(has_candidate and result.get("gaze_valid", False)),
                }
            )
        state = FixationMappingState(
            fixation_id=int(fixation_id),
            sample_indices=segment.sample_indices,
            anchor_indices=[],
            action_xy=forced["action_xy"],
            direct_mask=np.zeros(len(results), dtype=bool),
            forward_mask=np.zeros(len(results), dtype=bool),
            backward_mask=np.zeros(len(results), dtype=bool),
            repaired_mask=np.zeros(len(results), dtype=bool),
            mapping_source=[str(value) for value in forced["mapping_source"]],
            mapping_status=[str(value) for value in forced["mapping_status"]],
            coverage=float(candidate_mask.sum() / max(len(results), 1)),
            status="FULLY_MAPPED_LOW_CONFIDENCE" if bool(candidate_mask.all()) else "PARTIALLY_MAPPED_LOW_CONFIDENCE",
        )
        summary = fixation_mapping_summary_row(results, state, candidate_count, 0, None)
        discard_unused_clip_prefetch()
        return results, summary, anchor_id

    anchor = Anchor(
        anchor_id=int(anchor_id),
        fixation_id=int(fixation_id),
        scene_frame=selected_candidate.scene_frame,
        action_frame=selected_candidate.action_frame,
        action_xy=selected_transfer.action_xy.astype(np.float32).copy(),
        sample_position=int(selected_candidate.sample_position),
        role="primary",
    )
    run_stats["anchor_successes"] = int(run_stats.get("anchor_successes", 0)) + 1
    run_stats["mast3r_keyframe_successes"] = int(run_stats.get("mast3r_keyframe_successes", 0)) + 1
    anchor_id += 1

    n = len(results)
    action_xy = np.full((n, 2), np.nan, dtype=np.float32)
    direct_mask = np.zeros(n, dtype=bool)
    forward_mask = np.zeros(n, dtype=bool)
    backward_mask = np.zeros(n, dtype=bool)
    source = np.full(n, "UNMAPPED", dtype=object)
    status = np.full(n, "UNMAPPED", dtype=object)
    track_confidence = np.full(n, np.nan, dtype=np.float32)
    forward_confidence = np.full(n, np.nan, dtype=np.float32)
    backward_confidence = np.full(n, np.nan, dtype=np.float32)
    forward_xy = np.full((n, 2), np.nan, dtype=np.float32)
    backward_xy = np.full((n, 2), np.nan, dtype=np.float32)
    fb_error_by_sample = np.full(n, np.nan, dtype=np.float32)
    tracking_rejection: list[str] = ["" for _ in range(n)]
    mapping_reason = np.full(n, "", dtype=object)
    anchor_id_by_sample = np.full(n, -1, dtype=np.int64)
    anchor_role_by_sample = np.full(n, "none", dtype=object)

    # The direct anchor is always retained regardless of whether a tracker is
    # available.  No coordinate is invented for the remaining rows.
    anchor_positions = [
        index
        for index, (_, row) in enumerate(ordered.iterrows())
        if int(row["scene_frame"]) == anchor.scene_frame and int(row["action_frame"]) == anchor.action_frame
    ]
    for index in anchor_positions:
        action_xy[index] = anchor.action_xy
        direct_mask[index] = True
        source[index] = "FIXATION_MAST3R_DIRECT"
        status[index] = "MAPPED"
        track_confidence[index] = selected_transfer.match_confidence
        anchor_id_by_sample[index] = anchor.anchor_id
        anchor_role_by_sample[index] = anchor.role
        mapping_reason[index] = "primary_anchor_direct"

    valid_action_frames = [
        int(value)
        for value in segment.action_frames
        if 0 <= int(value) < action_meta.frame_count
    ]
    track_merge: Optional[dict[str, Any]] = None
    track_step_by_frame: Optional[np.ndarray] = None
    if cotracker.available and valid_action_frames:
        track_start = min(valid_action_frames)
        track_end = max(valid_action_frames)
        expected_length = track_end - track_start + 1
        frames: Optional[list[np.ndarray]] = None
        frame_count = 0
        if clip_prefetch_future is not None:
            wait_started_at = time.perf_counter()
            try:
                prepared_clip = clip_prefetch_future.result()
                frame_count = prepared_clip.frame_count
            except Exception as exc:
                logger.log(
                    "cotracker_prefetch",
                    f"Async CPU clip preparation failed; using synchronous read: {type(exc).__name__}: {exc}",
                    status="warning",
                    fixation_id=int(fixation_id),
                    start_frame=track_start,
                    end_frame=track_end,
                )
            finally:
                _record_execution_timing(
                    run_stats,
                    "cotracker_clip_prefetch_wait_primary",
                    wait_started_at,
                    fixation_id=int(fixation_id),
                    details={"start_frame": track_start, "end_frame": track_end},
                )
        if prepared_clip is None:
            frames = _timed_call(
                run_stats,
                "cotracker_frames_read_primary",
                read_frame_range,
                action_meta.path,
                track_start,
                track_end,
                _fixation_id=int(fixation_id),
            )
            frame_count = len(frames)
        if frame_count == expected_length:
            anchor_frame_index = anchor.action_frame - track_start
            try:
                run_stats["cotracker_attempts"] = int(run_stats.get("cotracker_attempts", 0)) + 1
                raise_if_cancelled(config, "independent fixation tracking")
                tracked = _timed_call(
                    run_stats,
                    "cotracker_track_primary",
                    cotracker.track_bidirectional,
                    frames,
                    anchor_frame_index,
                    anchor.action_xy,
                    **({"cpu_clip": prepared_clip} if prepared_clip is not None else {}),
                    _fixation_id=int(fixation_id),
                )
                raise_if_cancelled(config, "independent fixation tracking")
                if tracked is not None:
                    track_merge = merge_bidirectional_tracks(
                        tracked["forward_xy"],
                        tracked["forward_confidence"],
                        tracked["backward_xy"],
                        tracked["backward_confidence"],
                        max_disagreement_px=config.cotracker_max_fb_error_px,
                        min_confidence=config.cotracker_min_conf,
                        frame_size=(action_meta.width, action_meta.height),
                    )
                    track_step_by_frame = np.full(len(track_merge["action_xy"]), np.nan, dtype=np.float32)
                    merged_xy = track_merge["action_xy"]
                    finite_steps = np.isfinite(merged_xy).all(axis=1)
                    if len(merged_xy):
                        track_step_by_frame[0] = 0.0 if finite_steps[0] else np.nan
                    if len(merged_xy) > 1:
                        adjacent = finite_steps[1:] & finite_steps[:-1]
                        track_step_by_frame[1:][adjacent] = np.linalg.norm(
                            merged_xy[1:][adjacent] - merged_xy[:-1][adjacent], axis=1
                        )
                    run_stats["cotracker_successes"] = int(run_stats.get("cotracker_successes", 0)) + 1
                else:
                    logger.log(
                        "cotracker_segment",
                        "Independent fixation tracking returned no usable direction",
                        status="warning",
                        fixation_id=int(fixation_id),
                        anchor_id=anchor.anchor_id,
                    )
            except PipelineCancelled:
                raise
            except Exception as exc:
                logger.error(
                    "cotracker_segment",
                    f"Independent fixation tracking failed: {type(exc).__name__}: {exc}",
                    fixation_id=int(fixation_id),
                    anchor_id=anchor.anchor_id,
                )
        else:
            logger.log(
                "cotracker_segment",
                "Could not read complete action frame range for fixation",
                status="warning",
                fixation_id=int(fixation_id),
                start_frame=track_start,
                end_frame=track_end,
                frames_read=frame_count,
                expected_frames=expected_length,
            )
    elif not cotracker.available:
        run_stats["cotracker_unavailable_fixations"] = int(run_stats.get("cotracker_unavailable_fixations", 0)) + 1

    if track_merge is not None:
        for index, (_, row) in enumerate(ordered.iterrows()):
            action_frame = int(row["action_frame"])
            if action_frame < 0 or action_frame >= action_meta.frame_count:
                tracking_rejection[index] = "action_frame_out_of_range"
                continue
            relative = action_frame - track_start
            if relative < 0 or relative >= len(track_merge["action_xy"]):
                tracking_rejection[index] = "track_frame_out_of_range"
                continue
            forward_xy[index] = tracked["forward_xy"][relative]
            backward_xy[index] = tracked["backward_xy"][relative]
            forward_confidence[index] = tracked["forward_confidence"][relative]
            backward_confidence[index] = tracked["backward_confidence"][relative]
            fb_error_by_sample[index] = track_merge["forward_backward_error_px"][relative]
            if direct_mask[index]:
                continue
            candidate = candidate_by_pair.get((int(row["scene_frame"]), action_frame))
            frame_quality_ok = bool(candidate is not None and candidate.pair_quality_ok)
            step_ok = bool(
                track_step_by_frame is None
                or not np.isfinite(track_step_by_frame[relative])
                or track_step_by_frame[relative] <= config.max_track_step_px
            )
            if not frame_quality_ok:
                tracking_rejection[index] = candidate.reason if candidate is not None else "frame_quality_unavailable"
            elif not step_ok:
                tracking_rejection[index] = "large_track_step"
            elif bool(track_merge["valid"][relative]):
                action_xy[index] = track_merge["action_xy"][relative]
                source[index] = str(track_merge["mapping_source"][relative])
                status[index] = str(track_merge["mapping_status"][relative])
                track_confidence[index] = track_merge["confidence"][relative]
                forward_mask[index] = bool(track_merge["forward_valid"][relative])
                backward_mask[index] = bool(track_merge["backward_valid"][relative])
                anchor_id_by_sample[index] = anchor.anchor_id
                anchor_role_by_sample[index] = anchor.role
                mapping_reason[index] = "primary_anchor_tracker"
                run_stats["cotracker_propagated_samples"] = int(run_stats.get("cotracker_propagated_samples", 0)) + 1
            else:
                tracking_rejection[index] = "track_direction_failed_or_low_confidence"
                run_stats["cotracker_rejected_samples"] = int(run_stats.get("cotracker_rejected_samples", 0)) + 1

    secondary_anchor: Optional[Anchor] = None
    secondary_transfer: Optional[LocalTransfer] = None
    if config.mapping_phase == "p2":
        mapped_before_secondary = direct_mask | forward_mask | backward_mask
        secondary_candidates = select_secondary_anchor_candidates(
            candidates,
            mapped_before_secondary,
            anchor.sample_position,
            config,
        )
        run_stats["secondary_anchor_candidates"] = int(run_stats.get("secondary_anchor_candidates", 0)) + len(secondary_candidates)
        for candidate in secondary_candidates:
            raise_if_cancelled(config, f"fixation {fixation_id} secondary anchor search")
            run_stats["anchor_candidates_attempted"] = int(run_stats.get("anchor_candidates_attempted", 0)) + 1
            scene_image = _cached_frame(scene_meta.path, candidate.scene_frame, frame_cache, frame_readers)
            action_image = _cached_frame(action_meta.path, candidate.action_frame, frame_cache, frame_readers)
            if scene_image is None or action_image is None:
                continue
            cache_key = (candidate.scene_frame, candidate.action_frame)
            try:
                run_stats["mast3r_keyframe_attempts"] = int(run_stats.get("mast3r_keyframe_attempts", 0)) + 1
                if cache_key not in correspondence_cache:
                    correspondence_cache[cache_key] = _timed_call(
                        run_stats,
                        "mast3r_match_secondary",
                        mast3r.match,
                        scene_image,
                        action_image,
                        timing_sink=run_stats,
                        timing_context={
                            "fixation_id": int(fixation_id),
                            "candidate_role": "secondary",
                            "scene_frame": candidate.scene_frame,
                            "action_frame": candidate.action_frame,
                        },
                        _fixation_id=int(fixation_id),
                    )
                correspondence = correspondence_cache[cache_key]
                run_stats["correspondence_counts"].append(len(correspondence.scene_xy))
                row_for_candidate = ordered.iloc[candidate.sample_position]
                transfer = _timed_call(
                    run_stats,
                    "local_gaze_transfer_secondary",
                    transfer_gaze_local,
                    np.array([row_for_candidate["gaze_x"], row_for_candidate["gaze_y"]], dtype=np.float32),
                    correspondence,
                    config,
                    _fixation_id=int(fixation_id),
                )
                if not transfer.valid or not np.isfinite(transfer.action_xy).all():
                    run_stats["mast3r_keyframe_failures"] = int(run_stats.get("mast3r_keyframe_failures", 0)) + 1
                    logger.log(
                        "anchor_candidate_secondary",
                        "Secondary MASt3R pair failed local support QC",
                        status="warning",
                        fixation_id=int(fixation_id),
                        scene_frame=candidate.scene_frame,
                        action_frame=candidate.action_frame,
                        local_match_count=transfer.local_match_count,
                        match_confidence=transfer.match_confidence,
                    )
                    continue
                secondary_transfer = transfer
                secondary_anchor = Anchor(
                    anchor_id=int(anchor_id),
                    fixation_id=int(fixation_id),
                    scene_frame=candidate.scene_frame,
                    action_frame=candidate.action_frame,
                    action_xy=transfer.action_xy.astype(np.float32).copy(),
                    sample_position=int(candidate.sample_position),
                    role="secondary",
                )
                run_stats["anchor_successes"] = int(run_stats.get("anchor_successes", 0)) + 1
                run_stats["mast3r_keyframe_successes"] = int(run_stats.get("mast3r_keyframe_successes", 0)) + 1
                anchor_id += 1
                logger.log(
                    "anchor_candidate_secondary",
                    "Selected a bounded secondary anchor for an unresolved fixation region",
                    fixation_id=int(fixation_id),
                    anchor_id=int(secondary_anchor.anchor_id),
                    scene_frame=int(candidate.scene_frame),
                    action_frame=int(candidate.action_frame),
                    sample_position=int(candidate.sample_position),
                    reason="unresolved_run_exceeds_edge_repair_budget",
                )
                break
            except PipelineCancelled:
                raise
            except Exception as exc:
                run_stats["mast3r_keyframe_failures"] = int(run_stats.get("mast3r_keyframe_failures", 0)) + 1
                logger.error(
                    "anchor_candidate_secondary",
                    f"Secondary MASt3R candidate failed: {type(exc).__name__}: {exc}",
                    fixation_id=int(fixation_id),
                    scene_frame=candidate.scene_frame,
                    action_frame=candidate.action_frame,
                )
        if secondary_anchor is not None and secondary_transfer is not None:
            secondary = _timed_call(
                run_stats,
                "secondary_anchor_tracking_total",
                _track_secondary_anchor,
                ordered,
                segment,
                secondary_anchor,
                (scene_meta.width, scene_meta.height),
                action_meta,
                cotracker,
                config,
                candidate_by_pair,
                run_stats,
                logger,
                prepared_clip=prepared_clip,
                _fixation_id=int(fixation_id),
                _event_kind="total",
            )
            secondary_anchor_positions = [
                index
                for index, (_, row) in enumerate(ordered.iterrows())
                if int(row["scene_frame"]) == secondary_anchor.scene_frame
                and int(row["action_frame"]) == secondary_anchor.action_frame
            ]
            for index in secondary_anchor_positions:
                if not (direct_mask[index] or forward_mask[index] or backward_mask[index]):
                    action_xy[index] = secondary_anchor.action_xy
                    direct_mask[index] = True
                    source[index] = "FIXATION_MAST3R_DIRECT_SECONDARY"
                    status[index] = "MAPPED"
                    track_confidence[index] = secondary_transfer.match_confidence
                    anchor_id_by_sample[index] = secondary_anchor.anchor_id
                    anchor_role_by_sample[index] = secondary_anchor.role
                    mapping_reason[index] = "secondary_anchor_direct"
                secondary_anchor.result_positions.append(index)
            for index in range(n):
                if not secondary["accepted_mask"][index]:
                    continue
                if direct_mask[index] or forward_mask[index] or backward_mask[index]:
                    continue
                action_xy[index] = secondary["action_xy"][index]
                forward_xy[index] = secondary["forward_xy"][index]
                backward_xy[index] = secondary["backward_xy"][index]
                forward_confidence[index] = secondary["forward_confidence"][index]
                backward_confidence[index] = secondary["backward_confidence"][index]
                fb_error_by_sample[index] = secondary["fb_error"][index]
                track_confidence[index] = secondary["track_confidence"][index]
                forward_mask[index] = bool(secondary["forward_valid"][index])
                backward_mask[index] = bool(secondary["backward_valid"][index])
                source[index] = str(secondary["source"][index])
                status[index] = str(secondary["status"][index])
                anchor_id_by_sample[index] = secondary_anchor.anchor_id
                anchor_role_by_sample[index] = secondary_anchor.role
                mapping_reason[index] = (
                    "secondary_frame_quality_guarded"
                    if secondary["quality_override_mask"][index]
                    else "secondary_anchor_tracker"
                )
                tracking_rejection[index] = str(secondary["tracking_rejection"][index])
                secondary_anchor.result_positions.append(index)

    # A local track failure is repairable only after all selected anchor
    # directions have been preserved.  P0 retains its original bounded
    # internal-gap helper; P2 adds strictly local affine/homography, edge,
    # and outlier paths before falling back to that helper.
    if config.mapping_phase == "p2":
        repair = _timed_call(
            run_stats,
            "fixation_repair_p2",
            repair_fixation_phase2,
            segment.scene_gaze_xy,
            segment.timestamps,
            action_xy,
            direct_mask | forward_mask | backward_mask,
            source,
            _fixation_id=int(fixation_id),
            scene_size=(scene_meta.width, scene_meta.height),
            action_size=(action_meta.width, action_meta.height),
            config=config,
        )
        run_stats["affine_repair_samples"] = int(run_stats.get("affine_repair_samples", 0)) + int(repair.get("affine_repair_count", 0))
        run_stats["homography_repair_samples"] = int(run_stats.get("homography_repair_samples", 0)) + int(repair.get("homography_repair_count", 0))
        run_stats["outlier_repair_samples"] = int(run_stats.get("outlier_repair_samples", 0)) + int(repair.get("outlier_repair_count", 0))
    else:
        repair = _timed_call(
            run_stats,
            "fixation_repair_p0",
            repair_short_internal_gaps,
            segment.scene_gaze_xy,
            segment.timestamps,
            action_xy,
            direct_mask | forward_mask | backward_mask,
            source,
            _fixation_id=int(fixation_id),
            scene_size=(scene_meta.width, scene_meta.height),
            action_size=(action_meta.width, action_meta.height),
            max_gap_samples=config.max_internal_repair_gap_samples,
            max_gap_ms=config.max_internal_repair_gap_ms,
            max_scene_gaze_jump_norm=config.max_fixation_scene_gaze_jump_norm,
        )
    action_xy = repair["action_xy"]
    mapped_mask = repair["mapped_mask"]
    repaired_mask = repair["repaired_mask"]
    source = np.asarray(repair["mapping_source"], dtype=object)
    repair_method = repair["repair_method"]
    gap_type = repair["gap_type"]
    gap_length = repair["gap_length"]
    repair_reason = repair.get("repair_reason", np.full(n, "", dtype=object))
    outlier_repaired = repair.get("outlier_mask", np.zeros(n, dtype=bool))
    for repaired_index in np.flatnonzero(repaired_mask):
        status[repaired_index] = "REPAIRED"
        if not mapping_reason[repaired_index]:
            mapping_reason[repaired_index] = str(repair_reason[repaired_index]) or "bounded_fixation_repair"
    run_stats["repair_samples"] = int(run_stats.get("repair_samples", 0)) + int(repaired_mask.sum())

    # The backend supplies a candidate for every fixation sample, but never
    # hides which candidates lack evidence-backed geometry.  Final acceptance
    # is intentionally deferred to the user-facing visual review workflow.
    forced = _timed_call(
        run_stats,
        "fixation_review_completion",
        force_complete_fixation_candidates,
        segment.scene_gaze_xy,
        action_xy,
        repair["mapped_mask"],
        source,
        status,
        mapping_reason,
        _fixation_id=int(fixation_id),
        scene_size=(scene_meta.width, scene_meta.height),
        action_size=(action_meta.width, action_meta.height),
        fallback_mapping_confidence=config.fallback_mapping_confidence,
    )
    action_xy = forced["action_xy"]
    mapped_mask = forced["mapped_mask"]
    source = forced["mapping_source"]
    status = forced["mapping_status"]
    mapping_reason = forced["mapping_reason"]
    forced_mask = forced["forced_mask"]
    run_stats["forced_review_candidates"] = int(run_stats.get("forced_review_candidates", 0)) + int(forced_mask.sum())

    valid_input = ordered["valid_input"].to_numpy(dtype=bool)
    valid_gaze_count = int(valid_input.sum())
    candidate_output_mask = mapped_mask & np.isfinite(action_xy).all(axis=1)
    mapped_valid_mask = candidate_output_mask & valid_input
    low_confidence_mask = forced_mask | np.asarray(
        [_is_low_confidence_mapping(str(value)) for value in source], dtype=bool
    )
    evidence_valid_mask = mapped_valid_mask & ~low_confidence_mask
    mapped_candidate_count = int(mapped_valid_mask.sum())
    coverage = float(mapped_candidate_count / valid_gaze_count) if valid_gaze_count else 0.0
    repair_count = int(repaired_mask.sum())
    low_confidence_count = int((low_confidence_mask & valid_input).sum())
    if mapped_candidate_count == 0:
        fixation_status = "UNMAPPED"
    elif coverage >= 1.0 and low_confidence_count:
        fixation_status = "FULLY_MAPPED_LOW_CONFIDENCE"
    elif coverage >= 1.0 and repair_count:
        fixation_status = "FULLY_REPAIRED"
    elif coverage >= 1.0:
        fixation_status = "FULLY_MAPPED"
    elif low_confidence_count:
        fixation_status = "PARTIALLY_MAPPED_LOW_CONFIDENCE"
    else:
        fixation_status = "PARTIALLY_MAPPED"
    state = FixationMappingState(
        fixation_id=int(fixation_id),
        sample_indices=segment.sample_indices,
        anchor_indices=(anchor_positions[:1] + (secondary_anchor.result_positions[:1] if secondary_anchor is not None and secondary_anchor.result_positions else [])),
        action_xy=action_xy,
        direct_mask=direct_mask,
        forward_mask=forward_mask,
        backward_mask=backward_mask,
        repaired_mask=repaired_mask,
        mapping_source=[str(value) for value in source],
        mapping_status=[str(value) for value in status],
        coverage=coverage,
        status=fixation_status,
    )

    selected_anchors = [anchor]
    if secondary_anchor is not None:
        selected_anchors.append(secondary_anchor)
    anchor_by_id = {int(item.anchor_id): item for item in selected_anchors}
    secondary_positions = secondary_anchor.result_positions if secondary_anchor is not None else []
    accepted_anchor_positions = set(anchor_positions) | set(secondary_positions)

    for index, result in enumerate(results):
        result_anchor = anchor_by_id.get(int(anchor_id_by_sample[index]))
        action_frame_for_step = int(result["action_frame"])
        relative_step = action_frame_for_step - (min(valid_action_frames) if valid_action_frames else 0)
        is_low_confidence = bool(low_confidence_mask[index])
        if is_low_confidence:
            sample_mapping_confidence = float(config.fallback_mapping_confidence)
        elif direct_mask[index]:
            if int(anchor_id_by_sample[index]) == int(anchor.anchor_id):
                sample_mapping_confidence = _bounded_confidence(selected_transfer.match_confidence, 0.8)
            elif secondary_transfer is not None:
                sample_mapping_confidence = _bounded_confidence(secondary_transfer.match_confidence, 0.7)
            else:
                sample_mapping_confidence = 0.7
        elif mapped_valid_mask[index]:
            sample_mapping_confidence = _bounded_confidence(track_confidence[index], 0.6)
        else:
            sample_mapping_confidence = 0.0
        result.update(
            {
                "analysis_source_id": config.analysis_source_id,
                "selected_anchor_count": len(selected_anchors),
                "anchor_role": str(anchor_role_by_sample[index]),
                "anchor_scene_frame": int(result_anchor.scene_frame) if result_anchor is not None else -1,
                "anchor_action_frame": int(result_anchor.action_frame) if result_anchor is not None else -1,
                "anchor_quality_status": "VALID_FIXATION_ANCHOR",
                "anchor_id": int(anchor_id_by_sample[index]),
                "keyframe_status": "accepted" if index in accepted_anchor_positions else "held",
                "mapping_source": str(source[index]) if candidate_output_mask[index] else "UNMAPPED",
                "mapping_status": str(status[index]) if candidate_output_mask[index] else (str(gap_type[index]) if gap_type[index] else "UNMAPPED"),
                "mapping_reason": str(mapping_reason[index]) if mapping_reason[index] else (str(tracking_rejection[index]) if tracking_rejection[index] else ""),
                "confidence_level": "VERY_LOW" if is_low_confidence else ("HIGH" if direct_mask[index] else ("MEDIUM" if mapped_valid_mask[index] and not repaired_mask[index] else ("LOW" if repaired_mask[index] else "UNAVAILABLE"))),
                "mapping_confidence": sample_mapping_confidence,
                "manual_review_required": is_low_confidence,
                "evidence_backed": bool(evidence_valid_mask[index]),
                "candidate_available": bool(candidate_output_mask[index]),
                "mapping_method": str(source[index]).lower() if candidate_output_mask[index] else "unmapped",
                "tracking_quality": "fallback" if is_low_confidence else ("accepted" if mapped_valid_mask[index] and not repaired_mask[index] else ("repaired" if repaired_mask[index] else "rejected")),
                "tracking_rejection_reason": tracking_rejection[index],
                "repair_method": str(repair_method[index]),
                "repair_reason": str(repair_reason[index]),
                "gap_type": str(gap_type[index]),
                "gap_length_samples": int(gap_length[index]),
                "outlier_repaired": bool(outlier_repaired[index]),
                "forward_track_confidence": safe_float(forward_confidence[index]),
                "backward_track_confidence": safe_float(backward_confidence[index]),
                "forward_action_gaze_x": safe_float(forward_xy[index, 0]),
                "forward_action_gaze_y": safe_float(forward_xy[index, 1]),
                "backward_action_gaze_x": safe_float(backward_xy[index, 0]),
                "backward_action_gaze_y": safe_float(backward_xy[index, 1]),
                "forward_backward_error_px": safe_float(fb_error_by_sample[index]),
                "forward_backward_consistent": bool(
                    np.isfinite(fb_error_by_sample[index])
                    and fb_error_by_sample[index] <= config.cotracker_max_fb_error_px
                ),
                "track_confidence": safe_float(track_confidence[index]),
                "track_confidence_raw": safe_float(track_confidence[index]),
                "track_step_px": safe_float(
                    track_step_by_frame[relative_step]
                    if track_step_by_frame is not None
                    and valid_action_frames
                    and 0 <= relative_step < len(track_step_by_frame)
                    else float("nan")
                ),
                "match_confidence": (selected_transfer.match_confidence if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.match_confidence if direct_mask[index] and secondary_transfer is not None else safe_float(track_confidence[index]))),
                "local_match_count": (selected_transfer.local_match_count if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.local_match_count if direct_mask[index] and secondary_transfer is not None else 0)),
                "local_inlier_count": (selected_transfer.local_inlier_count if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.local_inlier_count if direct_mask[index] and secondary_transfer is not None else 0)),
                "local_residual_norm": (selected_transfer.local_residual_norm if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.local_residual_norm if direct_mask[index] and secondary_transfer is not None else float("nan"))),
                "nearest_match_distance": (selected_transfer.nearest_match_distance if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.nearest_match_distance if direct_mask[index] and secondary_transfer is not None else float("nan"))),
                "local_match_radius_used": (selected_transfer.local_match_radius_used if direct_mask[index] and int(anchor_id_by_sample[index]) == int(anchor.anchor_id) else (secondary_transfer.local_match_radius_used if direct_mask[index] and secondary_transfer is not None else float("nan"))),
                "valid": bool(mapped_valid_mask[index]),
            }
        )
        if candidate_output_mask[index]:
            result["action_gaze_x"] = float(action_xy[index, 0])
            result["action_gaze_y"] = float(action_xy[index, 1])
            result["action_gaze_x_raw"] = float(action_xy[index, 0])
            result["action_gaze_y_raw"] = float(action_xy[index, 1])
            result["transfer_source"] = _compat_transfer_source(str(source[index]))
        else:
            result["action_gaze_x"] = float("nan")
            result["action_gaze_y"] = float("nan")
            result["action_gaze_x_raw"] = float("nan")
            result["action_gaze_y_raw"] = float("nan")
            result["transfer_source"] = "invalid"
    summary = fixation_mapping_summary_row(results, state, candidate_count, len(selected_anchors), anchor, anchors=selected_anchors)
    return results, summary, anchor_id
