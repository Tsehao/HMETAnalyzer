"""Sample-wise gaze-transfer mapping with bounded fixation-local controls.

The implementation follows ``fixation_centric_gaze_transfer_v2_plan.md``:

    scene gaze -> all-frame fixation quality scan -> ranked MASt3R anchor
    retries -> independent anchor-centred forward/backward CoTracker passes
    -> explicit merge -> bounded local repair -> fixation completeness report

P2 is opt-in (``--phase p2``) and adds only need-driven secondary anchors,
strictly local affine/RANSAC homography repair, bounded edge repair, and
obvious isolated-outlier repair.  ``--phase p0`` preserves the P0 path.

This is an offline validation script.  It keeps the source data read-only and
writes all derived files below the requested output directory.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
import time
import traceback
from collections import Counter
from pathlib import Path
from threading import Lock
from typing import (
    TYPE_CHECKING,
    Any,
    Optional,
)
import cv2
import numpy as np
import pandas as pd
import torch

if TYPE_CHECKING:  # annotations only; keeps sync_interfaces out of the runtime import graph
    from headgaze_v01.application.sync_interfaces import (
        CorrespondenceMatcher,
        MatcherFactory,
        PointTracker,
        TrackerFactory,
    )

from headgaze_v01.application.cuda_memory_policy import (
    build_cuda_memory_plan,
    build_sync_cuda_workload,
    degrade_sync_memory_plan,
)
from headgaze_v01.infrastructure.cuda_memory import (
    cuda_admission_slot,
    probe_cuda_memory,
    record_cuda_stage,
    release_cuda_temporaries,
)
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    load_frame_sync_map,
    validate_alignment_media_metadata,
)

from headgaze_v01.application.gaze_transfer._shared import (
    _capture_run_resource_metrics,
    _timed_call,
    find_file,
    raise_if_cancelled,
    report_progress,
    utc_now,
)
from headgaze_v01.application.gaze_transfer.cotracker_runner import CoTrackerRunner
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    cotracker_required_for_mode,
    mapping_algorithm_name,
    validate_mapping_mode_config,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_samplewise import (
    map_fixation_samplewise,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping_v2 import map_fixation_v2
from headgaze_v01.application.gaze_transfer.frame_quality import (
    calibrate_sharpness_thresholds,
    detect_imu_motion_intervals,
)
from headgaze_v01.application.gaze_transfer.frame_grays import GrayFrameStore
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _FRAME_READER_DEFAULTS,
    _prune_frame_cache,
    load_video_meta,
    load_video_timestamps,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.inputs import (
    load_samples,
    update_action_frame_mapping,
    update_action_frame_mapping_affine,
    update_action_frame_mapping_from_frame_sync_map,
)
from headgaze_v01.application.gaze_transfer.logging_io import (
    _flush_execution_timing,
    _write_execution_timing,
    build_fixation_summary,
    CsvLogger,
    write_report,
)
from headgaze_v01.application.gaze_transfer.mast3r_matcher import Mast3RMatcher
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    CorrespondenceSet,
    FrameQuality,
    HeadMotionMetrics,
    PipelineCancelled,
)
from headgaze_v01.application.gaze_transfer.visualization import (
    build_frame_annotations,
    make_qa_contact_sheet,
    render_video,
)


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------


def torch_runtime_info() -> dict[str, Any]:
    """Describe the installed PyTorch without touching CUDA APIs that raise on CPU builds."""
    info: dict[str, Any] = {
        "torch_version": str(getattr(torch, "__version__", "")),
        "torch_cuda_version": str(getattr(getattr(torch, "version", None), "cuda", None) or ""),
    }
    try:
        info["cuda_built"] = bool(torch.backends.cuda.is_built())
    except Exception as exc:  # very old or stripped builds
        info["cuda_built"] = False
        info["cuda_built_error"] = f"{type(exc).__name__}: {exc}"
    try:
        info["cuda_available"] = bool(info["cuda_built"] and torch.cuda.is_available())
    except Exception as exc:
        info["cuda_available"] = False
        info["cuda_available_error"] = f"{type(exc).__name__}: {exc}"
    info["build"] = "cuda" if info["cuda_built"] else "cpu"
    return info


def apply_cpu_runtime_guard(config: Config, device: str, logger: CsvLogger) -> None:
    """On a CPU device (no NVIDIA GPU or the CPU build of PyTorch) switch off every
    CUDA-only option before any model loads: FP16 MASt3R, CoTracker mixed precision
    and CUDA correspondence matching. Each change is logged."""
    if str(device).startswith("cuda"):
        return
    changed: dict[str, Any] = {}
    if str(getattr(config, "mast3r_precision", "fp32")).strip().lower() != "fp32":
        changed["mast3r_precision"] = (config.mast3r_precision, "fp32")
        config.mast3r_precision = "fp32"
    if bool(getattr(config, "cotracker_mixed_precision", False)):
        changed["cotracker_mixed_precision"] = (True, False)
        config.cotracker_mixed_precision = False
    if str(getattr(config, "mast3r_match_device", "cpu")).strip().lower() == "cuda":
        changed["mast3r_match_device"] = ("cuda", "cpu")
        config.mast3r_match_device = "cpu"
    if changed:
        logger.log(
            "runtime",
            "No CUDA device: CUDA-only options switched to CPU settings (FP32)",
            status="fallback",
            device=device,
            changed=changed,
        )


def select_device(requested: str) -> str:
    requested = str(requested or "auto").strip().lower()
    if requested != "auto":
        if requested == "cuda" and not torch_runtime_info()["cuda_built"]:
            raise RuntimeError(
                "CUDA was requested, but the installed PyTorch is the CPU build. "
                "Use device Auto or CPU, or install the CUDA build of PyTorch in Settings."
            )
        if requested == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("Requested CUDA but torch.cuda.is_available() is False")
        if requested == "mps" and not torch.backends.mps.is_available():
            raise RuntimeError("Requested MPS but torch.backends.mps.is_available() is False")
        return requested
    if torch_runtime_info()["cuda_available"]:
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


# Modes whose fixation mapper exports paired control snapshots, so the
# separate post-fixation stage can give saccade/unknown samples coordinates.
POSTFIXATION_CONTROL_EXPORT_MODES = frozenset({"keyframe_mast3r", "cross_fixation_keyframe_mast3r"})


def run_pipeline(
    config: Config,
    *,
    matcher_factory: Optional[MatcherFactory] = None,
    tracker_factory: Optional[TrackerFactory] = None,
) -> int:
    """Run the selected bounded gaze mapping policy."""
    validate_mapping_mode_config(config)
    run_started_at = time.perf_counter()
    config.output_dir.mkdir(parents=True, exist_ok=True)
    logger = CsvLogger(config.output_dir)
    logical_processors = max(1, int(os.cpu_count() or 1))
    requested_reserve = max(0, int(config.cpu_reserve_logical_processors))
    reserved_logical_processors = min(requested_reserve, max(0, logical_processors - 1))
    cpu_worker_budget = max(1, logical_processors - reserved_logical_processors)
    opencv_threads = min(2, max(1, cpu_worker_budget - 1))
    torch_threads = max(1, cpu_worker_budget - opencv_threads)
    try:
        torch.set_num_threads(torch_threads)
    except Exception:
        pass
    try:
        # This pipeline submits one independent CPU prefetch task at a time;
        # parallelizing independent eager operators would only oversubscribe.
        torch.set_num_interop_threads(1)
    except Exception:
        pass
    try:
        cv2.setNumThreads(opencv_threads)
    except Exception:
        pass
    cpu_parallelism = {
        "logical_processors": logical_processors,
        "requested_reserved_logical_processors": requested_reserve,
        "reserved_from_library_worker_budget": reserved_logical_processors,
        "library_worker_budget": cpu_worker_budget,
        "torch_intraop_threads": int(torch.get_num_threads()),
        "torch_interop_threads": int(torch.get_num_interop_threads()),
        "opencv_threads": int(cv2.getNumThreads()),
        "process_affinity_pinned": False,
    }
    frame_readers: dict[str, VideoFrameReader] = {}
    cotracker_prefetch_executor: Optional[ThreadPoolExecutor] = None
    mast3r: Optional[CorrespondenceMatcher] = None
    cotracker: Optional[PointTracker] = None
    admission_stack = ExitStack()
    admission_stack.enter_context(cuda_admission_slot("sync_gaze_transfer"))
    run_stats: dict[str, Any] = {
        "algorithm": mapping_algorithm_name(config.mapping_mode, config.mapping_phase),
        "mapping_mode": str(config.mapping_mode),
        "device": "unknown",
        "analysis_source_id": config.analysis_source_id,
        "cotracker_available": False,
        "cpu_parallelism": cpu_parallelism,
        "mast3r_keyframe_attempts": 0,
        "mast3r_keyframe_successes": 0,
        "mast3r_keyframe_failures": 0,
        "keyframe_quality_rejections": 0,
        "correspondence_counts": [],
        "fixation_quality_scans": 0,
        "cross_fixation_seed_attempts": 0,
        "cross_fixation_seed_successes": 0,
        "cross_fixation_seed_rejections": 0,
        "cross_fixation_propagation_attempts": 0,
        "cross_fixation_reused_samples": 0,
        "cross_fixation_lk_frame_steps": 0,
        "cross_fixation_cache_entries": 0,
        "cross_fixation_rejection_counts": Counter(),
        "anchor_candidate_count": 0,
        "anchor_candidates_attempted": 0,
        "anchor_retries": 0,
        "anchor_successes": 0,
        "anchor_failures": 0,
        "anchor_quality_rejections": 0,
        "cotracker_attempts": 0,
        "cotracker_successes": 0,
        "cotracker_propagated_samples": 0,
        "cotracker_rejected_samples": 0,
        "cotracker_unavailable_fixations": 0,
        "repair_samples": 0,
        "secondary_anchor_candidates": 0,
        "secondary_quality_overrides": 0,
        "affine_repair_samples": 0,
        "homography_repair_samples": 0,
        "outlier_repair_samples": 0,
        "execution_timing_events": [],
        "samplewise_pair_count": 0,
        "samplewise_samples": 0,
        "samplewise_match_attempts": 0,
        "samplewise_match_successes": 0,
        "samplewise_match_failures": 0,
        "samplewise_refresh_reason_counts": Counter(),
        "samplewise_unmapped_samples": 0,
        "visual_control_fit_attempts": 0,
        "visual_control_fit_failures": 0,
        "visual_control_update_count": 0,
        "cotracker_control_attempts": 0,
        "cotracker_control_successes": 0,
        "cotracker_control_failures": 0,
        "cotracker_control_updated_samples": 0,
    }
    logger.log(
        "runtime_cpu_parallelism",
        "Configured CPU library thread budget",
        **cpu_parallelism,
    )
    checkpoint_path = config.output_dir / "checkpoints" / "run_status.json"
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_path.write_text(
        json.dumps({"status": "running", "started": utc_now(), "algorithm": run_stats["algorithm"]}, indent=2),
        encoding="utf-8",
    )
    previous_frame_reader_defaults = dict(_FRAME_READER_DEFAULTS)
    _FRAME_READER_DEFAULTS["read_ahead"] = max(0, int(config.video_read_ahead_frames))
    _FRAME_READER_DEFAULTS["hw_accel"] = bool(config.video_hw_accel)
    gray_store = GrayFrameStore(
        flow_max_side=int(config.keyframe_flow_max_side),
        limit_per_video=int(config.video_gray_cache_frames),
    )
    _FRAME_READER_DEFAULTS["gray_store"] = gray_store if gray_store.limit > 0 else None
    try:
        raise_if_cancelled(config, "startup")
        report_progress(config, "load_inputs", 8.0, "sync.gaze_transfer_load_inputs")
        scene_path = config.scene_video_path or find_file(config.input_dir, ["sceneview.mp4"])
        action_path = config.action_video_path or find_file(config.input_dir, ["actionview.mp4", "sceneaction.mp4"])
        canonical_input = config.canonical_input
        if canonical_input is None:
            gaze_path = find_file(config.input_dir, ["gaze_data.csv"])
            event_path = find_file(config.input_dir, ["rawGazeDataOnScene.csv", "rawGazeDataOnScence.csv"])
            video_timestamp_path = find_file(config.input_dir, ["video_timestamp.csv"])
            scene_ts, _ = load_video_timestamps(video_timestamp_path)
        else:
            # Canonical input carries exact sample IDs, selected event
            # membership, and frame-derived scene media time.  No legacy CSV
            # or session-clock inference is involved in this branch.
            gaze_path = Path(str(canonical_input["canonical_gaze_path"]))
            event_path = None
            video_timestamp_path = None
            scene_ts = np.asarray([0], dtype=np.int64)
        scene_meta = load_video_meta(scene_path)
        action_meta = load_video_meta(action_path)
        logger.log(
            "load_video_metadata",
            "Loaded scene/action video metadata",
            input_file=str(config.input_dir),
            scene_video=str(scene_path),
            action_video=str(action_path),
            scene_fps=scene_meta.fps,
            action_fps=action_meta.fps,
            scene_frames=scene_meta.frame_count,
            action_frames=action_meta.frame_count,
        )
        sharpness_calibration = _timed_call(
            run_stats,
            "sharpness_calibration",
            calibrate_sharpness_thresholds,
            scene_meta,
            action_meta,
            config,
        )
        config.sharpness_threshold_by_path.clear()
        config.sharpness_threshold_by_path.update(
            {key: float(info["threshold"]) for key, info in sharpness_calibration.items()}
        )
        run_stats["sharpness_calibration"] = sharpness_calibration
        logger.log(
            "sharpness_calibration",
            "Calibrated keyframe sharpness gates",
            mode=str(config.keyframe_sharpness_threshold_mode),
            scene_threshold=config.sharpness_threshold_by_path.get(str(scene_meta.path)),
            action_threshold=config.sharpness_threshold_by_path.get(str(action_meta.path)),
        )
        samples, input_stats = load_samples(
            config.input_dir,
            scene_meta,
            video_timestamp_path,
            gaze_path,
            event_path,
            config,
            logger,
            canonical_input=canonical_input,
        )
        raise_if_cancelled(config, "input loading")
        timestamp_scale = float(input_stats["timestamp_scale_raw_per_sec"])
        frame_sync_map: FrameSyncMap | None = None
        if config.frame_sync_map_path is not None:
            frame_sync_map = load_frame_sync_map(config.frame_sync_map_path)
            validate_alignment_media_metadata(
                frame_sync_map,
                scene_fps=scene_meta.fps,
                action_fps=action_meta.fps,
                scene_frame_count=scene_meta.frame_count,
                action_frame_count=action_meta.frame_count,
                expected_scene_fps=float(config.frame_sync_expected_scene_fps or 0.0),
                expected_action_fps=float(config.frame_sync_expected_action_fps or 0.0),
                expected_scene_frame_count=int(config.frame_sync_expected_scene_frame_count or 0),
                expected_action_frame_count=int(config.frame_sync_expected_action_frame_count or 0),
                frame_index_base=int(config.frame_sync_frame_index_base),
            )
            update_action_frame_mapping_from_frame_sync_map(samples, frame_sync_map)
            logger.log(
                "temporal_mapping",
                "Applied explicitly selected exact scene-frame map",
                frame_sync_map_sha256=frame_sync_map.sha256,
                mapped_rows=len(samples),
                out_of_range_action_rows=int(
                    ((samples["action_frame"] < 0) | (samples["action_frame"] >= action_meta.frame_count)).sum()
                ),
            )
        elif config.action_time_scale is not None and config.action_time_intercept_sec is not None:
            update_action_frame_mapping_affine(
                samples,
                int(scene_ts[0]),
                action_meta,
                config.action_time_scale,
                config.action_time_intercept_sec,
                timestamp_scale,
            )
            logger.log(
                "temporal_mapping",
                "Applied accepted motion-DTW affine scene-to-action time map",
                alpha=float(config.action_time_scale),
                beta_sec=float(config.action_time_intercept_sec),
            )
        else:
            update_action_frame_mapping(
                samples,
                int(scene_ts[0]),
                action_meta,
                config.action_time_offset_sec,
                timestamp_scale,
            )
            logger.log(
                "temporal_mapping",
                "Applied legacy fixed-offset mapping (standalone script mode)",
                offset_sec=float(config.action_time_offset_sec),
                status="warning",
            )
        report_progress(config, "temporal_mapping", 15.0, "sync.gaze_transfer_temporal_mapping")
        raise_if_cancelled(config, "temporal mapping")

        if config.max_fixations > 0:
            keep = (samples["fixation_id"] > 0) & (samples["fixation_id"] <= config.max_fixations)
            samples = samples[keep].copy()
            logger.log(
                "subset",
                f"Restricted run to first {config.max_fixations} fixation runs",
                rows=len(samples),
                status="warning",
            )
        if config.fixation_ids is not None:
            requested_ids = sorted(config.fixation_ids)
            available_ids = set(int(value) for value in samples["fixation_id"].unique() if int(value) > 0)
            missing_ids = [value for value in requested_ids if value not in available_ids]
            samples = samples[samples["fixation_id"].isin(config.fixation_ids)].copy()
            if samples.empty:
                raise ValueError(f"None of the requested fixation IDs are present: {requested_ids}")
            logger.log(
                "subset",
                "Restricted run to requested fixation IDs",
                rows=len(samples),
                fixation_ids=requested_ids,
                missing_fixation_ids=missing_ids,
                status="warning" if missing_ids else "ok",
            )

        runtime_info = torch_runtime_info()
        run_stats["torch_runtime"] = runtime_info
        device = select_device(config.device)
        run_stats["device"] = device
        run_stats["cotracker_required_by_mode"] = bool(cotracker_required_for_mode(config))
        logger.log("runtime", "Selected inference device", device=device, **runtime_info)
        apply_cpu_runtime_guard(config, device, logger)
        initial_cuda_snapshot = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        cotracker_needed = cotracker_required_for_mode(config)
        sync_workload = build_sync_cuda_workload(
            requested_device=str(config.device),
            resolved_device=str(device),
            scene_width=int(scene_meta.width),
            scene_height=int(scene_meta.height),
            action_width=int(action_meta.width),
            action_height=int(action_meta.height),
            scene_fps=float(scene_meta.fps),
            enable_cotracker=bool(cotracker_needed),
            requested_mast3r_size=int(config.mast3r_size),
            requested_mast3r_match_device=str(config.mast3r_match_device),
            requested_cotracker_max_side=int(config.cotracker_input_max_side),
            requested_cotracker_window_sec=float(getattr(config, "cotracker_window_sec", 1.6)),
        )
        memory_plan = build_cuda_memory_plan(initial_cuda_snapshot, sync_workload)
        cuda_stage_diagnostics: list[dict[str, Any]] = []
        run_stats["cuda_memory_snapshot_initial"] = initial_cuda_snapshot.to_dict()
        run_stats["cuda_memory_plan_initial"] = memory_plan.to_dict()
        run_stats["cuda_memory_plan_final"] = memory_plan.to_dict()
        run_stats["cuda_stage_diagnostics"] = cuda_stage_diagnostics
        if str(device).startswith("cuda") and torch.cuda.is_available():
            try:
                # One coarse boundary for run peak-memory accounting.
                torch.cuda.synchronize(device)
                torch.cuda.reset_peak_memory_stats(device)
            except Exception as exc:
                run_stats["gpu_peak_memory_error"] = f"{type(exc).__name__}: {exc}"
        if str(device).startswith("cuda") and not memory_plan.can_initialize_required:
            raise RuntimeError(f"[CUDA_VRAM_INSUFFICIENT] {memory_plan.reason_message}")

        make_matcher: MatcherFactory = Mast3RMatcher if matcher_factory is None else matcher_factory
        mast3r_stage_before = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        mast3r_stage_started = time.perf_counter()
        try:
            mast3r = _timed_call(
                run_stats,
                "mast3r_model_init",
                make_matcher,
                config,
                logger,
                device,
                memory_plan=memory_plan,
            )
        except TypeError:
            mast3r = _timed_call(
                run_stats,
                "mast3r_model_init",
                make_matcher,
                config,
                logger,
                device,
            )
        mast3r_stage_after = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        cuda_stage_diagnostics.append(
            record_cuda_stage(
                "mast3r_init",
                before=mast3r_stage_before,
                after=mast3r_stage_after,
                elapsed_sec=time.perf_counter() - mast3r_stage_started,
                input_meta={"correspondence_device": getattr(mast3r, "correspondence_device", "cpu")},
            )
        )
        run_stats["mast3r_correspondence_device"] = mast3r.correspondence_device
        raise_if_cancelled(config, "MASt3R initialization")
        make_tracker: TrackerFactory = CoTrackerRunner if tracker_factory is None else tracker_factory
        cotracker_stage_before = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        cotracker_stage_started = time.perf_counter()
        try:
            cotracker = _timed_call(
                run_stats,
                "cotracker_model_init",
                make_tracker,
                config,
                logger,
                device,
                memory_plan=memory_plan,
            )
        except TypeError:
            cotracker = _timed_call(
                run_stats,
                "cotracker_model_init",
                make_tracker,
                config,
                logger,
                device,
            )
        init_oom_degraded = bool(getattr(cotracker, "init_oom_degraded", False))
        if init_oom_degraded:
            degraded_plan = degrade_sync_memory_plan(
                memory_plan,
                stage="cotracker_init",
                reason=str(getattr(cotracker, "reason", "cuda_oom")),
            )
            if degraded_plan is not None:
                memory_plan = degraded_plan
            if hasattr(mast3r, "memory_plan"):
                mast3r.memory_plan = memory_plan
            if hasattr(cotracker, "memory_plan"):
                cotracker.memory_plan = memory_plan
            run_stats["cuda_memory_plan_final"] = memory_plan.to_dict()
        cotracker_stage_after = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        cuda_stage_diagnostics.append(
            record_cuda_stage(
                "cotracker_init",
                before=cotracker_stage_before,
                after=cotracker_stage_after,
                elapsed_sec=time.perf_counter() - cotracker_stage_started,
                degraded=init_oom_degraded,
                fallback_action="disable_cotracker" if init_oom_degraded else None,
            )
        )
        raise_if_cancelled(config, "CoTracker initialization")
        run_stats["cotracker_available"] = cotracker.available
        if config.mapping_mode == "visual_control_cotracker" and not cotracker.available:
            raise RuntimeError(
                "visual_control_cotracker mode could not initialize CoTracker: "
                f"{getattr(cotracker, 'reason', None) or 'model unavailable'}"
            )
        report_progress(config, "model_init", 25.0, "sync.gaze_transfer_model_ready")
        keyframe_mode = str(config.mapping_mode) in {"keyframe_mast3r", "cross_fixation_keyframe_mast3r"}
        if cotracker.available or keyframe_mode:
            cotracker_prefetch_executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="sync-cpu-prefetch",
            )

        results: list[dict[str, Any]] = []
        fixation_summaries: list[dict[str, Any]] = []
        postfixation_control_snapshots: list[dict[str, Any]] = []
        next_anchor_id = 1
        correspondence_cache: dict[tuple[int, int], CorrespondenceSet] = {}
        quality_cache: dict[tuple[str, int], FrameQuality] = {}
        motion_cache: dict[tuple[str, int], HeadMotionMetrics] = {}
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]] = {}
        imu_motion_intervals = detect_imu_motion_intervals(
            config.input_dir,
            sd_threshold=float(getattr(config, "cross_fixation_imu_threshold_sd", 3.0)),
            scene_start_ns=getattr(scene_meta, "start_timestamp_ns", None),
            imu_path=getattr(config, "imu_path", None),
            imu_path_explicit=bool(getattr(config, "imu_path_explicit", False)),
        )
        if imu_motion_intervals:
            run_stats["imu_high_motion_intervals_count"] = len(imu_motion_intervals)
            logger.log(
                "imu_motion_detection",
                f"Detected {len(imu_motion_intervals)} high-motion intervals from IMU data (> {getattr(config, 'cross_fixation_imu_threshold_sd', 3.0):.1f} SD).",
                intervals_count=len(imu_motion_intervals),
            )
        cross_fixation_cache: list[dict[str, Any]] = []
        fixation_groups = list(samples[samples["fixation_id"] > 0].groupby("fixation_id", sort=True))
        processing_total = max(1, len(fixation_groups))
        for group_number, (fixation_id, group) in enumerate(fixation_groups, start=1):
            raise_if_cancelled(config, "fixation processing")
            fixation_mapper = (
                map_fixation_v2
                if str(config.mapping_mode) == "legacy_anchor_tracking"
                else map_fixation_samplewise
            )
            fixation_results, fixation_summary_row, next_anchor_id = _timed_call(
                run_stats,
                "fixation_mapping_total",
                fixation_mapper,
                int(fixation_id),
                group,
                scene_meta,
                action_meta,
                config,
                mast3r,
                cotracker,
                logger,
                run_stats,
                correspondence_cache,
                quality_cache,
                motion_cache,
                frame_cache,
                next_anchor_id,
                frame_readers,
                cotracker_prefetch_executor,
                cross_fixation_cache,
                imu_intervals=imu_motion_intervals,
                _fixation_id=int(fixation_id),
                _event_kind="total",
                _timing_details={"sample_count": int(len(group))},
            )
            results.extend(fixation_results)
            control_snapshot = fixation_summary_row.pop("_postfixation_visual_controls", None)
            if control_snapshot is not None:
                postfixation_control_snapshots.append(control_snapshot)
            fixation_summaries.append(fixation_summary_row)
            run_stats.setdefault("fixation_status_counts", Counter())
            run_stats["fixation_status_counts"][fixation_summary_row["status"]] += 1
            _prune_frame_cache(frame_cache, max_frames_per_source=2)
            report_progress(
                config,
                "transfer",
                25.0 + 50.0 * group_number / processing_total,
                "sync.gaze_transfer_transfer",
            )
        frame_cache.clear()
        for runner_obj in (mast3r, cotracker):
            runner_plan = getattr(runner_obj, "memory_plan", None)
            if runner_plan is not None and runner_plan.degraded:
                memory_plan = runner_plan
            runner_diags = getattr(runner_obj, "stage_diagnostics", None)
            if runner_diags:
                cuda_stage_diagnostics.extend(runner_diags)
        run_stats["cuda_memory_plan_final"] = memory_plan.to_dict()
        run_stats["mast3r_correspondence_device"] = mast3r.correspondence_device
        close_matcher = getattr(mast3r, "close", None)
        if callable(close_matcher):
            close_matcher()
        metrics_reader = getattr(mast3r, "runtime_metrics", None)
        if callable(metrics_reader):
            run_stats.update(metrics_reader())

        _write_execution_timing(config.output_dir, run_stats)
        runtime_execution_metrics = {
            "schema_version": 1,
            "mapping_mode": str(config.mapping_mode),
            "device": str(run_stats.get("device", device)),
            "cuda_memory_plan_initial": run_stats.get("cuda_memory_plan_initial"),
            "cuda_memory_plan_final": run_stats.get("cuda_memory_plan_final"),
            "mast3r_weight_residency": run_stats.get("mast3r_weight_residency", "unknown"),
            "mast3r_residency_decision": run_stats.get("mast3r_residency_decision", {}),
            "mast3r_model_parameter_bytes": run_stats.get("mast3r_model_parameter_bytes", 0),
            "mast3r_correspondence_device": run_stats.get("mast3r_correspondence_device", "unknown"),
            "mast3r_match_invocations": run_stats.get("mast3r_match_invocations", 0),
            "mast3r_resident_fallback_count": run_stats.get("mast3r_resident_fallback_count", 0),
            "mast3r_resident_cleanup_count": run_stats.get("mast3r_resident_cleanup_count", 0),
            "mast3r_resident_cleanup_seconds": run_stats.get("mast3r_resident_cleanup_seconds", 0.0),
            "mast3r_resident_last_cleanup_reason": run_stats.get("mast3r_resident_last_cleanup_reason"),
            "mast3r_close_cleanup_seconds": run_stats.get("mast3r_close_cleanup_seconds", 0.0),
            "mast3r_view_prefetch": {
                "enabled": bool(getattr(config, "enable_mast3r_view_prefetch", True))
                and str(config.mapping_mode) == "keyframe_mast3r",
                "queued": run_stats.get("mast3r_view_prefetch_queued", 0),
                "consumed": run_stats.get("mast3r_view_prefetch_consumed", 0),
                "on_demand": run_stats.get("mast3r_view_prefetch_on_demand", 0),
                "discarded": run_stats.get("mast3r_view_prefetch_discarded", 0),
                "cancelled": run_stats.get("mast3r_view_prefetch_cancelled", 0),
                "failed": run_stats.get("mast3r_view_prefetch_failed", 0),
                "frame_cache_misses": run_stats.get("mast3r_view_prefetch_cache_miss", 0),
                "wait_seconds": run_stats.get("mast3r_view_prefetch_wait_seconds", 0.0),
                "discard_wait_seconds": run_stats.get("mast3r_view_prefetch_discard_wait_seconds", 0.0),
                "prepare_seconds": run_stats.get("mast3r_view_prefetch_prepare_seconds", 0.0),
            },
            "cuda_stage_diagnostics": run_stats.get("cuda_stage_diagnostics", []),
            "execution_timing_summary": run_stats.get("execution_timing_summary", {}),
        }
        metrics_path = config.output_dir / "runtime_execution_metrics.json"
        metrics_path.write_text(
            json.dumps(runtime_execution_metrics, indent=2, ensure_ascii=False, allow_nan=True),
            encoding="utf-8",
        )
        run_stats["runtime_execution_metrics_path"] = str(metrics_path)
        result_table = pd.DataFrame(results)
        raise_if_cancelled(config, "result table generation")
        if result_table.empty:
            raise RuntimeError("No fixation result rows were generated")
        # P0 deliberately preserves per-sample trajectories.  The old rolling
        # median was removed from the analytical columns because it erased
        # fixation-internal microsaccade/gaze variation and hid repairs.
        result_table["valid"] = result_table["valid"].astype(bool)
        result_table = result_table.sort_values("sample_id").reset_index(drop=True)
        if str(config.mapping_mode) in POSTFIXATION_CONTROL_EXPORT_MODES:
            control_export = {
                "schema": "hmet-postfixation-visual-controls/v1",
                "schema_version": 1,
                "source_artifact": "gaze_transfer_results.csv",
                "source_mapping_mode": str(config.mapping_mode),
                "stage": "post_fixation_control_snapshot_export",
                "selection_rule": "latest accepted finite paired-view control state at a mapped sample within each fixation",
                "fixation_mapping_changed": False,
                "control_snapshots": postfixation_control_snapshots,
            }
            (config.output_dir / "post_fixation_visual_controls.json").write_text(
                json.dumps(control_export, indent=2, ensure_ascii=False, allow_nan=False),
                encoding="utf-8",
            )
        fixation_summary = build_fixation_summary(result_table)
        fixation_mapping_summary = pd.DataFrame(fixation_summaries)
        report_progress(config, "result_table", 77.0, "sync.gaze_transfer_result_table")
        result_table.to_csv(config.output_dir / "gaze_transfer_results.csv", index=False)
        fixation_summary.to_csv(config.output_dir / "fixation_summary.csv", index=False)
        fixation_mapping_summary.to_csv(config.output_dir / "fixation_mapping_summary.csv", index=False)
        counts = run_stats["correspondence_counts"]
        run_stats["correspondence_median"] = float(np.median(counts)) if counts else float("nan")
        run_stats["correspondence_min"] = float(np.min(counts)) if counts else float("nan")
        run_stats["correspondence_max"] = float(np.max(counts)) if counts else float("nan")
        if isinstance(run_stats.get("fixation_status_counts"), Counter):
            run_stats["fixation_status_counts"] = dict(run_stats["fixation_status_counts"])
        if isinstance(run_stats.get("samplewise_refresh_reason_counts"), Counter):
            run_stats["samplewise_refresh_reason_counts"] = dict(run_stats["samplewise_refresh_reason_counts"])

        provenance = {
            "schema": "gaze-transfer-provenance/v2",
            "algorithm": run_stats["algorithm"],
            "mapping_mode": str(config.mapping_mode),
            "mapping_phase": config.mapping_phase,
            "sharpness_calibration": run_stats.get("sharpness_calibration", {}),
            "generated": utc_now(),
            "analysis_source_id": config.analysis_source_id,
            "input_dir": str(config.input_dir),
            "source_files": {
                "gaze": str(gaze_path),
                "events": str(event_path),
                "video_timestamp": str(video_timestamp_path),
                "scene_video": str(scene_path),
                "action_video": str(action_path),
            },
            "source_read_only": True,
            "output_dir": str(config.output_dir),
            "temporal_map": {
                "kind": (
                    "frame_sync_map_exact_scene_frame_lookup"
                    if frame_sync_map is not None
                    else "accepted_affine_scene_to_action"
                ),
                "alpha": (
                    config.action_time_scale if config.action_time_scale is not None else 1.0
                ) if frame_sync_map is None else None,
                "beta_sec": (
                    config.action_time_intercept_sec
                    if config.action_time_intercept_sec is not None
                    else config.action_time_offset_sec
                ) if frame_sync_map is None else None,
                "timestamp_scale_raw_per_sec": timestamp_scale,
                "frame_sync_map": (
                    {
                        "snapshot_path": str(config.frame_sync_map_path),
                        "sha256": frame_sync_map.sha256,
                        "row_count": len(frame_sync_map.rows),
                    }
                    if frame_sync_map is not None
                    else None
                ),
            },
            "scene_video": {
                "fps": scene_meta.fps,
                "width": scene_meta.width,
                "height": scene_meta.height,
                "frame_count": scene_meta.frame_count,
            },
            "action_video": {
                "fps": action_meta.fps,
                "width": action_meta.width,
                "height": action_meta.height,
                "frame_count": action_meta.frame_count,
            },
            "models": {
                "mast3r_weights": str(config.mast3r_weights) if config.mast3r_weights else None,
                "cotracker_weights": str(config.cotracker_weights) if config.cotracker_weights else None,
                "device": device,
                "cotracker_available": bool(cotracker.available),
                # Matching settings change the mapped coordinates; recorded per run
                # (the algorithm name stays stable so earlier runs remain valid sources).
                "mast3r_matching": {
                    "input_size": int(config.mast3r_size),
                    "precision_requested": str(config.mast3r_precision),
                    "precision_used": str(getattr(mast3r, "precision", config.mast3r_precision)),
                    "descriptor_subsample": int(config.mast3r_subsample),
                },
            },
            "runtime": {
                "output_profile": str(config.output_profile),
                "mapping_mode": str(config.mapping_mode),
                "enable_cotracker": bool(config.enable_cotracker),
                "cotracker_required_by_mode": bool(cotracker_needed),
                "cotracker_mixed_precision": bool(config.cotracker_mixed_precision),
                "render_videos": bool(config.render_videos),
                "save_debug_frames": bool(config.save_debug_frames),
                "device": device,
                "mast3r_correspondence_device": mast3r.correspondence_device,
                "cpu_parallelism": cpu_parallelism,
                "cuda_memory_snapshot_initial": run_stats.get("cuda_memory_snapshot_initial"),
                "cuda_memory_plan_initial": run_stats.get("cuda_memory_plan_initial"),
                "cuda_memory_plan_final": run_stats.get("cuda_memory_plan_final"),
                "cuda_stage_diagnostics": run_stats.get("cuda_stage_diagnostics", []),
                "control_seed_policy": (
                    "highest_pair_quality_stable_sample_with_gaze_local_mast3r_support; bounded_by_max_anchor_candidates"
                    if config.mapping_mode == "visual_control_cotracker"
                    else "bounded_quality_ranked_shortlist; earliest_successful_seed_for_sequential_paired_lk"
                    if config.mapping_mode == "keyframe_mast3r"
                    else None
                ),
                "samplewise_reference_policy": (
                    "distinct_exact_frame_pair_per_fixation; every gaze sample gets its own local fit"
                    if config.mapping_mode == "samplewise_mast3r"
                    else "fixation_local_maSt3r_keyframe; paired_view_lk_checks; per_sample_local_fit; bounded_refresh_then_exact_pair_fallback"
                    if config.mapping_mode == "keyframe_mast3r"
                    else "highest_quality_stable_visual_control_seed; frame-local updates with bounded MASt3R refresh fallback"
                    if config.mapping_mode == "visual_control_cotracker"
                    else None
                ),
            },
            "selection": {
                "fixation_ids": sorted(config.fixation_ids) if config.fixation_ids else "all",
                "fixation_count": int(len(fixation_mapping_summary)),
                "result_rows": int(len(result_table)),
            },
            "phase2_config": {
                "max_fixation_anchor_count": int(config.max_fixation_anchor_count),
                "min_anchor_separation_samples": int(config.min_anchor_separation_samples),
                "max_edge_repair_samples": int(config.max_edge_repair_samples),
                "local_repair_radius_norm": float(config.local_repair_radius_norm),
                "local_affine_min_controls": int(config.local_affine_min_controls),
                "local_homography_min_controls": int(config.local_homography_min_controls),
                "local_homography_min_inliers": int(config.local_homography_min_inliers),
                "local_homography_ransac_threshold_norm": float(config.local_homography_ransac_threshold_norm),
                "max_secondary_quality_override_samples": int(config.max_secondary_quality_override_samples),
                "max_secondary_quality_override_ms": float(config.max_secondary_quality_override_ms),
                "outlier_threshold_px": float(config.outlier_threshold_px),
                "fallback_mapping_confidence": float(config.fallback_mapping_confidence),
                "fallback_policy": (
                    "none_fail_closed_unavailable_coordinate"
                    if config.mapping_mode != "legacy_anchor_tracking"
                    else "least_bad_anchor_then_normalized_projection_user_review"
                ),
            },
        }
        (config.output_dir / "mapping_provenance.json").write_text(
            json.dumps(provenance, indent=2, ensure_ascii=False, allow_nan=True),
            encoding="utf-8",
        )

        try:
            cv2.setNumThreads(max(opencv_threads, cpu_worker_budget // 2))
        except Exception:
            pass
        if config.render_videos:
            scene_annotations, action_annotations = build_frame_annotations(result_table)
            report_progress(config, "render_videos", 78.0, "sync.gaze_transfer_render_scene")
            render_progress_lock = Lock()
            scene_progress = 0.0
            action_progress = 0.0

            def on_render_progress(fraction: float, *, kind: str) -> None:
                nonlocal scene_progress, action_progress
                with render_progress_lock:
                    if kind == "scene":
                        scene_progress = fraction
                    else:
                        action_progress = fraction
                    combined_fraction = (scene_progress + action_progress) / 2.0
                    report_progress(
                        config,
                        "render_videos",
                        78.0 + 18.0 * combined_fraction,
                        "sync.gaze_transfer_render_action" if action_progress > scene_progress else "sync.gaze_transfer_render_scene",
                    )

            with ThreadPoolExecutor(max_workers=2) as executor:
                scene_render_future = executor.submit(
                    render_video,
                    scene_meta.path,
                    config.output_dir / "scene_fixation_overlay.mp4",
                    scene_meta.fps,
                    scene_annotations,
                    config.render_max_side,
                    "scene",
                    logger,
                    progress_callback=lambda fraction: on_render_progress(fraction, kind="scene"),
                    cancellation_callback=config.cancellation_callback,
                )
                action_render_future = executor.submit(
                    render_video,
                    action_meta.path,
                    config.output_dir / "action_gaze_transfer.mp4",
                    action_meta.fps,
                    action_annotations,
                    config.render_max_side,
                    "action",
                    logger,
                    progress_callback=lambda fraction: on_render_progress(fraction, kind="action"),
                    cancellation_callback=config.cancellation_callback,
                )
                scene_render_future.result()
                action_render_future.result()
        else:
            logger.log("render_video", "Skipped full overlay videos by configuration", status="skipped")
        report_progress(config, "qa", 97.0, "sync.gaze_transfer_qa")
        raise_if_cancelled(config, "video rendering")
        if config.save_debug_frames:
            selected_qa = make_qa_contact_sheet(
                result_table,
                scene_meta,
                action_meta,
                config.output_dir,
                logger,
                cancellation_callback=config.cancellation_callback,
            )
        else:
            selected_qa = []
            logger.log(
                "qa",
                "Skipped fixation QA/debug frame output by configuration",
                status="skipped",
            )
        raise_if_cancelled(config, "report generation")
        _capture_run_resource_metrics(run_stats, device, run_started_at)
        runtime_execution_metrics.update(
            {
                "run_wall_seconds": run_stats.get("run_wall_seconds"),
                "gpu_peak_allocated_bytes": run_stats.get("gpu_peak_allocated_bytes"),
                "gpu_peak_reserved_bytes": run_stats.get("gpu_peak_reserved_bytes"),
                "gpu_peak_memory_error": run_stats.get("gpu_peak_memory_error"),
            }
        )
        metrics_path.write_text(
            json.dumps(runtime_execution_metrics, indent=2, ensure_ascii=False, allow_nan=True),
            encoding="utf-8",
        )
        provenance.setdefault("runtime", {})["resource_metrics"] = {
            key: run_stats.get(key)
            for key in (
                "run_wall_seconds",
                "gpu_peak_allocated_bytes",
                "gpu_peak_reserved_bytes",
                "gpu_peak_memory_error",
            )
            if key in run_stats
        }
        provenance.setdefault("runtime", {})[
            "execution_optimization_metrics"
        ] = runtime_execution_metrics
        (config.output_dir / "mapping_provenance.json").write_text(
            json.dumps(provenance, indent=2, ensure_ascii=False, allow_nan=True),
            encoding="utf-8",
        )
        write_report(
            config,
            scene_meta,
            action_meta,
            input_stats,
            result_table,
            fixation_summary,
            run_stats,
            selected_qa,
            logger,
            frame_sync_map=frame_sync_map,
        )
        logger.log("complete", f"Fixation-centric V2 {config.mapping_phase.upper()} gaze transfer completed", output_file=str(config.output_dir))
        logger.write()
        checkpoint_path.write_text(
            json.dumps(
                {
                    "status": "completed",
                    "completed": utc_now(),
                    "algorithm": run_stats["algorithm"],
                    "output_dir": str(config.output_dir),
                    "run_stats": run_stats,
                    "valid_transfers": int(result_table["valid"].sum()),
                    "result_rows": int(len(result_table)),
                    "fixation_mapping_summary": str(config.output_dir / "fixation_mapping_summary.csv"),
                },
                indent=2,
                allow_nan=True,
            ),
            encoding="utf-8",
        )
        report_progress(config, "completed", 100.0, "sync.gaze_transfer_completed")
        return 0
    except PipelineCancelled as exc:
        if cotracker_prefetch_executor is not None:
            cotracker_prefetch_executor.shutdown(wait=True, cancel_futures=True)
            cotracker_prefetch_executor = None
        try:
            _flush_execution_timing(config.output_dir, run_stats)
        except Exception as timing_exc:
            logger.error(
                "execution_timing",
                f"Could not write partial execution timings: {type(timing_exc).__name__}: {timing_exc}",
            )
        logger.log("pipeline", str(exc), status="cancelled")
        logger.write()
        checkpoint_path.write_text(
            json.dumps(
                {
                    "status": "cancelled",
                    "cancelled": utc_now(),
                    "reason": str(exc),
                    "execution_timing_summary": run_stats.get("execution_timing_summary", {}),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 2
    except Exception as exc:
        if cotracker_prefetch_executor is not None:
            cotracker_prefetch_executor.shutdown(wait=True, cancel_futures=True)
            cotracker_prefetch_executor = None
        try:
            _flush_execution_timing(config.output_dir, run_stats)
        except Exception as timing_exc:
            logger.error(
                "execution_timing",
                f"Could not write partial execution timings: {type(timing_exc).__name__}: {timing_exc}",
            )
        logger.error("pipeline", f"Fatal pipeline error: {type(exc).__name__}: {exc}", traceback=traceback.format_exc())
        logger.write()
        checkpoint_path.write_text(
            json.dumps(
                {
                    "status": "failed",
                    "completed": utc_now(),
                    "error": f"{type(exc).__name__}: {exc}",
                    "execution_timing_summary": run_stats.get("execution_timing_summary", {}),
                    "cuda_memory_snapshot_initial": run_stats.get("cuda_memory_snapshot_initial"),
                    "cuda_memory_plan_initial": run_stats.get("cuda_memory_plan_initial"),
                    "cuda_memory_plan_final": run_stats.get("cuda_memory_plan_final"),
                    "cuda_stage_diagnostics": run_stats.get("cuda_stage_diagnostics", []),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return 1
    finally:
        try:
            if cotracker_prefetch_executor is not None:
                cotracker_prefetch_executor.shutdown(wait=True, cancel_futures=True)
            for reader in frame_readers.values():
                reader.close()
            run_stats["gray_store_frames_reduced"] = int(gray_store.puts)
            run_stats["gray_store_flow_hits"] = int(gray_store.flow_hits)
            run_stats["gray_store_quality_hits"] = int(gray_store.quality_hits)
            gray_store.clear()
            _FRAME_READER_DEFAULTS.clear()
            _FRAME_READER_DEFAULTS.update(previous_frame_reader_defaults)
            if mast3r is not None:
                close_matcher = getattr(mast3r, "close", None)
                if callable(close_matcher):
                    close_matcher()
                metrics_reader = getattr(mast3r, "runtime_metrics", None)
                if callable(metrics_reader):
                    run_stats.update(metrics_reader())
                mast3r = None
            if cotracker is not None:
                cotracker.model = None
                cotracker = None
            release_cuda_temporaries(torch, device=str(run_stats.get("device") or "cuda"))
        finally:
            admission_stack.close()


def parse_args(argv: Optional[list[str]] = None) -> Config:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Input directory containing gaze samples and synchronized videos")
    parser.add_argument("--output", type=Path, default=None, help="Output directory; default: <input>/gaze_transfer_output")
    parser.add_argument("--device", choices=["auto", "cuda", "mps", "cpu"], default="auto")
    parser.add_argument(
        "--action-time-offset-sec",
        type=float,
        default=1.267933,
        help="Manual scene-to-action time offset in seconds, used when no accepted affine temporal map or exact frame-sync map is supplied",
    )
    parser.add_argument("--action-time-scale", type=float, default=None, help="Accepted affine scene-to-action temporal scale")
    parser.add_argument("--action-time-intercept-sec", type=float, default=None, help="Accepted affine scene-to-action temporal intercept")
    parser.add_argument("--analysis-source-id", type=str, default="standalone_input", help="Stable source/lineage identifier recorded in outputs")
    parser.add_argument(
        "--phase",
        choices=["p0", "p2"],
        default="p0",
        help="Mapping phase: p0-compatible baseline or the bounded Phase 2 extensions",
    )
    parser.add_argument(
        "--mapping-mode",
        choices=[
            "samplewise_mast3r",
            "keyframe_mast3r",
            "cross_fixation_keyframe_mast3r",
            "visual_control_cotracker",
            "legacy_anchor_tracking",
        ],
        default="samplewise_mast3r",
        help="Spatial mapping policy; sample-wise MASt3R is the default",
    )
    parser.add_argument(
        "--fixation-ids",
        type=str,
        default=None,
        help="Comma-separated fixation IDs to process; default processes all fixation runs",
    )
    parser.add_argument("--gaze-coord-mode", choices=["auto", "pixel", "normalized"], default="auto")
    parser.add_argument("--keyframe-interval-sec", type=float, default=1.0)
    parser.add_argument("--keyframe-retry-interval-sec", type=float, default=0.15)
    parser.add_argument("--motion-check-interval-sec", type=float, default=0.10)
    parser.add_argument("--keyframe-min-sharpness", type=float, default=500.0)
    parser.add_argument(
        "--keyframe-sharpness-threshold-mode", choices=["relative", "absolute"], default="relative"
    )
    parser.add_argument("--keyframe-sharpness-relative-percentile", type=float, default=10.0)
    parser.add_argument("--keyframe-sharpness-sample-frames", type=int, default=120)
    parser.add_argument("--keyframe-sharpness-floor", type=float, default=50.0)
    parser.add_argument("--keyframe-max-frame-diff", type=float, default=30.0)
    parser.add_argument("--max-keyframe-jump-px", type=float, default=400.0)
    parser.add_argument("--max-track-step-px", type=float, default=120.0)
    parser.add_argument("--head-motion-max-shift-px", type=float, default=6.0)
    parser.add_argument("--head-motion-max-flow-p95-px", type=float, default=8.0)
    parser.add_argument("--head-motion-max-rotation-deg", type=float, default=1.0)
    parser.add_argument("--head-motion-min-inlier-ratio", type=float, default=0.60)
    parser.add_argument("--head-motion-min-features", type=int, default=20)
    parser.add_argument("--cotracker-max-fb-error-px", type=float, default=50.0)
    parser.add_argument("--mast3r-size", type=int, default=384)
    parser.add_argument("--mast3r-precision", choices=("fp16", "fp32"), default="fp16")
    parser.add_argument("--mast3r-subsample", type=int, default=16)
    parser.add_argument(
        "--mast3r-match-device",
        choices=("cpu", "cuda", "auto"),
        default="cpu",
        help="Device for MASt3R reciprocal correspondence search (default: cpu)",
    )
    parser.add_argument(
        "--profile-mast3r-matches",
        type=int,
        default=0,
        help="Save CPU/CUDA operator traces for the first N uncached MASt3R matches (profiling adds overhead)",
    )
    parser.add_argument("--local-match-radius", type=float, default=0.08)
    parser.add_argument("--local-match-k", type=int, default=8)
    parser.add_argument("--min-local-matches", type=int, default=6)
    parser.add_argument("--min-mast3r-conf", type=float, default=0.4)
    parser.add_argument("--cotracker-min-conf", type=float, default=0.5)
    parser.add_argument("--cotracker-input-max-side", type=int, default=960)
    parser.add_argument("--fixation-smoothing-window", type=int, default=5)
    parser.add_argument("--max-anchor-candidates", type=int, default=5, help="Bounded ranked MASt3R anchor candidates per fixation")
    parser.add_argument("--max-internal-repair-gap-samples", type=int, default=5)
    parser.add_argument("--max-internal-repair-gap-ms", type=float, default=150.0)
    parser.add_argument("--max-fixation-scene-gaze-jump-norm", type=float, default=0.15)
    parser.add_argument("--max-fixation-anchor-count", type=int, default=2)
    parser.add_argument("--min-anchor-separation-samples", type=int, default=5)
    parser.add_argument("--max-edge-repair-samples", type=int, default=3)
    parser.add_argument("--local-repair-radius-norm", type=float, default=0.18)
    parser.add_argument("--local-affine-min-controls", type=int, default=6)
    parser.add_argument("--local-affine-max-residual-norm", type=float, default=0.035)
    parser.add_argument("--local-homography-min-controls", type=int, default=4)
    parser.add_argument("--local-homography-min-inliers", type=int, default=4)
    parser.add_argument("--local-homography-max-residual-norm", type=float, default=0.030)
    parser.add_argument("--local-homography-ransac-threshold-norm", type=float, default=0.025)
    parser.add_argument("--outlier-threshold-px", type=float, default=100.0)
    parser.add_argument("--outlier-scene-residual-norm", type=float, default=0.08)
    parser.add_argument("--max-secondary-quality-override-samples", type=int, default=15)
    parser.add_argument("--max-secondary-quality-override-ms", type=float, default=200.0)
    parser.add_argument(
        "--fallback-mapping-confidence",
        type=float,
        default=0.05,
        help="Numeric confidence assigned to quality-gate fallback coordinates; user review remains required",
    )
    parser.add_argument("--render-max-side", type=int, default=1920)
    parser.add_argument("--max-fixations", type=int, default=0, help="Debug option; 0 means all fixation runs")
    parser.add_argument(
        "--cpu-reserve-logical-processors",
        type=int,
        default=2,
        help="Leave this many logical processors outside the PyTorch/OpenCV thread budget (default: 2)",
    )
    parser.add_argument("--mast3r-weights", type=Path, default=None)
    parser.add_argument("--cotracker-weights", type=Path, default=None)
    parser.add_argument(
        "--package-root",
        type=Path,
        default=None,
        help="Optional checked-in github_package root when input and model assets live in different directories",
    )
    parser.add_argument("--no-cotracker", action="store_true")
    parser.add_argument(
        "--no-mast3r-resident-cuda",
        action="store_true",
        help="Use the established pinned staging path for a matched resident-versus-staged ablation",
    )
    parser.add_argument(
        "--no-mast3r-view-prefetch",
        action="store_true",
        help="Disable CPU view prefetch for a matched prefetch ablation",
    )
    parser.add_argument(
        "--cotracker-mixed-precision",
        action="store_true",
        default=True,
        help="CUDA FP16 autocast for CoTracker inference (default; no effect on CPU)",
    )
    parser.add_argument(
        "--no-cotracker-mixed-precision",
        dest="cotracker_mixed_precision",
        action="store_false",
        help="Use FP32 CoTracker inference for a full-precision comparison",
    )
    parser.add_argument("--enable-sam2", action="store_true", help="Reserved optional hook; SAM 2 is not required for this run")
    parser.add_argument("--no-debug-frames", action="store_true")
    parser.add_argument("--no-render-videos", action="store_true", help="Write QA images/tables without rendering full overlay videos")
    args = parser.parse_args(argv)

    if args.profile_mast3r_matches < 0:
        parser.error("--profile-mast3r-matches must be zero or a positive integer")
    if args.cpu_reserve_logical_processors < 0:
        parser.error("--cpu-reserve-logical-processors must be zero or greater")

    fixation_ids: Optional[set[int]] = None
    if args.fixation_ids:
        try:
            fixation_ids = {int(value.strip()) for value in args.fixation_ids.split(",") if value.strip()}
        except ValueError as exc:
            parser.error(f"--fixation-ids must be comma-separated integers: {exc}")
        if not fixation_ids or any(value <= 0 for value in fixation_ids):
            parser.error("--fixation-ids must contain positive fixation IDs")

    input_dir = args.input.resolve()
    output_dir = (args.output.resolve() if args.output is not None else input_dir / "gaze_transfer_output")
    default_mast3r = input_dir.parent / "github_package" / "mast3r" / "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth"
    default_cotracker = input_dir.parent / "github_package" / "co-tracker" / "checkpoints" / "scaled_offline.pth"
    return Config(
        input_dir=input_dir,
        output_dir=output_dir,
        device=args.device,
        action_time_offset_sec=args.action_time_offset_sec,
        action_time_scale=args.action_time_scale,
        action_time_intercept_sec=args.action_time_intercept_sec,
        analysis_source_id=args.analysis_source_id,
        mapping_phase=args.phase,
        mapping_mode=args.mapping_mode,
        fixation_ids=fixation_ids,
        gaze_coord_mode=args.gaze_coord_mode,
        keyframe_interval_sec=args.keyframe_interval_sec,
        keyframe_retry_interval_sec=args.keyframe_retry_interval_sec,
        motion_check_interval_sec=args.motion_check_interval_sec,
        keyframe_min_sharpness=args.keyframe_min_sharpness,
        keyframe_sharpness_threshold_mode=args.keyframe_sharpness_threshold_mode,
        keyframe_sharpness_relative_percentile=args.keyframe_sharpness_relative_percentile,
        keyframe_sharpness_sample_frames=args.keyframe_sharpness_sample_frames,
        keyframe_sharpness_floor=args.keyframe_sharpness_floor,
        keyframe_max_frame_diff=args.keyframe_max_frame_diff,
        max_keyframe_jump_px=args.max_keyframe_jump_px,
        max_track_step_px=args.max_track_step_px,
        head_motion_max_shift_px=args.head_motion_max_shift_px,
        head_motion_max_flow_p95_px=args.head_motion_max_flow_p95_px,
        head_motion_max_rotation_deg=args.head_motion_max_rotation_deg,
        head_motion_min_inlier_ratio=args.head_motion_min_inlier_ratio,
        head_motion_min_features=args.head_motion_min_features,
        cotracker_max_fb_error_px=args.cotracker_max_fb_error_px,
        mast3r_size=args.mast3r_size,
        mast3r_precision=args.mast3r_precision,
        mast3r_subsample=args.mast3r_subsample,
        profile_mast3r_matches=args.profile_mast3r_matches,
        local_match_radius=args.local_match_radius,
        local_match_k=args.local_match_k,
        min_local_matches=args.min_local_matches,
        min_mast3r_conf=args.min_mast3r_conf,
        cotracker_min_conf=args.cotracker_min_conf,
        cotracker_input_max_side=args.cotracker_input_max_side,
        fixation_smoothing_window=args.fixation_smoothing_window,
        max_anchor_candidates=args.max_anchor_candidates,
        max_internal_repair_gap_samples=args.max_internal_repair_gap_samples,
        max_internal_repair_gap_ms=args.max_internal_repair_gap_ms,
        max_fixation_scene_gaze_jump_norm=args.max_fixation_scene_gaze_jump_norm,
        max_fixation_anchor_count=args.max_fixation_anchor_count,
        min_anchor_separation_samples=args.min_anchor_separation_samples,
        max_edge_repair_samples=args.max_edge_repair_samples,
        local_repair_radius_norm=args.local_repair_radius_norm,
        local_affine_min_controls=args.local_affine_min_controls,
        local_affine_max_residual_norm=args.local_affine_max_residual_norm,
        local_homography_min_controls=args.local_homography_min_controls,
        local_homography_min_inliers=args.local_homography_min_inliers,
        local_homography_max_residual_norm=args.local_homography_max_residual_norm,
        local_homography_ransac_threshold_norm=args.local_homography_ransac_threshold_norm,
        outlier_threshold_px=args.outlier_threshold_px,
        outlier_scene_residual_norm=args.outlier_scene_residual_norm,
        max_secondary_quality_override_samples=args.max_secondary_quality_override_samples,
        max_secondary_quality_override_ms=args.max_secondary_quality_override_ms,
        fallback_mapping_confidence=float(np.clip(args.fallback_mapping_confidence, 0.0, 1.0)),
        enable_cotracker=not args.no_cotracker,
        cotracker_mixed_precision=args.cotracker_mixed_precision,
        enable_sam2=args.enable_sam2,
        enable_mast3r_resident_cuda=not args.no_mast3r_resident_cuda,
        enable_mast3r_view_prefetch=not args.no_mast3r_view_prefetch,
        save_debug_frames=not args.no_debug_frames,
        render_videos=not args.no_render_videos,
        render_max_side=args.render_max_side,
        max_fixations=args.max_fixations,
        cpu_reserve_logical_processors=args.cpu_reserve_logical_processors,
        mast3r_match_device=args.mast3r_match_device,
        mast3r_weights=(args.mast3r_weights.resolve() if args.mast3r_weights else default_mast3r),
        cotracker_weights=(args.cotracker_weights.resolve() if args.cotracker_weights else default_cotracker),
        package_root=(args.package_root.resolve() if args.package_root else None),
    )
