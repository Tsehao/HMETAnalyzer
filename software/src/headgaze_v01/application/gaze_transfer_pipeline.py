#!/usr/bin/env python3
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
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
import csv
import gc
import json
import math
import os
import re
import subprocess

# Suppress console windows for child processes under frozen windowed builds.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import time
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Condition, Lock, Thread, current_thread, get_ident
from typing import Any, Callable, Iterable, Optional, Sequence

import cv2
import numpy as np
import pandas as pd
import torch

_SRC_ROOT = Path(__file__).resolve().parents[2]
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from headgaze_v01.application.cuda_memory_policy import (
    CudaMemoryPlan,
    build_cuda_memory_plan,
    build_sync_cuda_workload,
    degrade_sync_memory_plan,
    sync_mast3r_resident_capacity,
)
from headgaze_v01.infrastructure.cuda_memory import (
    cuda_admission_slot,
    is_cuda_oom,
    probe_cuda_memory,
    record_cuda_stage,
    release_cuda_temporaries,
)
from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    FrameSyncMapError,
    load_frame_sync_map,
    validate_alignment_media_metadata,
    validate_required_scene_frames,
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass
class Config:
    input_dir: Path
    output_dir: Path
    device: str = "auto"
    # Optional explicit input overrides (settings batch B media resolver).
    # When populated, input loading uses exactly these files instead of the
    # internal basename scan below; ``None`` keeps the legacy lookup so old
    # callers are byte-identical in behaviour.  These are identity-carrying
    # paths resolved by the caller's shared resolver — the pipeline never
    # re-resolves or renames anything.
    scene_video_path: Optional[Path] = None
    action_video_path: Optional[Path] = None
    # Exact scene-frame lookup explicitly selected by motion-DTW. The service
    # snapshots the declared CSV into this immutable transfer run; absent
    # means a historical alignment that retains affine compatibility.
    frame_sync_map_path: Optional[Path] = None
    frame_sync_expected_scene_fps: Optional[float] = None
    frame_sync_expected_action_fps: Optional[float] = None
    frame_sync_expected_scene_frame_count: Optional[int] = None
    frame_sync_expected_action_frame_count: Optional[int] = None
    frame_sync_frame_index_base: int = 0
    # Optional V01 canonical input prepared at the application boundary.
    # None preserves the historical CSV loader byte-for-byte in behavior.
    canonical_input: Optional[dict[str, Any]] = None
    # User-calibrated SYNC-4 alignment: scene frame 0 approximately maps to
    # action frame 38 (38 / 29.97003 ~= 1.26793 s).
    action_time_offset_sec: float = 1.267933
    # Preferred production temporal map.  When populated, action time is
    # ``alpha * scene_time + beta`` from motion-DTW; the legacy fixed offset is
    # retained only for standalone historical SYNC-4 runs.
    action_time_scale: Optional[float] = None
    action_time_intercept_sec: Optional[float] = None
    fixation_ids: Optional[set[int]] = None
    gaze_coord_mode: str = "auto"
    keyframe_interval_sec: float = 1.0
    keyframe_retry_interval_sec: float = 0.15
    motion_check_interval_sec: float = 0.10
    keyframe_min_sharpness: float = 500.0
    # Per-recording sharpness gate.  "relative" derives each video's gate from a
    # low percentile of its own sampled frames and never exceeds
    # keyframe_min_sharpness (it can only relax the absolute gate).  "absolute"
    # keeps the fixed keyframe_min_sharpness for both videos.
    keyframe_sharpness_threshold_mode: str = "relative"  # "relative" | "absolute"
    keyframe_sharpness_relative_percentile: float = 10.0
    keyframe_sharpness_sample_frames: int = 120
    keyframe_sharpness_floor: float = 50.0
    # Filled once per run by calibrate_sharpness_thresholds: str(video path) -> gate.
    sharpness_threshold_by_path: dict[str, float] = field(default_factory=dict, repr=False, compare=False)
    keyframe_max_frame_diff: float = 30.0
    max_keyframe_jump_px: float = 400.0
    max_track_step_px: float = 120.0
    head_motion_max_shift_px: float = 6.0
    head_motion_max_flow_p95_px: float = 8.0
    head_motion_max_rotation_deg: float = 1.0
    head_motion_min_inlier_ratio: float = 0.60
    head_motion_min_features: int = 20
    cotracker_max_fb_error_px: float = 50.0
    mast3r_size: int = 512
    mast3r_subsample: int = 16
    # Keep the previous CPU correspondence path unless explicitly requested.
    # The CUDA path is experimental and must be compared against the CPU path.
    mast3r_match_device: str = "cpu"
    local_match_radius: float = 0.08
    local_match_radii: tuple[float, ...] = (0.08, 0.10, 0.12, 0.16)
    local_match_k: int = 8
    min_local_matches: int = 6
    min_mast3r_conf: float = 0.4
    cotracker_min_conf: float = 0.5
    cotracker_window_sec: float = 1.0
    cotracker_input_max_side: int = 960
    fixation_smoothing_window: int = 5
    max_interpolation_frames: int = 5
    # Fixation-centric V2 (P0) controls.  Anchor retries are bounded and all
    # repair paths are intentionally local to one fixation.
    max_anchor_candidates: int = 5
    # Keyframe MASt3R mode uses ordinary pyramidal LK only to move gaze-local
    # visual controls between samples. Each step is checked in both directions
    # and the cross-view fit is revalidated before the controls are consumed.
    keyframe_max_flow_fb_error_px: float = 3.0
    keyframe_max_flow_step_px: float = 80.0
    keyframe_flow_max_side: int = 720
    keyframe_min_control_points: int = 4
    keyframe_max_refreshes_per_fixation: int = 8
    keyframe_budget_exact_fallback: bool = False  # True restores the historical unbounded exact-pair MASt3R fallback
    # Cross-fixation mode:
    # Controls cross-fixation MASt3R seed reuse across adjacent fixations.
    cross_fixation_cache_size: int = 10
    cross_fixation_max_age_sec: float = 10.0
    cross_fixation_max_propagations_per_fixation: int = 6
    cross_fixation_requires_control_hull: bool = False
    cross_fixation_adaptive_motion_reuse: bool = True
    cross_fixation_max_reuse_fixations: int = 5
    cross_fixation_min_reuse_fixations: int = 3
    cross_fixation_large_motion_shift_px: float = 12.0
    cross_fixation_large_motion_rotation_deg: float = 3.0
    cross_fixation_large_motion_flow_p95_px: float = 16.0
    cross_fixation_skip_dense_lk: bool = False  # True copies stale controls without tracking (fast but inaccurate under head motion)
    cross_fixation_imu_threshold_sd: float = 3.0
    # Global time-driven keyframe bank for cross_fixation_keyframe_mast3r.
    global_keyframe_enabled: bool = True
    global_keyframe_interval_sec: float = 1.0          # preferred max keyframe age before a refresh is requested
    global_keyframe_max_age_sec: float = 4.0           # beyond this age a reuse is never evidence-backed
    global_keyframe_adaptive: bool = True              # adapt MASt3R rate to measured hardware speed
    global_keyframe_target_realtime_factor: float = 1.0  # target wall seconds per video second
    global_keyframe_min_interval_floor_sec: float = 0.25
    global_keyframe_min_interval_ceil_sec: float = 3.0
    global_keyframe_budget_burst: float = 3.0
    global_keyframe_track_points: int = 300            # spatially spread keyframe points tracked per frame
    global_keyframe_lk_max_level: int = 4
    max_internal_repair_gap_samples: int = 5
    max_internal_repair_gap_ms: float = 150.0
    max_fixation_scene_gaze_jump_norm: float = 0.15
    # Phase 2 remains opt-in so existing P0 callers keep the exact bounded
    # anchor/tracker/repair semantics.  The CLI regression run enables it
    # explicitly with ``--phase p2``.
    mapping_phase: str = "p0"
    # Spatial mapping policy is independent of the P0/P2 repair phase. The
    # default evaluates each sample against its own paired frame; keyframe
    # control reuse is opt-in and the historical modes remain selectable.
    mapping_mode: str = "samplewise_mast3r"
    visual_control_max_points: int = 24
    visual_control_min_confidence: float = 0.45
    visual_control_min_track_confidence: float = 0.5
    visual_control_min_inlier_ratio: float = 0.5
    visual_control_min_separation_norm: float = 0.025
    visual_control_min_hull_area_norm: float = 0.0005
    visual_control_max_refreshes_per_fixation: int = 8
    max_fixation_anchor_count: int = 2
    min_anchor_separation_samples: int = 5
    max_edge_repair_samples: int = 3
    local_repair_radius_norm: float = 0.18
    local_affine_min_controls: int = 6
    local_affine_max_residual_norm: float = 0.035
    local_homography_min_controls: int = 4
    local_homography_min_inliers: int = 4
    local_homography_max_residual_norm: float = 0.030
    local_homography_ransac_threshold_norm: float = 0.025
    outlier_min_neighbors: int = 2
    outlier_threshold_px: float = 100.0
    outlier_scene_residual_norm: float = 0.08
    max_secondary_quality_override_samples: int = 15
    max_secondary_quality_override_ms: float = 200.0
    # A fallback coordinate is deliberately consumable, but never presented
    # as evidence-backed geometry.  The user-facing review step decides
    # whether a VERY_LOW result is retained.
    fallback_mapping_confidence: float = 0.05
    analysis_source_id: str = "standalone_input"
    output_profile: str = "standard"
    enable_cotracker: bool = True
    cotracker_mixed_precision: bool = True
    enable_sam2: bool = False
    # Runtime-only performance switches. Both default on; the CLI opt-outs
    # make same-data ablations reproducible without changing mapping policy.
    enable_mast3r_resident_cuda: bool = True
    enable_mast3r_view_prefetch: bool = True
    video_read_ahead_frames: int = 8
    video_hw_accel: bool = False  # opt-in; verify exact-frame equality on your build before enabling
    save_debug_frames: bool = False
    render_videos: bool = True
    render_max_side: int = 1920
    max_fixations: int = 0
    # Keep this many logical processors outside the PyTorch/OpenCV worker
    # budget.  The OS scheduler remains free to place the process threads.
    cpu_reserve_logical_processors: int = 2
    # Optional operator-level trace for the first N uncached MASt3R matches.
    # The default keeps normal runs free of profiler overhead.
    profile_mast3r_matches: int = 0
    mast3r_weights: Optional[Path] = None
    cotracker_weights: Optional[Path] = None
    package_root: Optional[Path] = None
    # Optional UI/service hook.  Standalone CLI runs leave this unset, while
    # the desktop app receives coarse-grained progress from the same pipeline
    # (no alternate or simplified mapping implementation is introduced).
    progress_callback: Optional[Callable[[str, float, str], None]] = field(
        default=None, repr=False, compare=False
    )
    # Optional cooperative-cancellation hook. Standalone CLI runs leave this
    # unset; the desktop service supplies its task token predicate.
    cancellation_callback: Optional[Callable[[], bool]] = field(
        default=None, repr=False, compare=False
    )


class PipelineCancelled(RuntimeError):
    """Raised at a safe boundary after the caller requests cancellation."""


def raise_if_cancelled(config: Config, stage: str) -> None:
    """Stop at a safe pipeline boundary without changing CLI behaviour."""
    callback = config.cancellation_callback
    if callback is not None and callback():
        raise PipelineCancelled(f"Gaze transfer cancelled during {stage}.")


def report_progress(config: Config, stage: str, percent: float, message: str) -> None:
    """Forward optional pipeline progress without affecting CLI execution."""
    callback = config.progress_callback
    if callback is None:
        return
    try:
        callback(stage, max(0.0, min(100.0, float(percent))), message)
    except Exception:
        # Progress is observational; a UI callback must never change the
        # numerical pipeline result or the standalone script's behavior.
        pass


@dataclass(frozen=True)
class VideoMeta:
    path: Path
    fps: float
    width: int
    height: int
    frame_count: int

    @property
    def duration_sec(self) -> float:
        return self.frame_count / self.fps if self.fps > 0 else float("nan")


@dataclass(frozen=True)
class PreparedCoTrackerCPUClip:
    """CPU-only, resized RGB frames ready for the unchanged GPU input path."""

    rgb_frames: np.ndarray
    input_scale: float
    input_width: int
    input_height: int

    @property
    def frame_count(self) -> int:
        return int(self.rgb_frames.shape[0])


@dataclass(frozen=True)
class ImageTransform:
    """The exact resize/crop transform used for a MASt3R input view."""

    original_width: int
    original_height: int
    scale: float
    resized_width: int
    resized_height: int
    crop_left: int
    crop_top: int
    model_width: int
    model_height: int

    def original_to_model(self, xy: np.ndarray) -> np.ndarray:
        xy = np.asarray(xy, dtype=np.float32)
        return xy * self.scale - np.array([self.crop_left, self.crop_top], dtype=np.float32)

    def model_to_original(self, xy: np.ndarray) -> np.ndarray:
        xy = np.asarray(xy, dtype=np.float32)
        return (xy + np.array([self.crop_left, self.crop_top], dtype=np.float32)) / self.scale


@dataclass(frozen=True)
class PreparedMast3RViewPair:
    """CPU-preprocessed MASt3R views tied to their exact paired frame key."""

    frame_pair: tuple[int, int]
    scene_view: dict[str, Any]
    scene_transform: ImageTransform
    action_view: dict[str, Any]
    action_transform: ImageTransform
    prepare_wall_seconds: float


@dataclass
class CorrespondenceSet:
    scene_xy: np.ndarray
    action_xy: np.ndarray
    scene_uv: np.ndarray
    action_uv: np.ndarray
    confidence_raw: np.ndarray
    confidence_norm: np.ndarray
    scene_transform: ImageTransform
    action_transform: ImageTransform


@dataclass
class LocalTransfer:
    action_xy: np.ndarray = field(default_factory=lambda: np.array([np.nan, np.nan], dtype=np.float32))
    valid: bool = False
    method: str = "invalid"
    match_confidence: float = float("nan")
    local_match_count: int = 0
    local_inlier_count: int = 0
    local_residual_norm: float = float("nan")
    nearest_match_distance: float = float("nan")
    local_match_radius_used: float = float("nan")
    transform_model: str = ""
    transform_matrix: Optional[np.ndarray] = None


@dataclass(frozen=True)
class FrameQuality:
    """Lightweight frame-quality metrics used to gate keyframes and tracks."""

    sharpness: float = float("nan")
    frame_diff: float = float("nan")
    valid: bool = True
    reason: str = ""


@dataclass(frozen=True)
class HeadMotionMetrics:
    """Dominant scene-camera motion estimated from adjacent scene frames."""

    feature_count: int = 0
    inlier_ratio: float = float("nan")
    flow_median_px: float = float("nan")
    flow_p95_px: float = float("nan")
    global_shift_px: float = float("nan")
    rotation_deg: float = float("nan")
    valid: bool = True
    reason: str = ""


@dataclass
class Anchor:
    anchor_id: int
    fixation_id: int
    scene_frame: int
    action_frame: int
    action_xy: np.ndarray
    sample_position: int = -1
    role: str = "primary"
    result_positions: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class FixationSegment:
    """The complete sample/frame interval processed as one fixation unit."""

    fixation_id: int
    sample_indices: list[int]
    timestamps: np.ndarray
    scene_frames: np.ndarray
    action_frames: np.ndarray
    scene_gaze_xy: np.ndarray
    start_time: float
    end_time: float
    start_scene_frame: int
    end_scene_frame: int
    start_action_frame: int
    end_action_frame: int

    @classmethod
    def from_group(cls, fixation_id: int, group: pd.DataFrame) -> "FixationSegment":
        ordered = group.sort_values("timestamp")
        scene_frames = ordered["scene_frame"].to_numpy(dtype=np.int64)
        action_frames = ordered["action_frame"].to_numpy(dtype=np.int64)
        timestamps = ordered["timestamp"].to_numpy(dtype=np.float64)
        scene_gaze_xy = ordered[["gaze_x", "gaze_y"]].to_numpy(dtype=np.float32)
        scene_time = pd.to_numeric(ordered.get("scene_time_sec"), errors="coerce")
        scene_time_values = scene_time.to_numpy(dtype=np.float64) if scene_time is not None else timestamps / 1000.0
        finite_time = scene_time_values[np.isfinite(scene_time_values)]
        start_time = float(finite_time[0]) if len(finite_time) else float(timestamps[0] / 1000.0)
        end_time = float(finite_time[-1]) if len(finite_time) else float(timestamps[-1] / 1000.0)
        return cls(
            fixation_id=int(fixation_id),
            sample_indices=[int(value) for value in ordered.index.to_list()],
            timestamps=timestamps,
            scene_frames=scene_frames,
            action_frames=action_frames,
            scene_gaze_xy=scene_gaze_xy,
            start_time=start_time,
            end_time=end_time,
            start_scene_frame=int(np.nanmin(scene_frames)),
            end_scene_frame=int(np.nanmax(scene_frames)),
            start_action_frame=int(np.nanmin(action_frames)),
            end_action_frame=int(np.nanmax(action_frames)),
        )


@dataclass
class FixationMappingState:
    """Per-sample fixation state retained before final table serialization."""

    fixation_id: int
    sample_indices: list[int]
    anchor_indices: list[int]
    action_xy: np.ndarray
    direct_mask: np.ndarray
    forward_mask: np.ndarray
    backward_mask: np.ndarray
    repaired_mask: np.ndarray
    mapping_source: list[str]
    mapping_status: list[str]
    coverage: float
    status: str


@dataclass(frozen=True)
class AnchorCandidate:
    """Ranked, quality-scanned scene/action frame pair."""

    sample_position: int
    sample_id: int
    fixation_id: int
    scene_frame: int
    action_frame: int
    center_score: float
    pair_quality_score: float
    anchor_score: float
    pair_quality_ok: bool
    scene_quality: FrameQuality
    action_quality: FrameQuality
    head_motion: HeadMotionMetrics
    reason: str = ""


class CsvLogger:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.entries: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []

    def log(self, step: str, message: str, status: str = "ok", **fields: Any) -> None:
        entry = {
            "timestamp": utc_now(),
            "script_name": Path(__file__).name,
            "analysis_step": step,
            "status": status,
            "message": message,
        }
        entry.update(fields)
        self.entries.append(entry)
        print(f"[{status}] {step}: {message}")

    def error(self, step: str, message: str, **fields: Any) -> None:
        entry = {
            "timestamp": utc_now(),
            "script_name": Path(__file__).name,
            "analysis_step": step,
            "status": "error",
            "message": message,
        }
        entry.update(fields)
        self.errors.append(entry)
        self.log(step, message, status="error", **fields)

    def write(self) -> None:
        logs_dir = self.output_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        write_csv(logs_dir / "processing_log.csv", self.entries)
        write_csv(logs_dir / "error_log.csv", self.errors)


def _record_execution_timing(
    run_stats: dict[str, Any],
    stage: str,
    started_at: float,
    *,
    fixation_id: int | None = None,
    event_kind: str = "stage",
    details: dict[str, Any] | None = None,
) -> None:
    """Record wall-clock time and execution context without changing results."""
    elapsed_seconds = max(0.0, time.perf_counter() - started_at)
    row: dict[str, Any] = {
        "fixation_id": fixation_id,
        "stage": stage,
        "event_kind": event_kind,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "process_id": os.getpid(),
        "thread_id": get_ident(),
        "thread_name": current_thread().name,
    }
    if details:
        row.update(details)
    run_stats.setdefault("execution_timing_events", []).append(row)


def _record_execution_duration(
    run_stats: dict[str, Any],
    stage: str,
    elapsed_seconds: float,
    *,
    fixation_id: int | None = None,
    event_kind: str = "substage",
    details: dict[str, Any] | None = None,
) -> None:
    """Record a pre-measured duration (for example, a CUDA event interval)."""
    row: dict[str, Any] = {
        "fixation_id": fixation_id,
        "stage": stage,
        "event_kind": event_kind,
        "elapsed_seconds": round(max(0.0, float(elapsed_seconds)), 6),
        "process_id": os.getpid(),
        "thread_id": get_ident(),
        "thread_name": current_thread().name,
    }
    if details:
        row.update(details)
    run_stats.setdefault("execution_timing_events", []).append(row)


def _capture_run_resource_metrics(
    run_stats: dict[str, Any],
    device: str,
    run_started_at: float,
) -> None:
    """Capture coarse whole-run wall time and optional CUDA peak memory."""
    run_stats["run_wall_seconds"] = round(max(0.0, time.perf_counter() - run_started_at), 6)
    if not str(device).startswith("cuda") or not torch.cuda.is_available():
        return
    try:
        # Synchronize once at the reporting boundary; per-op synchronization
        # would distort the pipeline timing.
        torch.cuda.synchronize(device)
        run_stats["gpu_peak_allocated_bytes"] = int(torch.cuda.max_memory_allocated(device))
        run_stats["gpu_peak_reserved_bytes"] = int(torch.cuda.max_memory_reserved(device))
    except Exception as exc:
        run_stats["gpu_peak_memory_error"] = f"{type(exc).__name__}: {exc}"


def _timed_call(
    run_stats: dict[str, Any],
    stage: str,
    callback: Callable[..., Any],
    *args: Any,
    _fixation_id: int | None = None,
    _event_kind: str = "stage",
    _timing_details: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Time a call while preserving its return value and exception behavior."""
    started_at = time.perf_counter()
    try:
        return callback(*args, **kwargs)
    finally:
        _record_execution_timing(
            run_stats,
            stage,
            started_at,
            fixation_id=_fixation_id,
            event_kind=_event_kind,
            details=_timing_details,
        )


def iter_tracking_chunks(
    clip_len: int,
    anchor_index: int,
    max_chunk_frames: int,
    overlap_frames: int = 6,
) -> list[tuple[int, int, int]]:
    """Split a clip into anchor-covering overlapping windows of at most ``max_chunk_frames``."""
    clip_len = int(clip_len)
    anchor_index = int(anchor_index)
    max_chunk_frames = int(max_chunk_frames)
    overlap_frames = int(overlap_frames)
    if clip_len < 2:
        raise ValueError(f"clip_len must be >= 2, got {clip_len}")
    if anchor_index < 0 or anchor_index >= clip_len:
        raise ValueError(f"anchor_index out of range: {anchor_index} for clip_len={clip_len}")
    if max_chunk_frames < 2:
        raise ValueError(f"max_chunk_frames must be >= 2, got {max_chunk_frames}")
    if overlap_frames < 1:
        raise ValueError(f"overlap_frames must be >= 1, got {overlap_frames}")

    if clip_len <= max_chunk_frames:
        return [(0, clip_len, anchor_index)]

    overlap = min(overlap_frames, max_chunk_frames - 1)
    half = max_chunk_frames // 2
    init_start = max(0, min(anchor_index - half, clip_len - max_chunk_frames))
    init_end = min(clip_len, init_start + max_chunk_frames)
    chunks: list[tuple[int, int, int]] = [(init_start, init_end, anchor_index - init_start)]

    cur_known_start = init_start
    while cur_known_start > 0:
        c_end = min(clip_len, cur_known_start + overlap)
        c_start = max(0, c_end - max_chunk_frames)
        q_local = cur_known_start - c_start
        chunks.append((c_start, c_end, q_local))
        cur_known_start = c_start

    cur_known_end = init_end
    while cur_known_end < clip_len:
        c_start = max(0, cur_known_end - overlap)
        c_end = min(clip_len, c_start + max_chunk_frames)
        q_local = (cur_known_end - 1) - c_start
        chunks.append((c_start, c_end, q_local))
        cur_known_end = c_end

    return chunks


def merge_tracking_chunk_outputs(
    clip_len: int,
    anchor_index: int,
    anchor_xy: tuple[float, float] | np.ndarray,
    chunk_outputs: Sequence[tuple[int, int, np.ndarray, np.ndarray]],
) -> tuple[np.ndarray, np.ndarray]:
    """Merge per-chunk ``(chunk_start, chunk_end, points_xy, visibility)`` into full-clip arrays."""
    clip_len = int(clip_len)
    anchor_index = int(anchor_index)
    if clip_len < 1:
        raise ValueError(f"clip_len must be >= 1, got {clip_len}")
    if anchor_index < 0 or anchor_index >= clip_len:
        raise ValueError(f"anchor_index out of range: {anchor_index} for clip_len={clip_len}")

    merged_points = np.full((clip_len, 2), np.nan, dtype=np.float32)
    merged_vis = np.full(clip_len, np.nan, dtype=np.float32)

    def _chunk_distance_to_anchor(item: tuple[int, int, np.ndarray, np.ndarray]) -> int:
        start, end = int(item[0]), int(item[1])
        if start <= anchor_index < end:
            return 0
        return min(abs(anchor_index - start), abs(anchor_index - max(start, end - 1)))

    ordered_chunks = sorted(chunk_outputs, key=_chunk_distance_to_anchor)
    for chunk_start, chunk_end, points_xy, visibility in ordered_chunks:
        c_start = max(0, int(chunk_start))
        c_end = min(clip_len, int(chunk_end))
        if c_end <= c_start:
            continue
        pts = np.asarray(points_xy, dtype=np.float32).reshape(-1, 2)
        vis = np.asarray(visibility, dtype=np.float32).reshape(-1)
        span = min(c_end - c_start, len(pts), len(vis))
        for local_idx in range(span):
            global_idx = c_start + local_idx
            if not np.isfinite(merged_points[global_idx]).all() and np.isfinite(pts[local_idx]).all():
                merged_points[global_idx] = pts[local_idx]
            if not np.isfinite(merged_vis[global_idx]) and np.isfinite(vis[local_idx]):
                merged_vis[global_idx] = vis[local_idx]

    anchor_arr = np.asarray(anchor_xy, dtype=np.float32).reshape(2)
    merged_points[anchor_index] = anchor_arr
    if np.isfinite(merged_vis[anchor_index]):
        merged_vis[anchor_index] = max(float(merged_vis[anchor_index]), 1.0)
    else:
        merged_vis[anchor_index] = 1.0
    return merged_points, merged_vis


class CoTrackerRunner:
    """Small wrapper around the checked-in CoTracker3 offline implementation."""

    def __init__(
        self,
        config: Config,
        logger: CsvLogger,
        device: str,
        memory_plan: Optional[CudaMemoryPlan] = None,
    ) -> None:
        self.config = config
        self.logger = logger
        self.device = device
        self.memory_plan = memory_plan
        self.effective_max_side = int(
            memory_plan.cotracker_input_max_side
            if memory_plan is not None
            else config.cotracker_input_max_side
        )
        self.max_chunk_frames = int(
            memory_plan.cotracker_max_chunk_frames if memory_plan is not None else 64
        )
        self.chunk_overlap_frames = int(
            memory_plan.cotracker_chunk_overlap_frames if memory_plan is not None else 6
        )
        self.model: Any = None
        self.interp_shape: tuple[int, int] = (384, 512)
        self.available = False
        self.reason: Optional[str] = None
        self.init_oom_degraded: bool = False
        self.stage_diagnostics: list[dict[str, Any]] = []

        if not cotracker_required_for_mode(config):
            self.reason = "CoTracker is not required by the selected mapping mode"
            logger.log("cotracker_init", self.reason, status="skipped")
            return
        if config.cotracker_weights is None or not config.cotracker_weights.is_file():
            self.reason = (
                "CoTracker checkpoint not found; visual_control_cotracker mode requires it"
                if str(config.mapping_mode) == "visual_control_cotracker"
                else "CoTracker checkpoint not found; continuing with MASt3R-only fallback"
            )
            logger.error(
                "cotracker_init",
                self.reason,
                input_file=str(config.cotracker_weights),
            )
            return

        try:
            package_root = config.package_root or (config.input_dir.parent / "github_package")
            package_dir = package_root / "co-tracker"
            if str(package_dir) not in sys.path:
                sys.path.insert(0, str(package_dir))
            from cotracker.models.build_cotracker import build_cotracker

            self.model = build_cotracker(
                checkpoint=str(config.cotracker_weights),
                offline=True,
                window_len=60,
            ).to(device).eval()
            self.interp_shape = tuple(int(x) for x in self.model.model_resolution)
            self.available = True
            logger.log(
                "cotracker_init",
                "CoTracker3 offline model loaded",
                input_file=str(config.cotracker_weights),
                device=device,
                model_resolution=str(self.interp_shape),
                effective_max_side=self.effective_max_side,
                max_chunk_frames=self.max_chunk_frames,
            )
        except Exception as exc:  # model is optional in the MVP
            if is_cuda_oom(exc, torch_module=torch):
                self.model = None
                self.available = False
                release_cuda_temporaries(torch, device=device)
                self.reason = f"CoTracker disabled after CUDA OOM during init: {exc}"
                self.init_oom_degraded = True
                logger.error(
                    "cotracker_init",
                    self.reason,
                    input_file=str(config.cotracker_weights),
                    cuda_oom=True,
                )
            else:
                self.reason = f"CoTracker initialization failed: {type(exc).__name__}: {exc}"
                logger.error(
                    "cotracker_init",
                    self.reason,
                    input_file=str(config.cotracker_weights),
                )

    @torch.inference_mode()
    def _prepare_video(
        self,
        frames_bgr: list[np.ndarray],
    ) -> Optional[tuple[torch.Tensor, float, int, int]]:
        """Convert one clip to the tracker's input tensor exactly once."""
        if not self.available or self.model is None or len(frames_bgr) < 2:
            return None
        return self._upload_prepared_clip(self._prepare_frames_cpu(frames_bgr))

    def _input_geometry(self, frame: np.ndarray) -> tuple[float, int, int]:
        original_height, original_width = frame.shape[:2]
        max_side = max(original_height, original_width)
        input_scale = 1.0
        effective_max_side = int(self.effective_max_side)
        if effective_max_side > 0 and max_side > effective_max_side:
            input_scale = effective_max_side / max_side
        input_width = max(8, int(round(original_width * input_scale)))
        input_height = max(8, int(round(original_height * input_scale)))
        return input_scale, input_width, input_height

    @staticmethod
    def _prepare_frame_rgb(frame_bgr: np.ndarray, input_width: int, input_height: int) -> np.ndarray:
        frame = frame_bgr
        if frame.shape[1] != input_width or frame.shape[0] != input_height:
            frame = cv2.resize(frame, (input_width, input_height), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

    def _prepare_frames_cpu(self, frames_bgr: list[np.ndarray]) -> PreparedCoTrackerCPUClip:
        """Apply the same resize/color conversion to an already-decoded clip."""
        input_scale, input_width, input_height = self._input_geometry(frames_bgr[0])
        rgb_frames = [
            self._prepare_frame_rgb(frame, input_width, input_height)
            for frame in frames_bgr
        ]
        return PreparedCoTrackerCPUClip(
            rgb_frames=np.stack(rgb_frames),
            input_scale=input_scale,
            input_width=input_width,
            input_height=input_height,
        )

    def _resize_cpu_clip_if_needed(
        self,
        cpu_clip: PreparedCoTrackerCPUClip,
    ) -> PreparedCoTrackerCPUClip:
        max_side = max(int(cpu_clip.input_width), int(cpu_clip.input_height))
        if self.effective_max_side <= 0 or max_side <= self.effective_max_side or cpu_clip.frame_count < 1:
            return cpu_clip
        ratio = float(self.effective_max_side) / float(max_side)
        new_width = max(8, int(round(cpu_clip.input_width * ratio)))
        new_height = max(8, int(round(cpu_clip.input_height * ratio)))
        new_scale = float(cpu_clip.input_scale) * (float(new_width) / max(float(cpu_clip.input_width), 1.0))
        resized = np.stack(
            [
                cv2.resize(frame, (new_width, new_height), interpolation=cv2.INTER_AREA)
                for frame in cpu_clip.rgb_frames
            ]
        )
        return PreparedCoTrackerCPUClip(
            rgb_frames=resized,
            input_scale=new_scale,
            input_width=new_width,
            input_height=new_height,
        )

    def prepare_video_file_cpu(
        self,
        path: Path,
        start_frame: int,
        end_frame: int,
        run_stats: dict[str, Any],
        fixation_id: int,
    ) -> PreparedCoTrackerCPUClip:
        """Decode and preprocess a clip on CPU for bounded async prefetch.

        The worker does not touch the model, CUDA, or coordinates, and streams
        frames so it never retains the full-resolution BGR clip.
        """
        task_started_at = time.perf_counter()
        decode_seconds = 0.0
        preprocess_seconds = 0.0
        rgb_frames: list[np.ndarray] = []
        input_scale, input_width, input_height = 1.0, 0, 0

        started_at = time.perf_counter()
        cap = cv2.VideoCapture(str(path))
        decode_seconds += time.perf_counter() - started_at
        try:
            if end_frame >= start_frame and cap.isOpened():
                started_at = time.perf_counter()
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(start_frame))
                decode_seconds += time.perf_counter() - started_at
                expected_frames = int(end_frame - start_frame + 1)
                for _ in range(expected_frames):
                    started_at = time.perf_counter()
                    ok, frame = cap.read()
                    decode_seconds += time.perf_counter() - started_at
                    if not ok:
                        break
                    if not rgb_frames:
                        input_scale, input_width, input_height = self._input_geometry(frame)
                    started_at = time.perf_counter()
                    rgb_frames.append(self._prepare_frame_rgb(frame, input_width, input_height))
                    preprocess_seconds += time.perf_counter() - started_at
        finally:
            started_at = time.perf_counter()
            cap.release()
            decode_seconds += time.perf_counter() - started_at

        started_at = time.perf_counter()
        if rgb_frames:
            rgb_array = np.stack(rgb_frames)
            preprocess_seconds += time.perf_counter() - started_at
        else:
            rgb_array = np.empty((0, 0, 0, 3), dtype=np.uint8)

        details = {
            "frame_count": int(len(rgb_frames)),
            "start_frame": int(start_frame),
            "end_frame": int(end_frame),
        }
        _record_execution_duration(
            run_stats,
            "cotracker_frames_read_primary",
            decode_seconds,
            fixation_id=fixation_id,
            details=details,
        )
        _record_execution_duration(
            run_stats,
            "cotracker_cpu_preprocess_primary",
            preprocess_seconds,
            fixation_id=fixation_id,
            details=details,
        )
        _record_execution_timing(
            run_stats,
            "cotracker_clip_prepare_primary",
            task_started_at,
            fixation_id=fixation_id,
            details=details,
        )
        return PreparedCoTrackerCPUClip(
            rgb_frames=rgb_array,
            input_scale=input_scale,
            input_width=input_width,
            input_height=input_height,
        )

    @torch.inference_mode()
    def _upload_prepared_clip(
        self,
        cpu_clip: PreparedCoTrackerCPUClip,
    ) -> Optional[tuple[torch.Tensor, float, int, int]]:
        if not self.available or self.model is None or cpu_clip.frame_count < 2:
            return None
        input_scale = cpu_clip.input_scale
        input_width = cpu_clip.input_width
        input_height = cpu_clip.input_height
        video = torch.from_numpy(cpu_clip.rgb_frames).permute(0, 3, 1, 2).unsqueeze(0).float().to(self.device)

        interp_height, interp_width = self.interp_shape
        video_interp = torch.nn.functional.interpolate(
            video.reshape(-1, 3, input_height, input_width),
            (interp_height, interp_width),
            mode="bilinear",
            align_corners=True,
        ).reshape(1, cpu_clip.frame_count, 3, interp_height, interp_width)
        del video
        return video_interp, input_scale, input_width, input_height

    @torch.inference_mode()
    def _track_prepared_direction(
        self,
        video_interp: torch.Tensor,
        input_scale: float,
        input_width: int,
        input_height: int,
        anchor_xy_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        """Infer one temporal direction from an already prepared frame tensor."""
        if not self.available or self.model is None or video_interp.shape[1] < 2:
            return None
        query_input = np.asarray(anchor_xy_original, dtype=np.float32) * input_scale
        interp_height, interp_width = self.interp_shape
        query_interp = np.array(
            [
                [
                    0.0,
                    query_input[0] * (interp_width - 1) / max(input_width - 1, 1),
                    query_input[1] * (interp_height - 1) / max(input_height - 1, 1),
                ],
            ],
            dtype=np.float32,
        )
        queries = torch.from_numpy(query_interp).unsqueeze(0).to(self.device)

        if self.config.cotracker_mixed_precision and self.device.startswith("cuda"):
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                tracks, visibilities, confidence, _ = self.model(video=video_interp, queries=queries, iters=6)
        else:
            tracks, visibilities, confidence, _ = self.model(video=video_interp, queries=queries, iters=6)
        tracks = tracks[0, :, 0].detach().float().cpu().numpy()
        visibilities = visibilities[0, :, 0].detach().float().cpu().numpy()
        confidence = confidence[0, :, 0].detach().float().cpu().numpy()

        tracks[:, 0] *= (input_width - 1) / max(interp_width - 1, 1)
        tracks[:, 1] *= (input_height - 1) / max(interp_height - 1, 1)
        tracks /= input_scale
        tracks[0] = np.asarray(anchor_xy_original, dtype=np.float32)
        return {"tracks": tracks, "visibility": visibilities, "confidence": confidence}

    @torch.inference_mode()
    def _track_prepared_control_points_direction(
        self,
        video_interp: torch.Tensor,
        input_scale: float,
        input_width: int,
        input_height: int,
        anchor_points_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        """Track a bounded set of visual controls independently of the gaze."""
        points = np.asarray(anchor_points_original, dtype=np.float32).reshape(-1, 2)
        if not self.available or self.model is None or video_interp.shape[1] < 2 or len(points) < 4:
            return None
        query_input = points * input_scale
        interp_height, interp_width = self.interp_shape
        query_interp = np.column_stack(
            (
                np.zeros(len(points), dtype=np.float32),
                query_input[:, 0] * (interp_width - 1) / max(input_width - 1, 1),
                query_input[:, 1] * (interp_height - 1) / max(input_height - 1, 1),
            )
        ).astype(np.float32)
        queries = torch.from_numpy(query_interp).unsqueeze(0).to(self.device)
        if self.config.cotracker_mixed_precision and self.device.startswith("cuda"):
            with torch.autocast(device_type="cuda", dtype=torch.float16):
                tracks, visibilities, confidence, _ = self.model(video=video_interp, queries=queries, iters=6)
        else:
            tracks, visibilities, confidence, _ = self.model(video=video_interp, queries=queries, iters=6)
        tracks = tracks[0].detach().float().cpu().numpy()
        visibilities = visibilities[0].detach().float().cpu().numpy()
        confidence = confidence[0].detach().float().cpu().numpy()
        tracks[..., 0] *= (input_width - 1) / max(interp_width - 1, 1)
        tracks[..., 1] *= (input_height - 1) / max(interp_height - 1, 1)
        tracks /= input_scale
        tracks[0] = points
        return {"tracks": tracks, "visibility": visibilities, "confidence": confidence}

    @torch.inference_mode()
    def track_control_points_bidirectional(
        self,
        frames_bgr: Optional[list[np.ndarray]],
        anchor_index: int,
        anchor_points_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        """Track paired scene/action visual controls in both directions.

        This method accepts scene features from a validated MASt3R pair. It
        never receives or tracks the gaze sample itself.
        """
        points = np.asarray(anchor_points_original, dtype=np.float32).reshape(-1, 2)
        length = len(frames_bgr or [])
        anchor_index = int(anchor_index)
        if not self.available or self.model is None or length < 2 or len(points) < 4:
            return None
        if anchor_index < 0 or anchor_index >= length:
            raise ValueError(f"anchor_index out of range: {anchor_index}")
        prepared = self._prepare_video(frames_bgr or [])
        if prepared is None:
            return None
        video_interp, input_scale, input_width, input_height = prepared
        backward_video = None
        try:
            forward_raw = self._track_prepared_control_points_direction(
                video_interp[:, anchor_index:], input_scale, input_width, input_height, points
            )
            backward_video = torch.flip(video_interp[:, : anchor_index + 1], dims=(1,))
            del video_interp
            video_interp = None
            backward_raw = self._track_prepared_control_points_direction(
                backward_video, input_scale, input_width, input_height, points
            )
            del backward_video
            backward_video = None
            if forward_raw is None and backward_raw is None:
                return None
            shape = (length, len(points), 2)
            forward_xy = np.full(shape, np.nan, dtype=np.float32)
            backward_xy = np.full(shape, np.nan, dtype=np.float32)
            forward_confidence = np.full((length, len(points)), np.nan, dtype=np.float32)
            backward_confidence = np.full((length, len(points)), np.nan, dtype=np.float32)
            forward_visibility = np.full((length, len(points)), np.nan, dtype=np.float32)
            backward_visibility = np.full((length, len(points)), np.nan, dtype=np.float32)
            if forward_raw is not None:
                forward_length = min(len(forward_raw["tracks"]), length - anchor_index)
                forward_xy[anchor_index : anchor_index + forward_length] = forward_raw["tracks"][:forward_length]
                forward_confidence[anchor_index : anchor_index + forward_length] = forward_raw["confidence"][:forward_length]
                forward_visibility[anchor_index : anchor_index + forward_length] = forward_raw["visibility"][:forward_length]
            if backward_raw is not None:
                backward_length = min(len(backward_raw["tracks"]), anchor_index + 1)
                backward_xy[anchor_index - backward_length + 1 : anchor_index + 1] = backward_raw["tracks"][:backward_length][::-1]
                backward_confidence[anchor_index - backward_length + 1 : anchor_index + 1] = backward_raw["confidence"][:backward_length][::-1]
                backward_visibility[anchor_index - backward_length + 1 : anchor_index + 1] = backward_raw["visibility"][:backward_length][::-1]
            forward_xy[anchor_index] = points
            backward_xy[anchor_index] = points
            forward_confidence[anchor_index] = 1.0
            backward_confidence[anchor_index] = 1.0
            forward_visibility[anchor_index] = 1.0
            backward_visibility[anchor_index] = 1.0
            return {
                "forward_xy": forward_xy,
                "backward_xy": backward_xy,
                "forward_confidence": forward_confidence,
                "backward_confidence": backward_confidence,
                "forward_visibility": forward_visibility,
                "backward_visibility": backward_visibility,
                "anchor_index": np.asarray(anchor_index, dtype=np.int64),
            }
        finally:
            if video_interp is not None:
                del video_interp
            if backward_video is not None:
                del backward_video
            empty_cache(self.device)

    @torch.inference_mode()
    def _track_direction(
        self,
        frames_bgr: list[np.ndarray],
        anchor_xy_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        """Compatibility helper to run one direction from decoded frames."""
        prepared = self._prepare_video(frames_bgr)
        if prepared is None:
            return None
        video_interp, input_scale, input_width, input_height = prepared
        return self._track_prepared_direction(
            video_interp,
            input_scale,
            input_width,
            input_height,
            anchor_xy_original,
        )

    @torch.inference_mode()
    def _track_single_clip_bidirectional(
        self,
        frames_bgr: Optional[list[np.ndarray]],
        anchor_index: int,
        anchor_xy_original: np.ndarray,
        *,
        cpu_clip: Optional[PreparedCoTrackerCPUClip] = None,
    ) -> Optional[dict[str, np.ndarray]]:
        length = cpu_clip.frame_count if cpu_clip is not None else len(frames_bgr or [])
        if length < 2:
            return None
        forward_xy = np.full((length, 2), np.nan, dtype=np.float32)
        backward_xy = np.full((length, 2), np.nan, dtype=np.float32)
        forward_confidence = np.full(length, np.nan, dtype=np.float32)
        backward_confidence = np.full(length, np.nan, dtype=np.float32)
        forward_visibility = np.full(length, np.nan, dtype=np.float32)
        backward_visibility = np.full(length, np.nan, dtype=np.float32)

        prepared = (
            self._upload_prepared_clip(cpu_clip)
            if cpu_clip is not None
            else self._prepare_video(frames_bgr or [])
        )
        if prepared is None:
            return None
        video_interp, input_scale, input_width, input_height = prepared
        backward_video = None
        try:
            forward_raw = self._track_prepared_direction(
                video_interp[:, anchor_index:],
                input_scale,
                input_width,
                input_height,
                anchor_xy_original,
            )
            if forward_raw is not None:
                forward_length = min(len(forward_raw["tracks"]), length - anchor_index)
                forward_xy[anchor_index : anchor_index + forward_length] = forward_raw["tracks"][:forward_length]
                forward_confidence[anchor_index : anchor_index + forward_length] = np.minimum(
                    forward_raw["visibility"][:forward_length], forward_raw["confidence"][:forward_length]
                )
                forward_visibility[anchor_index : anchor_index + forward_length] = forward_raw["visibility"][:forward_length]

            backward_video = torch.flip(video_interp[:, : anchor_index + 1], dims=(1,))
            del video_interp
            video_interp = None
            backward_raw = self._track_prepared_direction(
                backward_video,
                input_scale,
                input_width,
                input_height,
                anchor_xy_original,
            )
            del backward_video
            backward_video = None
            if backward_raw is not None:
                backward_length = min(len(backward_raw["tracks"]), anchor_index + 1)
                backward_xy[anchor_index - backward_length + 1 : anchor_index + 1] = backward_raw["tracks"][
                    :backward_length
                ][::-1]
                backward_confidence[anchor_index - backward_length + 1 : anchor_index + 1] = np.minimum(
                    backward_raw["visibility"][:backward_length], backward_raw["confidence"][:backward_length]
                )[::-1]
                backward_visibility[anchor_index - backward_length + 1 : anchor_index + 1] = backward_raw[
                    "visibility"
                ][:backward_length][::-1]
        finally:
            if video_interp is not None:
                del video_interp
            if backward_video is not None:
                del backward_video
            empty_cache(self.device)

        if forward_raw is None and backward_raw is None:
            return None
        forward_xy[anchor_index] = np.asarray(anchor_xy_original, dtype=np.float32)
        backward_xy[anchor_index] = np.asarray(anchor_xy_original, dtype=np.float32)
        forward_confidence[anchor_index] = max(float(forward_confidence[anchor_index]), 1.0)
        backward_confidence[anchor_index] = max(float(backward_confidence[anchor_index]), 1.0)
        forward_visibility[anchor_index] = max(float(forward_visibility[anchor_index]), 1.0)
        backward_visibility[anchor_index] = max(float(backward_visibility[anchor_index]), 1.0)
        return {
            "forward_xy": forward_xy,
            "backward_xy": backward_xy,
            "forward_confidence": forward_confidence,
            "backward_confidence": backward_confidence,
            "forward_visibility": forward_visibility,
            "backward_visibility": backward_visibility,
            "anchor_index": np.asarray(anchor_index, dtype=np.int64),
        }

    @torch.inference_mode()
    def track_bidirectional(
        self,
        frames_bgr: Optional[list[np.ndarray]],
        anchor_index: int,
        anchor_xy_original: np.ndarray,
        *,
        cpu_clip: Optional[PreparedCoTrackerCPUClip] = None,
    ) -> Optional[dict[str, np.ndarray]]:
        """Track independently from one validated anchor in both directions.

        The old implementation ran a forward pass and then started a reverse
        pass from the *forward endpoint*.  That made the reverse result depend
        on the very track it was supposed to validate.  V2 starts both passes
        at the validated anchor and places their results back on the shared
        fixation timeline.  No pass failure invalidates the other direction.
        """
        if not self.available or self.model is None:
            return None
        if cpu_clip is None and not frames_bgr:
            return None
        length = cpu_clip.frame_count if cpu_clip is not None else len(frames_bgr or [])
        if length < 2:
            return None
        anchor_index = int(anchor_index)
        if anchor_index < 0 or anchor_index >= length:
            raise ValueError(f"anchor_index out of range: {anchor_index}")

        active_cpu_clip = cpu_clip
        for attempt in range(3):
            try:
                if active_cpu_clip is not None:
                    active_cpu_clip = self._resize_cpu_clip_if_needed(active_cpu_clip)
                if length <= self.max_chunk_frames:
                    return self._track_single_clip_bidirectional(
                        frames_bgr,
                        anchor_index,
                        anchor_xy_original,
                        cpu_clip=active_cpu_clip,
                    )

                chunks = iter_tracking_chunks(
                    length,
                    anchor_index,
                    self.max_chunk_frames,
                    self.chunk_overlap_frames,
                )
                fwd_xy_chunks: list[tuple[int, int, np.ndarray, np.ndarray]] = []
                bwd_xy_chunks: list[tuple[int, int, np.ndarray, np.ndarray]] = []
                fwd_conf_chunks: list[tuple[int, int, np.ndarray, np.ndarray]] = []
                bwd_conf_chunks: list[tuple[int, int, np.ndarray, np.ndarray]] = []
                known_xy = np.full((length, 2), np.nan, dtype=np.float32)
                known_xy[anchor_index] = np.asarray(anchor_xy_original, dtype=np.float32)

                for c_start, c_end, q_local in chunks:
                    q_global = c_start + q_local
                    query_xy = (
                        known_xy[q_global]
                        if np.isfinite(known_xy[q_global]).all()
                        else np.asarray(anchor_xy_original, dtype=np.float32)
                    )
                    sub_cpu_clip = (
                        PreparedCoTrackerCPUClip(
                            rgb_frames=active_cpu_clip.rgb_frames[c_start:c_end],
                            input_scale=active_cpu_clip.input_scale,
                            input_width=active_cpu_clip.input_width,
                            input_height=active_cpu_clip.input_height,
                        )
                        if active_cpu_clip is not None
                        else None
                    )
                    sub_frames_bgr = frames_bgr[c_start:c_end] if frames_bgr is not None else None
                    sub_res = self._track_single_clip_bidirectional(
                        sub_frames_bgr,
                        q_local,
                        query_xy,
                        cpu_clip=sub_cpu_clip,
                    )
                    if sub_res is None:
                        continue
                    fwd_xy_chunks.append((c_start, c_end, sub_res["forward_xy"], sub_res["forward_visibility"]))
                    bwd_xy_chunks.append((c_start, c_end, sub_res["backward_xy"], sub_res["backward_visibility"]))
                    fwd_conf_chunks.append((c_start, c_end, sub_res["forward_xy"], sub_res["forward_confidence"]))
                    bwd_conf_chunks.append((c_start, c_end, sub_res["backward_xy"], sub_res["backward_confidence"]))
                    merged_sub = merge_bidirectional_tracks(
                        sub_res["forward_xy"],
                        sub_res["forward_confidence"],
                        sub_res["backward_xy"],
                        sub_res["backward_confidence"],
                        max_disagreement_px=self.config.cotracker_max_fb_error_px,
                    )
                    for local_idx in range(c_end - c_start):
                        global_idx = c_start + local_idx
                        if not np.isfinite(known_xy[global_idx]).all():
                            cand_xy = merged_sub["action_xy"][local_idx]
                            if np.isfinite(cand_xy).all():
                                known_xy[global_idx] = cand_xy
                            elif np.isfinite(sub_res["forward_xy"][local_idx]).all():
                                known_xy[global_idx] = sub_res["forward_xy"][local_idx]
                            elif np.isfinite(sub_res["backward_xy"][local_idx]).all():
                                known_xy[global_idx] = sub_res["backward_xy"][local_idx]

                if not fwd_xy_chunks and not bwd_xy_chunks:
                    return None
                forward_xy, forward_visibility = merge_tracking_chunk_outputs(
                    length, anchor_index, anchor_xy_original, fwd_xy_chunks
                )
                backward_xy, backward_visibility = merge_tracking_chunk_outputs(
                    length, anchor_index, anchor_xy_original, bwd_xy_chunks
                )
                _, forward_confidence = merge_tracking_chunk_outputs(
                    length, anchor_index, anchor_xy_original, fwd_conf_chunks
                )
                _, backward_confidence = merge_tracking_chunk_outputs(
                    length, anchor_index, anchor_xy_original, bwd_conf_chunks
                )
                return {
                    "forward_xy": forward_xy,
                    "backward_xy": backward_xy,
                    "forward_confidence": forward_confidence,
                    "backward_confidence": backward_confidence,
                    "forward_visibility": forward_visibility,
                    "backward_visibility": backward_visibility,
                    "anchor_index": np.asarray(anchor_index, dtype=np.int64),
                }
            except Exception as exc:
                if not is_cuda_oom(exc, torch_module=torch):
                    raise
                release_cuda_temporaries(torch, device=self.device)
                if attempt == 0:
                    self.effective_max_side = min(self.effective_max_side, 512)
                    self.max_chunk_frames = min(self.max_chunk_frames, 32)
                    if self.memory_plan is not None:
                        degraded_plan = degrade_sync_memory_plan(
                            self.memory_plan, stage="cotracker_track", reason=str(exc)
                        )
                        if degraded_plan is not None:
                            self.memory_plan = degraded_plan
                    diag = {
                        "stage": "cotracker_track_bidirectional",
                        "event": "cuda_oom_retry",
                        "effective_max_side": self.effective_max_side,
                        "max_chunk_frames": self.max_chunk_frames,
                        "error": str(exc),
                    }
                    self.stage_diagnostics.append(diag)
                    self.logger.log(
                        "cotracker_oom_retry",
                        "CoTracker CUDA OOM; retrying with reduced input side and chunk length",
                        status="warning",
                        effective_max_side=self.effective_max_side,
                        max_chunk_frames=self.max_chunk_frames,
                    )
                    continue
                diag = {
                    "stage": "cotracker_track_bidirectional",
                    "event": "cuda_oom_skip_fixation",
                    "error": str(exc),
                }
                self.stage_diagnostics.append(diag)
                self.logger.log(
                    "cotracker_oom_skip",
                    "CoTracker skipped for fixation after retry CUDA OOM",
                    status="warning",
                )
                return None
        return None

    def track(
        self,
        frames_bgr: list[np.ndarray],
        anchor_xy_original: np.ndarray,
    ) -> Optional[dict[str, np.ndarray]]:
        """Compatibility wrapper for callers of the old forward-only method."""
        tracked = self.track_bidirectional(frames_bgr, 0, anchor_xy_original)
        if tracked is None:
            return None
        merged = merge_bidirectional_tracks(
            tracked["forward_xy"],
            tracked["forward_confidence"],
            tracked["backward_xy"],
            tracked["backward_confidence"],
            max_disagreement_px=self.config.cotracker_max_fb_error_px,
        )
        return {
            "tracks": merged["action_xy"],
            "track_confidence": merged["confidence"],
            "valid": merged["valid"],
            "forward_xy": tracked["forward_xy"],
            "backward_xy": tracked["backward_xy"],
            "forward_confidence": tracked["forward_confidence"],
            "backward_confidence": tracked["backward_confidence"],
            "forward_backward_error_px": merged["forward_backward_error_px"],
            "forward_backward_consistent": merged["forward_backward_consistent"],
            "mapping_source": merged["mapping_source"],
        }


class _PinnedSubmoduleStager:
    """Stage a submodule's parameters/buffers between pinned CPU RAM and CUDA."""

    def __init__(self, module: torch.nn.Module) -> None:
        self.module = module
        self.tensors: list[torch.Tensor] = (
            list(module.parameters()) + list(module.buffers())
        )
        self.cpu_pinned: list[torch.Tensor] = []
        for tensor in self.tensors:
            cpu_tensor = tensor.detach().to("cpu")
            try:
                cpu_tensor = cpu_tensor.pin_memory()
            except Exception:
                pass
            self.cpu_pinned.append(cpu_tensor)
        self.on_cuda = any(t.device.type == "cuda" for t in self.tensors)

    def offload_to_cpu(self) -> None:
        if not self.on_cuda and all(t.device.type == "cpu" for t in self.tensors):
            return
        for tensor, cpu_tensor in zip(self.tensors, self.cpu_pinned):
            tensor.data = cpu_tensor
        self.on_cuda = False

    def load_to_cuda(self, device: str) -> None:
        if self.on_cuda:
            return
        for tensor, cpu_tensor in zip(self.tensors, self.cpu_pinned):
            tensor.data = cpu_tensor.to(device, non_blocking=True)
        self.on_cuda = True


def _module_tensor_storage_bytes(module: torch.nn.Module) -> int:
    """Measure unique parameter/buffer storage without copying model tensors."""
    storages: set[tuple[str, int]] = set()
    total_bytes = 0
    for tensor in list(module.parameters()) + list(module.buffers()):
        try:
            storage = tensor.untyped_storage()
            key = (str(tensor.device), int(storage.data_ptr()))
            size = int(storage.nbytes())
        except Exception:
            key = (str(tensor.device), id(tensor))
            size = int(tensor.numel()) * int(tensor.element_size())
        if key in storages:
            continue
        storages.add(key)
        total_bytes += size
    return total_bytes


class Mast3RMatcher:
    """Load MASt3R once and return sparse reciprocal descriptor matches."""

    def __init__(
        self,
        config: Config,
        logger: CsvLogger,
        device: str,
        memory_plan: Optional[CudaMemoryPlan] = None,
    ) -> None:
        self.config = config
        self.logger = logger
        self.device = device
        self.memory_plan = memory_plan
        self.stage_diagnostics: list[dict[str, Any]] = []
        requested_match_device = str(config.mast3r_match_device).strip().lower()
        if requested_match_device == "auto":
            if memory_plan is not None and memory_plan.mast3r_matcher_device in {"cpu", "cuda"}:
                if memory_plan.mast3r_matcher_device == "cuda" and str(device).startswith("cuda"):
                    self.correspondence_device = device
                else:
                    self.correspondence_device = "cpu"
            else:
                self.correspondence_device = device if str(device).startswith("cuda") else "cpu"
        elif requested_match_device == "cuda":
            if not torch.cuda.is_available():
                raise RuntimeError("CUDA correspondence matching was requested, but CUDA is unavailable")
            self.correspondence_device = device if str(device).startswith("cuda") else "cuda"
        elif requested_match_device == "cpu":
            self.correspondence_device = "cpu"
        else:
            raise ValueError("mast3r_match_device must be 'cpu', 'cuda', or 'auto'")
        self.model: Any = None
        self.symmetric_inference: Any = None
        self._default_symmetric_inference: Any = None
        self.extract_correspondences: Any = None
        self.ImgNorm: Any = None
        self._enc_stager: Optional[_PinnedSubmoduleStager] = None
        self._dec_stager: Optional[_PinnedSubmoduleStager] = None
        self._resident_cuda = False
        self._resident_path_was_enabled = False
        self._resident_cleanup_interval = 32
        self._resident_cleanup_count = 0
        self._resident_cleanup_seconds = 0.0
        self._resident_fallback_count = 0
        self._resident_completed_matches = 0
        self._resident_last_cleanup_match = 0
        self._resident_last_cleanup_reason: Optional[str] = None
        self._resident_model_parameter_bytes = 0
        self._close_cleanup_seconds = 0.0
        self._closed = False
        self.residency_decision: dict[str, Any] = {}
        self.cache: dict[tuple[int, int], CorrespondenceSet] = {}
        self.available = False
        self.match_invocation_count = 0

        if config.mast3r_weights is None or not config.mast3r_weights.is_file():
            raise FileNotFoundError(f"MASt3R checkpoint not found: {config.mast3r_weights}")

        package_root = config.package_root or (config.input_dir.parent / "github_package")
        package_dir = package_root / "mast3r"
        dust3r_dir = package_dir / "dust3r"
        for path in (package_dir, dust3r_dir):
            if str(path) not in sys.path:
                sys.path.insert(0, str(path))

        from dust3r.utils.image import ImgNorm
        from mast3r.cloud_opt.sparse_ga import extract_correspondences, symmetric_inference
        from mast3r.model import AsymmetricMASt3R

        self.ImgNorm = ImgNorm
        self.symmetric_inference = symmetric_inference
        self._default_symmetric_inference = symmetric_inference
        self.extract_correspondences = extract_correspondences

        logger.log(
            "mast3r_init",
            "Loading MASt3R checkpoint",
            input_file=str(config.mast3r_weights),
            device=device,
            correspondence_device=self.correspondence_device,
        )
        t0 = time.time()
        try:
            model = AsymmetricMASt3R.from_pretrained(str(config.mast3r_weights)).eval()
            staged_names = (
                "enc_blocks",
                "dec_blocks",
                "dec_blocks2",
                "downstream_head1",
                "downstream_head2",
            )
            cuda_model_path = (
                str(device).startswith("cuda")
                and torch.cuda.is_available()
                and all(hasattr(model, name) for name in staged_names)
            )
            if cuda_model_path:
                model_bytes = _module_tensor_storage_bytes(model)
                self._resident_model_parameter_bytes = model_bytes
                if bool(getattr(config, "enable_mast3r_resident_cuda", True)):
                    self.residency_decision = sync_mast3r_resident_capacity(
                        memory_plan
                        if memory_plan is not None
                        else CudaMemoryPlan(
                            pipeline="sync_gaze_transfer",
                            requested_device=str(device),
                            resolved_device=str(device),
                            tier="unprobed_cuda",
                            can_initialize_required=True,
                            reason_code="CUDA_PROBE_UNAVAILABLE",
                            reason_message="CUDA capacity plan was not supplied.",
                            required_min_free_bytes=0,
                            observed_free_bytes=None,
                            observed_total_bytes=None,
                            component_residency={"mast3r": "gpu"},
                        ),
                        model_bytes,
                    )
                else:
                    self.residency_decision = {
                        "eligible": False,
                        "reason": "resident_cuda_disabled_by_config",
                        "model_parameter_bytes": model_bytes,
                    }
                resident_requested = bool(self.residency_decision["eligible"])
                if resident_requested:
                    try:
                        self.model = model.to(device).eval()
                        self._resident_cuda = True
                        self._resident_path_was_enabled = True
                    except Exception as exc:
                        if not is_cuda_oom(exc, torch_module=torch):
                            raise
                        release_cuda_temporaries(torch, device=device)
                        model.to("cpu")
                        self.residency_decision["eligible"] = False
                        self.residency_decision["reason"] = "resident_model_init_oom_fell_back_to_staging"
                        self.residency_decision["initialization_oom"] = str(exc)
                        logger.log(
                            "mast3r_residency",
                            "Resident MASt3R initialization ran out of VRAM; using pinned staging",
                            status="warning",
                            **self.residency_decision,
                        )
                if not self._resident_cuda:
                    self._initialize_staged_model(model, staged_names, device)
                logger.log(
                    "mast3r_residency",
                    "Selected MASt3R weight residency",
                    status="ok",
                    residency="resident_cuda" if self._resident_cuda else "pinned_staged",
                    **self.residency_decision,
                )
            else:
                self.model = model.to(device).eval()
        except Exception as exc:
            if is_cuda_oom(exc, torch_module=torch):
                release_cuda_temporaries(torch, device=device)
                raise RuntimeError(f"[MAST3R_INIT_CUDA_OOM] {exc}") from exc
            raise
        self.available = True
        logger.log(
            "mast3r_init",
            "MASt3R model loaded",
            input_file=str(config.mast3r_weights),
            device=device,
            elapsed_sec=round(time.time() - t0, 3),
        )

    def _initialize_staged_model(
        self,
        model: torch.nn.Module,
        staged_names: Sequence[str],
        device: str,
    ) -> None:
        """Keep the established pinned-CPU staging path for constrained VRAM."""
        self._enc_stager = _PinnedSubmoduleStager(model.enc_blocks)
        self._dec_stager = _PinnedSubmoduleStager(
            torch.nn.ModuleList(
                [
                    model.dec_blocks,
                    model.dec_blocks2,
                    model.downstream_head1,
                    model.downstream_head2,
                ]
            )
        )
        self._enc_stager.offload_to_cpu()
        self._dec_stager.offload_to_cpu()
        for name, child in model.named_children():
            if name not in staged_names:
                child.to(device)
        for param in model.parameters(recurse=False):
            param.data = param.data.to(device)
        for buf in model.buffers(recurse=False):
            buf.data = buf.data.to(device)
        self.model = model.eval()

    def _switch_resident_model_to_staged(self) -> None:
        """Move resident weights back to CPU after OOM and restore staging."""
        if not self._resident_cuda or self.model is None:
            return
        self.model.to("cpu")
        staged_names = (
            "enc_blocks",
            "dec_blocks",
            "dec_blocks2",
            "downstream_head1",
            "downstream_head2",
        )
        self._initialize_staged_model(self.model, staged_names, self.device)
        self._resident_cuda = False
        self._resident_fallback_count += 1
        self.residency_decision["eligible"] = False
        self.residency_decision["reason"] = "resident_match_oom_fell_back_to_staging"

    def _maybe_cleanup_resident(self, timing_sink: Optional[dict[str, Any]]) -> None:
        """Avoid per-match collection while retaining periodic and pressure cleanup."""
        self._resident_completed_matches += 1
        reason: Optional[str] = None
        since_cleanup = self._resident_completed_matches - self._resident_last_cleanup_match
        if since_cleanup >= self._resident_cleanup_interval:
            reason = "periodic"
        elif since_cleanup >= 8:
            try:
                free_bytes, _total_bytes = torch.cuda.mem_get_info(self.device)
                if int(free_bytes) < max(1 * 1024**3, self._resident_model_parameter_bytes // 4):
                    reason = "memory_pressure"
            except Exception:
                # A transient telemetry failure must not affect matching.
                pass
        if reason is None:
            return
        started_at = time.perf_counter()
        release_cuda_temporaries(torch, device=self.device)
        elapsed = max(0.0, time.perf_counter() - started_at)
        self._resident_cleanup_count += 1
        self._resident_cleanup_seconds += elapsed
        self._resident_last_cleanup_match = self._resident_completed_matches
        self._resident_last_cleanup_reason = reason
        if timing_sink is not None:
            _record_execution_duration(
                timing_sink,
                "mast3r_resident_cleanup",
                elapsed,
                details={"reason": reason, "match_count": self._resident_completed_matches},
            )

    def runtime_metrics(self) -> dict[str, Any]:
        if self._resident_cuda:
            residency = "resident_cuda"
        elif self._enc_stager is not None:
            residency = "pinned_staged"
        else:
            residency = str(self.device)
        return {
            "mast3r_weight_residency": residency,
            "mast3r_residency_decision": dict(self.residency_decision),
            "mast3r_model_parameter_bytes": self._resident_model_parameter_bytes,
            "mast3r_resident_fallback_count": self._resident_fallback_count,
            "mast3r_resident_cleanup_count": self._resident_cleanup_count,
            "mast3r_resident_cleanup_seconds": round(self._resident_cleanup_seconds, 6),
            "mast3r_resident_last_cleanup_reason": self._resident_last_cleanup_reason,
            "mast3r_close_cleanup_seconds": round(self._close_cleanup_seconds, 6),
            "mast3r_match_invocations": self.match_invocation_count,
        }

    def close(self) -> None:
        """Release model and staging references once matching has completed."""
        if self._closed:
            return
        self._closed = True
        self.model = None
        self._enc_stager = None
        self._dec_stager = None
        self.cache.clear()
        started_at = time.perf_counter()
        release_cuda_temporaries(torch, device=self.device)
        elapsed = max(0.0, time.perf_counter() - started_at)
        self._close_cleanup_seconds += elapsed
        if self._resident_path_was_enabled:
            self._resident_cleanup_count += 1
            self._resident_cleanup_seconds += elapsed
            self._resident_last_cleanup_reason = "run_end"

    def _staged_symmetric_descriptors(
        self,
        scene_view: dict[str, Any],
        action_view: dict[str, Any],
    ) -> tuple[list[torch.Tensor], list[torch.Tensor]]:
        use_staging = not self._resident_cuda
        if use_staging:
            assert self._enc_stager is not None and self._dec_stager is not None
        shape1 = scene_view["true_shape"]
        shape2 = action_view["true_shape"]
        if not torch.is_tensor(shape1):
            shape1 = torch.from_numpy(shape1)
        if not torch.is_tensor(shape2):
            shape2 = torch.from_numpy(shape2)
        shape1 = shape1.to(self.device, non_blocking=True)
        shape2 = shape2.to(self.device, non_blocking=True)
        img1 = scene_view["img"].to(self.device, non_blocking=True)
        img2 = action_view["img"].to(self.device, non_blocking=True)

        if use_staging:
            self._dec_stager.offload_to_cpu()
            empty_cache(self.device)
            self._enc_stager.load_to_cuda(self.device)
        feat1, feat2, pos1, pos2 = self.model._encode_image_pairs(
            img1, img2, shape1, shape2
        )
        del img1, img2
        if use_staging:
            self._enc_stager.offload_to_cpu()
            empty_cache(self.device)

        if use_staging:
            self._dec_stager.load_to_cuda(self.device)
        dec1, dec2 = self.model._decoder(feat1, pos1, feat2, pos2)
        with torch.amp.autocast("cuda", enabled=False):
            res11 = self.model._downstream_head(1, [tok.float() for tok in dec1], shape1)
            del dec1
            res21 = self.model._downstream_head(2, [tok.float() for tok in dec2], shape2)
            del dec2
        feat11 = res11["desc"][0].detach()
        qonf11 = res11["desc_conf"][0].detach()
        feat21 = res21["desc"][0].detach()
        qonf21 = res21["desc_conf"][0].detach()
        del res11, res21

        dec2, dec1 = self.model._decoder(feat2, pos2, feat1, pos1)
        del feat1, feat2, pos1, pos2
        with torch.amp.autocast("cuda", enabled=False):
            res22 = self.model._downstream_head(1, [tok.float() for tok in dec2], shape2)
            del dec2
            res12 = self.model._downstream_head(2, [tok.float() for tok in dec1], shape1)
            del dec1
        feat22 = res22["desc"][0].detach()
        qonf22 = res22["desc_conf"][0].detach()
        feat12 = res12["desc"][0].detach()
        qonf12 = res12["desc_conf"][0].detach()
        del res22, res12

        if use_staging:
            self._dec_stager.offload_to_cpu()
            empty_cache(self.device)
        return [feat11, feat21, feat22, feat12], [qonf11, qonf21, qonf22, qonf12]

    def _transform(self, width: int, height: int) -> ImageTransform:
        size = int(self.config.mast3r_size)
        patch_size = 16
        scale = size / max(width, height)
        resized_width = int(round(width * scale))
        resized_height = int(round(height * scale))
        cx, cy = resized_width // 2, resized_height // 2
        half_width = ((2 * cx) // patch_size) * patch_size // 2
        half_height = ((2 * cy) // patch_size) * patch_size // 2
        crop_left = int(round(cx - half_width))
        crop_top = int(round(cy - half_height))
        model_width = int(2 * half_width)
        model_height = int(2 * half_height)
        return ImageTransform(
            original_width=width,
            original_height=height,
            scale=scale,
            resized_width=resized_width,
            resized_height=resized_height,
            crop_left=crop_left,
            crop_top=crop_top,
            model_width=model_width,
            model_height=model_height,
        )

    def _make_view(self, frame_bgr: np.ndarray) -> tuple[dict[str, Any], ImageTransform]:
        from PIL import Image

        height, width = frame_bgr.shape[:2]
        transform = self._transform(width, height)
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        resample = Image.Resampling.LANCZOS if max(width, height) > self.config.mast3r_size else Image.Resampling.BICUBIC
        resized = pil.resize((transform.resized_width, transform.resized_height), resample=resample)
        cropped = resized.crop(
            (
                transform.crop_left,
                transform.crop_top,
                transform.crop_left + transform.model_width,
                transform.crop_top + transform.model_height,
            )
        )
        tensor = self.ImgNorm(cropped)[None]
        view = {
            "img": tensor,
            "true_shape": np.int32([[transform.model_height, transform.model_width]]),
            "instance": "sync4",
        }
        return view, transform

    def prepare_view_pair(
        self,
        frame_pair: tuple[int, int],
        scene_frame_bgr: np.ndarray,
        action_frame_bgr: np.ndarray,
    ) -> PreparedMast3RViewPair:
        """Prepare the same CPU image views used by ``match`` without inference."""
        started_at = time.perf_counter()
        scene_view, scene_transform = self._make_view(scene_frame_bgr)
        action_view, action_transform = self._make_view(action_frame_bgr)
        if scene_view["img"].device.type != "cpu" or action_view["img"].device.type != "cpu":
            raise RuntimeError("MASt3R view prefetch must produce CPU tensors")
        return PreparedMast3RViewPair(
            frame_pair=(int(frame_pair[0]), int(frame_pair[1])),
            scene_view=scene_view,
            scene_transform=scene_transform,
            action_view=action_view,
            action_transform=action_transform,
            prepare_wall_seconds=max(0.0, time.perf_counter() - started_at),
        )

    @staticmethod
    def _normalize_confidence(confidence_raw: np.ndarray) -> np.ndarray:
        # The released MASt3R checkpoint uses exp confidence with a lower
        # bound of 0 for descriptor confidence, not a [0, 1] probability.
        # This monotonic transform makes the roadmap threshold interpretable.
        return 1.0 - np.exp(-np.clip(confidence_raw.astype(np.float32), 0.0, 20.0))

    def _save_match_profile(self, profiler: Any, profile_index: int, context: dict[str, Any]) -> None:
        """Persist a short operator trace without making it part of mapping output."""
        if profiler is None:
            return
        profile_dir = self.config.output_dir / "profiles"
        profile_dir.mkdir(parents=True, exist_ok=True)
        context_parts = []
        for key, prefix in (("fixation_id", "f"), ("candidate_role", ""), ("scene_frame", "s"), ("action_frame", "a")):
            value = context.get(key)
            if value is None:
                continue
            safe_value = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value)).strip("_")
            if safe_value:
                context_parts.append(f"{prefix}{safe_value}")
        suffix = "_".join(context_parts) or "match"
        stem = f"mast3r_trace_{profile_index:02d}_{suffix}"
        trace_path = profile_dir / f"{stem}.json"
        profiler.export_chrome_trace(str(trace_path))

        summary_path: Optional[Path] = None
        try:
            averages = profiler.key_averages()
            try:
                table = averages.table(sort_by="self_cuda_time_total", row_limit=80)
            except (KeyError, RuntimeError, AttributeError):
                table = averages.table(sort_by="self_device_time_total", row_limit=80)
            summary_path = profile_dir / f"{stem}_operators.txt"
            summary_path.write_text(table, encoding="utf-8")
        except Exception as exc:
            self.logger.log(
                "mast3r_profile",
                "Operator summary was unavailable; Chrome trace was still saved",
                status="warning",
                trace_file=str(trace_path),
                error=str(exc),
            )
        self.logger.log(
            "mast3r_profile",
            "Saved representative MASt3R CPU/CUDA operator trace",
            status="ok",
            trace_file=str(trace_path),
            operator_summary_file=str(summary_path) if summary_path else None,
            **context,
        )

    def match(
        self,
        scene_frame_bgr: np.ndarray,
        action_frame_bgr: np.ndarray,
        *,
        timing_sink: Optional[dict[str, Any]] = None,
        timing_context: Optional[dict[str, Any]] = None,
        prepared_views: Optional[PreparedMast3RViewPair] = None,
    ) -> CorrespondenceSet:
        context = dict(timing_context or {})
        fixation_id = context.get("fixation_id")
        self.match_invocation_count += 1
        profile_index = self.match_invocation_count
        profile_this_match = 0 < self.config.profile_mast3r_matches >= profile_index
        profile_details = {
            **context,
            "profiled_trace": profile_this_match,
            "match_invocation": profile_index,
            "correspondence_device": self.correspondence_device,
            "view_prefetch_hit": prepared_views is not None,
        }

        def record_wall(stage: str, started_at: float, **details: Any) -> None:
            if timing_sink is None:
                return
            _record_execution_timing(
                timing_sink,
                stage,
                started_at,
                fixation_id=int(fixation_id) if fixation_id is not None else None,
                details={**profile_details, **details},
            )

        expected_pair = (context.get("scene_frame"), context.get("action_frame"))
        if prepared_views is not None:
            prepared_pair = tuple(int(value) for value in prepared_views.frame_pair)
            if all(value is not None for value in expected_pair) and prepared_pair != tuple(
                int(value) for value in expected_pair
            ):
                raise ValueError(
                    f"Prepared MASt3R views are for {prepared_pair}, expected {expected_pair}"
                )
            if (
                prepared_views.scene_view["img"].device.type != "cpu"
                or prepared_views.action_view["img"].device.type != "cpu"
            ):
                raise ValueError("Prepared MASt3R views must remain on CPU until inference")
            scene_view = prepared_views.scene_view
            scene_transform = prepared_views.scene_transform
            action_view = prepared_views.action_view
            action_transform = prepared_views.action_transform
            if timing_sink is not None:
                _record_execution_duration(
                    timing_sink,
                    "mast3r_view_prepare_cpu_prefetch",
                    prepared_views.prepare_wall_seconds,
                    fixation_id=int(fixation_id) if fixation_id is not None else None,
                    details={**profile_details, "prefetch_hit": True, "frame_pair": prepared_pair},
                )
        else:
            started_at = time.perf_counter()
            scene_view, scene_transform = self._make_view(scene_frame_bgr)
            record_wall("mast3r_view_prepare_scene", started_at)
            started_at = time.perf_counter()
            action_view, action_transform = self._make_view(action_frame_bgr)
            record_wall("mast3r_view_prepare_action", started_at)

        activities = [torch.profiler.ProfilerActivity.CPU]
        cuda_enabled = self.device.startswith("cuda") and torch.cuda.is_available()
        if cuda_enabled:
            activities.append(torch.profiler.ProfilerActivity.CUDA)

        results: Any = None
        features: Optional[list[torch.Tensor]] = None
        confidences: Optional[list[torch.Tensor]] = None
        xy1: Any = None
        xy2: Any = None
        confidence: Any = None
        descriptor_payload_bytes = 0
        profiler: Any = None
        inference_start_event: Any = None
        inference_end_event: Any = None

        # A resident attempt may OOM, the first staged retry may still OOM in
        # CUDA correspondence search, and the final same-pair attempt then
        # uses CPU correspondence search. Keep all three retries bounded.
        for attempt in range(3):
            profile_details["correspondence_device"] = self.correspondence_device
            profiler_context = (
                torch.profiler.profile(
                    activities=activities,
                    record_shapes=False,
                    profile_memory=False,
                    with_stack=False,
                )
                if (profile_this_match and attempt == 0)
                else nullcontext()
            )
            inference_start_event = torch.cuda.Event(enable_timing=True) if cuda_enabled else None
            inference_end_event = torch.cuda.Event(enable_timing=True) if cuda_enabled else None
            inference_started_at = time.perf_counter()
            results = None
            features = None
            confidences = None
            try:
                with profiler_context as profiler:
                    with torch.inference_mode():
                        if inference_start_event is not None:
                            inference_start_event.record(torch.cuda.current_stream())
                        with torch.profiler.record_function("MASt3R.symmetric_inference"):
                            if (
                                cuda_enabled
                                and (
                                    self._resident_cuda
                                    or (
                                        self._enc_stager is not None
                                        and self._dec_stager is not None
                                    )
                                )
                                and self.symmetric_inference is self._default_symmetric_inference
                            ):
                                features, confidences = self._staged_symmetric_descriptors(
                                    scene_view,
                                    action_view,
                                )
                            else:
                                results = self.symmetric_inference(
                                    self.model,
                                    scene_view,
                                    action_view,
                                    device=self.device,
                                )
                        if inference_end_event is not None:
                            inference_end_event.record(torch.cuda.current_stream())
                        record_wall("mast3r_inference_host_enqueue", inference_started_at)

                        feature_prepare_started_at = time.perf_counter()
                        if results is not None:
                            features = [result["desc"][0].detach() for result in results]
                            confidences = [result["desc_conf"][0].detach() for result in results]
                            del results
                            results = None
                        assert features is not None and confidences is not None
                        descriptor_payload_bytes = sum(
                            tensor.numel() * tensor.element_size() for tensor in features + confidences
                        )
                        record_wall(
                            "mast3r_feature_tensor_prepare",
                            feature_prepare_started_at,
                            descriptor_payload_bytes=descriptor_payload_bytes,
                        )

                        extract_started_at = time.perf_counter()
                        with torch.profiler.record_function("MASt3R.extract_correspondences_cpu"):
                            xy1, xy2, confidence = self.extract_correspondences(
                                features,
                                confidences,
                                subsample=self.config.mast3r_subsample,
                                device=self.correspondence_device,
                            )
                        record_wall(
                            "mast3r_extract_correspondences_wall",
                            extract_started_at,
                            descriptor_payload_bytes=descriptor_payload_bytes,
                        )
                break
            except Exception as exc:
                results = None
                features = None
                confidences = None
                if self._enc_stager is not None and not self._resident_cuda:
                    self._enc_stager.offload_to_cpu()
                if self._dec_stager is not None and not self._resident_cuda:
                    self._dec_stager.offload_to_cpu()
                if not is_cuda_oom(exc, torch_module=torch):
                    raise
                was_resident = self._resident_cuda
                oom_cleanup_started_at = time.perf_counter()
                release_cuda_temporaries(torch, device=self.device)
                if was_resident:
                    self._resident_cleanup_count += 1
                    self._resident_cleanup_seconds += max(
                        0.0, time.perf_counter() - oom_cleanup_started_at
                    )
                    self._resident_last_cleanup_reason = "oom"
                if self._resident_cuda:
                    try:
                        self._switch_resident_model_to_staged()
                    except Exception as fallback_exc:
                        if is_cuda_oom(fallback_exc, torch_module=torch):
                            raise RuntimeError(
                                f"[MAST3R_MATCH_CUDA_OOM] Resident fallback could not stage weights: {fallback_exc}"
                            ) from fallback_exc
                        raise
                    diag = {
                        "stage": "mast3r_match",
                        "event": "cuda_oom_fallback_staged_resident_weights",
                        "fixation_id": fixation_id,
                        "correspondence_device": self.correspondence_device,
                        "mast3r_size": int(self.config.mast3r_size),
                        "error": str(exc),
                    }
                    self.stage_diagnostics.append(diag)
                    self.logger.log(
                        "mast3r_oom_fallback",
                        "Resident MASt3R ran out of VRAM; retrying the same pair with pinned staging",
                        status="warning",
                        fixation_id=fixation_id,
                        correspondence_device=self.correspondence_device,
                    )
                    continue
                if str(self.correspondence_device).startswith("cuda") and attempt < 2:
                    self.correspondence_device = "cpu"
                    if self.memory_plan is not None:
                        degraded_plan = degrade_sync_memory_plan(
                            self.memory_plan, stage="mast3r_match", reason=str(exc)
                        )
                        if degraded_plan is not None:
                            self.memory_plan = degraded_plan
                    diag = {
                        "stage": "mast3r_match",
                        "event": "cuda_oom_fallback_cpu_correspondence",
                        "fixation_id": fixation_id,
                        "correspondence_device": "cpu",
                        "mast3r_size": int(self.config.mast3r_size),
                        "error": str(exc),
                    }
                    self.stage_diagnostics.append(diag)
                    self.logger.log(
                        "mast3r_oom_fallback",
                        "MASt3R CUDA OOM; retrying with correspondence_device='cpu'",
                        status="warning",
                        fixation_id=fixation_id,
                        correspondence_device="cpu",
                    )
                    continue
                raise RuntimeError(f"[MAST3R_MATCH_CUDA_OOM] {exc}") from exc

        if inference_end_event is not None and timing_sink is not None:
            # extract_correspondences has already copied the returned matches to
            # CPU; synchronize this recorded boundary to make CUDA event timing
            # available without inserting a sync before the CPU extraction.
            inference_end_event.synchronize()
            _record_execution_duration(
                timing_sink,
                "mast3r_inference_cuda_event",
                inference_start_event.elapsed_time(inference_end_event) / 1000.0,
                fixation_id=int(fixation_id) if fixation_id is not None else None,
                details={**profile_details, "descriptor_payload_bytes": descriptor_payload_bytes},
            )

        if profile_this_match and profiler is not None:
            try:
                self._save_match_profile(profiler, profile_index, context)
            except Exception as exc:
                # Export is observational. A trace filesystem/API failure must
                # not discard an otherwise valid mapping result.
                self.logger.log(
                    "mast3r_profile",
                    "Could not save representative operator trace; mapping continues",
                    status="warning",
                    profile_index=profile_index,
                    error=str(exc),
                )

        coordinate_started_at = time.perf_counter()
        xy1 = as_numpy(xy1)
        xy2 = as_numpy(xy2)
        confidence_raw = as_numpy(confidence).astype(np.float32)
        scene_xy = scene_transform.model_to_original(xy1)
        action_xy = action_transform.model_to_original(xy2)

        scene_uv = scene_xy / np.array([scene_frame_bgr.shape[1], scene_frame_bgr.shape[0]], dtype=np.float32)
        action_uv = action_xy / np.array([action_frame_bgr.shape[1], action_frame_bgr.shape[0]], dtype=np.float32)
        valid = (
            np.isfinite(scene_xy).all(axis=1)
            & np.isfinite(action_xy).all(axis=1)
            & (scene_xy[:, 0] >= 0)
            & (scene_xy[:, 0] < scene_frame_bgr.shape[1])
            & (scene_xy[:, 1] >= 0)
            & (scene_xy[:, 1] < scene_frame_bgr.shape[0])
            & (action_xy[:, 0] >= 0)
            & (action_xy[:, 0] < action_frame_bgr.shape[1])
            & (action_xy[:, 1] >= 0)
            & (action_xy[:, 1] < action_frame_bgr.shape[0])
        )
        scene_xy = scene_xy[valid]
        action_xy = action_xy[valid]
        scene_uv = scene_uv[valid]
        action_uv = action_uv[valid]
        confidence_raw = confidence_raw[valid]
        confidence_norm = self._normalize_confidence(confidence_raw)
        record_wall("mast3r_coordinate_unprojection", coordinate_started_at, correspondence_count=int(len(scene_xy)))

        cleanup_started_at = time.perf_counter()
        del features, confidences
        if results is not None:
            del results
        if self._resident_cuda:
            self._maybe_cleanup_resident(timing_sink)
        else:
            gc.collect()
            empty_cache(self.device)
            record_wall("mast3r_match_cleanup", cleanup_started_at)
        return CorrespondenceSet(
            scene_xy=scene_xy,
            action_xy=action_xy,
            scene_uv=scene_uv,
            action_uv=action_uv,
            confidence_raw=confidence_raw,
            confidence_norm=confidence_norm,
            scene_transform=scene_transform,
            action_transform=action_transform,
        )


class _Mast3RViewPrefetcher:
    """Prepare at most one exact frame pair using images already in frame_cache."""

    def __init__(
        self,
        matcher: Mast3RMatcher,
        executor: Optional[ThreadPoolExecutor],
        scene_path: Path,
        action_path: Path,
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
        run_stats: dict[str, Any],
        fixation_id: int,
    ) -> None:
        self.matcher = matcher
        self.executor = executor
        self.scene_path = str(scene_path)
        self.action_path = str(action_path)
        self.frame_cache = frame_cache
        self.run_stats = run_stats
        self.fixation_id = int(fixation_id)
        self.future: Optional[Future[PreparedMast3RViewPair]] = None
        self.future_pair: Optional[tuple[int, int]] = None
        self.closed = False
        for key in (
            "mast3r_view_prefetch_queued",
            "mast3r_view_prefetch_consumed",
            "mast3r_view_prefetch_discarded",
            "mast3r_view_prefetch_cancelled",
            "mast3r_view_prefetch_failed",
            "mast3r_view_prefetch_cache_miss",
        ):
            self.run_stats.setdefault(key, 0)
        self.run_stats.setdefault("mast3r_view_prefetch_wait_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_prepare_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_discard_wait_seconds", 0.0)
        self.run_stats.setdefault("mast3r_view_prefetch_on_demand", 0)

    def _cached_images(self, pair: tuple[int, int]) -> Optional[tuple[np.ndarray, np.ndarray]]:
        scene_key = (self.scene_path, int(pair[0]))
        action_key = (self.action_path, int(pair[1]))
        if scene_key not in self.frame_cache or action_key not in self.frame_cache:
            self.run_stats["mast3r_view_prefetch_cache_miss"] += 1
            return None
        scene = self.frame_cache[scene_key]
        action = self.frame_cache[action_key]
        if scene is None or action is None:
            self.run_stats["mast3r_view_prefetch_cache_miss"] += 1
            return None
        return scene, action

    def _discard_pending(self) -> None:
        future = self.future
        if future is None:
            return
        pair = self.future_pair
        self.future = None
        self.future_pair = None
        if future.cancel():
            self.run_stats["mast3r_view_prefetch_cancelled"] += 1
            return
        wait_started = time.perf_counter()
        try:
            future.result()
        except Exception:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
        wait_seconds = max(0.0, time.perf_counter() - wait_started)
        self.run_stats["mast3r_view_prefetch_discard_wait_seconds"] += wait_seconds
        self.run_stats["mast3r_view_prefetch_discarded"] += 1
        if pair is not None:
            self.run_stats.setdefault("mast3r_view_prefetch_discarded_pairs", []).append(
                [int(pair[0]), int(pair[1])]
            )

    def schedule(self, frame_pair: Optional[tuple[int, int]]) -> None:
        if self.closed or self.executor is None or frame_pair is None:
            return
        pair = (int(frame_pair[0]), int(frame_pair[1]))
        if self.future is not None and self.future_pair == pair:
            return
        if self.future is not None:
            self._discard_pending()
        images = self._cached_images(pair)
        if images is None:
            return
        self.future_pair = pair
        self.future = self.executor.submit(self.matcher.prepare_view_pair, pair, images[0], images[1])
        self.run_stats["mast3r_view_prefetch_queued"] += 1

    def take(self, frame_pair: tuple[int, int]) -> Optional[PreparedMast3RViewPair]:
        if self.closed or self.executor is None:
            return None
        pair = (int(frame_pair[0]), int(frame_pair[1]))
        # Only consume work that was queued before this match. Scheduling the
        # current pair here would turn prefetch into synchronous worker work and
        # falsely report a hit while adding executor overhead.
        if self.future is None or self.future_pair != pair:
            return None
        future = self.future
        if future is None:
            return None
        self.future = None
        self.future_pair = None
        wait_started = time.perf_counter()
        try:
            prepared = future.result()
        except Exception:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
            return None
        wait_seconds = max(0.0, time.perf_counter() - wait_started)
        self.run_stats["mast3r_view_prefetch_consumed"] += 1
        self.run_stats["mast3r_view_prefetch_wait_seconds"] += wait_seconds
        self.run_stats["mast3r_view_prefetch_prepare_seconds"] += prepared.prepare_wall_seconds
        _record_execution_duration(
            self.run_stats,
            "mast3r_view_prefetch_cpu_prepare",
            prepared.prepare_wall_seconds,
            fixation_id=self.fixation_id,
            event_kind="prefetch_work",
            details={"frame_pair": f"{pair[0]}:{pair[1]}", "prefetch_hit": True},
        )
        _record_execution_duration(
            self.run_stats,
            "mast3r_view_prefetch_wait",
            wait_seconds,
            fixation_id=self.fixation_id,
            event_kind="prefetch_wait",
            details={"frame_pair": f"{pair[0]}:{pair[1]}"},
        )
        if tuple(prepared.frame_pair) != pair:
            self.run_stats["mast3r_view_prefetch_failed"] += 1
            raise RuntimeError(
                f"Prefetched MASt3R views for {prepared.frame_pair}, requested {pair}"
            )
        return prepared

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._discard_pending()


# ---------------------------------------------------------------------------
# Input and coordinate preparation
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def as_numpy(value: Any) -> np.ndarray:
    if isinstance(value, np.ndarray):
        return value
    if torch.is_tensor(value):
        return value.detach().cpu().numpy()
    return np.asarray(value)


def empty_cache(device: str) -> None:
    try:
        if str(device).startswith("cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif device == "mps" and hasattr(torch, "mps"):
            torch.mps.empty_cache()
    except Exception:
        pass


def parse_bool_series(series: pd.Series) -> pd.Series:
    return series.astype(str).str.strip().str.lower().isin({"1", "true", "yes", "y", "valid"})


def find_file(input_dir: Path, names: Iterable[str]) -> Path:
    for name in names:
        path = input_dir / name
        if path.is_file():
            return path
    raise FileNotFoundError(f"None of the expected files exist in {input_dir}: {list(names)}")


def load_video_meta(path: Path) -> VideoMeta:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise IOError(f"Could not open video: {path}")
    fps = float(cap.get(cv2.CAP_PROP_FPS))
    width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    frame_count = int(round(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
    cap.release()
    if fps <= 0 or width <= 0 or height <= 0 or frame_count <= 0:
        raise ValueError(f"Invalid video metadata for {path}: {fps=}, {width=}, {height=}, {frame_count=}")
    return VideoMeta(path=path, fps=fps, width=width, height=height, frame_count=frame_count)


def load_video_timestamps(path: Path) -> tuple[np.ndarray, np.ndarray]:
    table = pd.read_csv(path)
    required = {"timestamp", "frame_index"}
    if not required.issubset(table.columns):
        raise ValueError(f"{path} must contain {sorted(required)}, got {list(table.columns)}")
    timestamp = pd.to_numeric(table["timestamp"], errors="coerce").to_numpy(dtype=np.float64)
    frame_index = pd.to_numeric(table["frame_index"], errors="coerce").to_numpy(dtype=np.float64)
    valid = np.isfinite(timestamp) & np.isfinite(frame_index)
    timestamp = timestamp[valid]
    frame_index = frame_index[valid].astype(np.int64)
    order = np.argsort(timestamp)
    return timestamp[order], frame_index[order]


def nearest_indices(values: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return nearest reference index and absolute distance for each value."""
    values = np.asarray(values, dtype=np.float64)
    reference = np.asarray(reference, dtype=np.float64)
    right = np.searchsorted(reference, values, side="left")
    right = np.clip(right, 0, len(reference) - 1)
    left = np.clip(right - 1, 0, len(reference) - 1)
    use_left = np.abs(values - reference[left]) <= np.abs(values - reference[right])
    idx = np.where(use_left, left, right)
    return idx.astype(np.int64), np.abs(values - reference[idx])


def infer_gaze_coord_mode(x: np.ndarray, y: np.ndarray, requested: str) -> str:
    if requested in {"pixel", "normalized"}:
        return requested
    finite = np.isfinite(x) & np.isfinite(y)
    if not finite.any():
        raise ValueError("No finite gaze coordinates available for auto coordinate-mode detection")
    if np.nanmin(x[finite]) >= -0.5 and np.nanmax(x[finite]) <= 1.5 and np.nanmin(y[finite]) >= -0.5 and np.nanmax(y[finite]) <= 1.5:
        return "normalized"
    return "pixel"


def infer_timestamp_scale(timestamp: np.ndarray) -> float:
    """Return raw timestamp units per second for epoch-like timestamps."""
    finite = np.asarray(timestamp, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if not len(finite):
        return 1_000.0
    magnitude = float(np.nanmedian(np.abs(finite)))
    if magnitude >= 1e14:
        return 1_000_000.0  # Unix microseconds
    if magnitude >= 1e11:
        return 1_000.0  # Unix milliseconds (SYNC-4)
    return 1.0  # relative seconds or already-second timestamps


def derive_fixation_ids(event_names: pd.Series) -> np.ndarray:
    fixation_ids = np.full(len(event_names), -1, dtype=np.int64)
    current = 0
    in_fixation = False
    for i, name in enumerate(event_names.fillna("Unknown").astype(str)):
        is_fixation = name.strip().lower() == "fixation"
        if is_fixation and not in_fixation:
            current += 1
        if is_fixation:
            fixation_ids[i] = current
        in_fixation = is_fixation
    return fixation_ids


def derive_fixation_ids_from_event_identity(
    event_names: pd.Series,
    event_ids: Sequence[Any],
) -> np.ndarray:
    """Group canonical fixation samples by their selected source event ID.

    Adjacent source fixations remain distinct even when both have the same
    event type. Samples without source membership are not assigned a made-up
    fixation identity.
    """
    fixation_ids = np.full(len(event_names), -1, dtype=np.int64)
    event_to_fixation: dict[str, int] = {}
    next_fixation_id = 0
    labels = event_names.fillna("Unknown").astype(str).to_numpy()
    for index, (label, raw_event_id) in enumerate(zip(labels, event_ids)):
        event_id = str(raw_event_id or "").strip()
        if label.strip().casefold() != "fixation" or not event_id:
            continue
        fixation_id = event_to_fixation.get(event_id)
        if fixation_id is None:
            next_fixation_id += 1
            fixation_id = next_fixation_id
            event_to_fixation[event_id] = fixation_id
        fixation_ids[index] = fixation_id
    return fixation_ids


def load_samples(
    input_dir: Path,
    scene_meta: VideoMeta,
    video_timestamp_path: Path | None,
    gaze_path: Path | None,
    event_path: Path | None,
    config: Config,
    logger: CsvLogger,
    *,
    canonical_input: Optional[dict[str, Any]] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    canonical_input = canonical_input or config.canonical_input
    if canonical_input is not None:
        return _load_canonical_samples(
            input_dir,
            scene_meta,
            canonical_input,
            config,
            logger,
        )

    if video_timestamp_path is None or gaze_path is None or event_path is None:
        raise ValueError("Legacy transfer input requires gaze, event and video timestamp CSV files.")
    gaze = pd.read_csv(gaze_path)
    events = pd.read_csv(event_path)
    if len(gaze) != len(events):
        raise ValueError(f"Gaze/event row count mismatch: {len(gaze)} vs {len(events)}")

    gaze_x_col = "gaze_pos_x" if "gaze_pos_x" in gaze.columns else "Gaze Position X"
    gaze_y_col = "gaze_pos_y" if "gaze_pos_y" in gaze.columns else "Gaze Position Y"
    if gaze_x_col not in gaze.columns or gaze_y_col not in gaze.columns:
        raise ValueError(f"Could not find gaze x/y columns in {gaze_path}")
    event_col = "Event Name" if "Event Name" in events.columns else "event_type"
    if event_col not in events.columns:
        raise ValueError(f"Could not find event type column in {event_path}")

    timestamp = pd.to_numeric(gaze["timestamp"], errors="coerce").to_numpy(dtype=np.float64)
    event_timestamp = pd.to_numeric(events.get("Timestamp", gaze["timestamp"]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_x = pd.to_numeric(gaze[gaze_x_col], errors="coerce").to_numpy(dtype=np.float64)
    gaze_y = pd.to_numeric(gaze[gaze_y_col], errors="coerce").to_numpy(dtype=np.float64)
    gaze_valid = parse_bool_series(gaze["gaze_valid"]) if "gaze_valid" in gaze.columns else parse_bool_series(events["Gaze Valid"])
    event_names = events[event_col].fillna("Unknown").astype(str)

    video_timestamp, video_frames = load_video_timestamps(video_timestamp_path)
    timestamp_scale = infer_timestamp_scale(timestamp)
    nearest, timestamp_delta = nearest_indices(timestamp, video_timestamp)
    scene_frames = video_frames[nearest]
    scene_time_sec = (timestamp - video_timestamp[0]) / timestamp_scale
    scene_time_sec = np.where(np.isfinite(scene_time_sec), scene_time_sec, (scene_frames / scene_meta.fps))

    mode = infer_gaze_coord_mode(gaze_x, gaze_y, config.gaze_coord_mode)
    if mode == "normalized":
        gaze_x = gaze_x * scene_meta.width
        gaze_y = gaze_y * scene_meta.height

    fixation_ids = derive_fixation_ids(event_names)
    action_frames_float = (scene_time_sec + config.action_time_offset_sec) * config_action_fps(config, scene_meta)
    # The caller replaces this provisional FPS-based value with the actual
    # action FPS after action metadata is available.
    samples = pd.DataFrame(
        {
            "sample_id": np.arange(len(gaze), dtype=np.int64),
            "timestamp": timestamp.astype(np.int64),
            "event_timestamp": event_timestamp.astype(np.int64),
            "event_type": event_names.to_numpy(),
            "fixation_id": fixation_ids,
            "gaze_valid": gaze_valid.to_numpy(dtype=bool),
            "gaze_x": gaze_x,
            "gaze_y": gaze_y,
            "scene_frame": scene_frames.astype(np.int64),
            "scene_timestamp_delta_ms": timestamp_delta / timestamp_scale * 1_000.0,
            "scene_time_sec": scene_time_sec,
            "action_frame": np.round(action_frames_float).astype(np.int64),
        }
    )
    samples["valid_input"] = (
        samples["event_type"].str.strip().str.lower().eq("fixation")
        & samples["gaze_valid"]
        & np.isfinite(samples["gaze_x"])
        & np.isfinite(samples["gaze_y"])
        & (samples["scene_frame"] >= 0)
        & (samples["scene_frame"] < scene_meta.frame_count)
    )
    logger.log(
        "load_inputs",
        "Loaded gaze, event and scene-video timestamp tables",
        input_file=str(input_dir),
        gaze_rows=len(gaze),
        event_rows=len(events),
        fixation_runs=int(fixation_ids.max()) if fixation_ids.size else 0,
        fixation_rows=int((fixation_ids > 0).sum()),
        valid_fixation_rows=int(samples["valid_input"].sum()),
        gaze_coord_mode=mode,
        timestamp_delta_median_ms=float(np.nanmedian(timestamp_delta / timestamp_scale * 1_000.0)),
    )
    return samples, {
        "gaze_rows": len(gaze),
        "event_rows": len(events),
        "fixation_runs": int(fixation_ids.max()) if fixation_ids.size else 0,
        "fixation_rows": int((fixation_ids > 0).sum()),
        "valid_fixation_rows": int(samples["valid_input"].sum()),
        "gaze_coord_mode": mode,
        "video_timestamp_start": int(video_timestamp[0]),
        "video_timestamp_end": int(video_timestamp[-1]),
        "video_timestamp_rows": int(len(video_timestamp)),
        "timestamp_scale_raw_per_sec": float(timestamp_scale),
        "timestamp_delta_median_ms": float(np.nanmedian(timestamp_delta / timestamp_scale * 1_000.0)),
        "timestamp_delta_max_ms": float(np.nanmax(timestamp_delta / timestamp_scale * 1_000.0)),
    }


def _load_canonical_samples(
    input_dir: Path,
    scene_meta: VideoMeta,
    canonical_input: dict[str, Any],
    config: Config,
    logger: CsvLogger,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Adapt validated canonical sample rows to the frozen transfer dataframe."""
    rows = list(canonical_input.get("sample_rows") or [])
    if not rows:
        raise ValueError("Canonical transfer input contains no sample rows.")
    sample_ids = [int(row["sample_id"]) for row in rows]
    if len(sample_ids) != len(set(sample_ids)):
        raise ValueError("Canonical transfer input contains duplicate sample_id values.")

    sample_ids_array = np.asarray(sample_ids, dtype=np.int64)
    timestamp = np.asarray([int(row["timestamp_us"]) for row in rows], dtype=np.int64)
    source_t_session_us = np.asarray([int(row["t_session_us"]) for row in rows], dtype=np.int64)
    scene_frames = np.asarray([int(row["scene_frame_index"]) for row in rows], dtype=np.int64)
    event_names = pd.Series([str(row.get("event_type") or "unknown") for row in rows])
    event_ids = [row.get("event_id") for row in rows]
    gaze_x = pd.to_numeric(pd.Series([row.get("gaze_x_px") for row in rows]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_y = pd.to_numeric(pd.Series([row.get("gaze_y_px") for row in rows]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_valid = np.asarray([row.get("gaze_valid") is True for row in rows], dtype=bool)
    fps = float(canonical_input["scene_fps"])
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("Canonical transfer input requires finite positive scene_fps.")
    if np.any(scene_frames < 0) or np.any(scene_frames >= scene_meta.frame_count):
        raise ValueError("Canonical scene_frame_index is outside the scene video frame range.")

    event_types = event_names.to_numpy()
    fixation_ids = derive_fixation_ids_from_event_identity(event_names, event_ids)
    scene_time_sec = timestamp.astype(np.float64) / 1_000_000.0
    action_frames_float = (scene_time_sec + config.action_time_offset_sec) * scene_meta.fps
    samples = pd.DataFrame(
        {
            "sample_id": sample_ids_array,
            # `timestamp` is the MP4 scene axis used by the accepted affine.
            "timestamp": timestamp,
            # Keep the original acquisition/session time separately for
            # provenance and source event audit.
            "event_timestamp": source_t_session_us,
            "t_session_us": source_t_session_us,
            "event_type": event_types,
            "event_id": [str(value) if value else "" for value in event_ids],
            "event_source_kind": [str(row.get("event_source_kind") or "") for row in rows],
            "event_source_id": [str(row.get("event_source_id") or "") for row in rows],
            "fixation_id": fixation_ids,
            "gaze_valid": gaze_valid,
            "gaze_x": gaze_x,
            "gaze_y": gaze_y,
            "scene_frame": scene_frames,
            "scene_timestamp_delta_ms": np.full(len(rows), np.nan, dtype=np.float64),
            "scene_time_sec": scene_time_sec,
            "action_frame": np.round(action_frames_float).astype(np.int64),
        }
    )
    samples["valid_input"] = (
        samples["event_type"].str.strip().str.casefold().eq("fixation")
        & samples["fixation_id"].gt(0)
        & samples["gaze_valid"]
        & np.isfinite(samples["gaze_x"])
        & np.isfinite(samples["gaze_y"])
        & (samples["scene_frame"] >= 0)
        & (samples["scene_frame"] < scene_meta.frame_count)
    )
    logger.log(
        "load_inputs",
        "Loaded V01 canonical gaze samples and selected event membership",
        input_file=str(canonical_input.get("canonical_gaze_path") or input_dir),
        gaze_rows=len(rows),
        event_rows=len({str(event_id) for event_id in event_ids if event_id}),
        fixation_runs=int(fixation_ids.max()) if fixation_ids.size else 0,
        fixation_rows=int((fixation_ids > 0).sum()),
        valid_fixation_rows=int(samples["valid_input"].sum()),
        gaze_coord_mode="pixel",
        timestamp_scale_raw_per_sec=1_000_000.0,
        scene_time_basis="scene_frame_index / scene_video_fps",
    )
    finite_session = source_t_session_us.size > 0
    return samples, {
        "gaze_rows": len(rows),
        "event_rows": len({str(event_id) for event_id in event_ids if event_id}),
        "fixation_runs": int(fixation_ids.max()) if fixation_ids.size else 0,
        "fixation_rows": int((fixation_ids > 0).sum()),
        "valid_fixation_rows": int(samples["valid_input"].sum()),
        "gaze_coord_mode": "pixel",
        "video_timestamp_start": 0,
        "video_timestamp_end": int(timestamp.max()) if timestamp.size else 0,
        "video_timestamp_rows": int(timestamp.size),
        "timestamp_scale_raw_per_sec": 1_000_000.0,
        "timestamp_delta_median_ms": None,
        "timestamp_delta_max_ms": None,
        "canonical_input_contract": str(canonical_input.get("contract") or "unknown"),
        "source_t_session_range_us": [int(source_t_session_us.min()), int(source_t_session_us.max())]
        if finite_session
        else None,
    }


def config_action_fps(config: Config, scene_meta: VideoMeta) -> float:
    # This function is intentionally only a placeholder for the initial load;
    # the actual action FPS is applied immediately after action metadata loads.
    return scene_meta.fps


def update_action_frame_mapping(
    samples: pd.DataFrame,
    scene_timestamp_start: int,
    action_meta: VideoMeta,
    offset_sec: float,
    timestamp_scale: float,
) -> None:
    scene_time_sec = (samples["timestamp"].to_numpy(dtype=np.float64) - scene_timestamp_start) / timestamp_scale
    samples["scene_time_sec"] = scene_time_sec
    action_time_sec = scene_time_sec + float(offset_sec)
    samples["action_time_sec"] = action_time_sec
    samples["action_frame"] = np.round(action_time_sec * action_meta.fps).astype(np.int64)


def update_action_frame_mapping_affine(
    samples: pd.DataFrame,
    scene_timestamp_start: int,
    action_meta: VideoMeta,
    alpha: float,
    beta_sec: float,
    timestamp_scale: float,
    config: Optional[Config] = None,
) -> None:
    """Map scene samples through the accepted motion-DTW time map.

    This is intentionally separate from :func:`update_action_frame_mapping`:
    the latter is a legacy fixed-offset compatibility path for the original
    offline SYNC-4 experiment and must not be used by the application API.
    """
    if not math.isfinite(float(alpha)) or float(alpha) <= 0:
        raise ValueError("alpha must be a finite positive temporal scale")
    if not math.isfinite(float(beta_sec)):
        raise ValueError("beta_sec must be finite")
    scene_time_sec = (
        samples["timestamp"].to_numpy(dtype=np.float64) - scene_timestamp_start
    ) / timestamp_scale
    samples["scene_time_sec"] = scene_time_sec

    # This compatibility function intentionally applies only the accepted
    # affine coefficients. A nearby frame table is never discovered here.
    action_time_sec = float(alpha) * scene_time_sec + float(beta_sec)
    samples["action_time_sec"] = action_time_sec
    samples["action_frame"] = np.round(action_time_sec * action_meta.fps).astype(np.int64)


def update_action_frame_mapping_from_frame_sync_map(
    samples: pd.DataFrame,
    frame_sync_map: FrameSyncMap,
) -> None:
    """Apply exact scene-frame rows, retaining both table times verbatim."""
    if "scene_frame" not in samples.columns:
        raise FrameSyncMapError(
            "Declared frame_sync_map cannot be applied because gaze samples have no scene_frame field."
        )
    scene_frames = samples["scene_frame"].to_numpy()
    validate_required_scene_frames(frame_sync_map, scene_frames)
    mapped_rows = [frame_sync_map.lookup(int(frame)) for frame in scene_frames]
    samples["scene_time_sec"] = [row.scene_time_sec for row in mapped_rows]
    samples["action_time_sec"] = [row.action_time_sec for row in mapped_rows]
    samples["action_frame"] = np.asarray(
        [row.action_frame for row in mapped_rows], dtype=np.int64
    )


# ---------------------------------------------------------------------------
# Local transfer and video helpers
# ---------------------------------------------------------------------------


def _transfer_gaze_local_radius(
    gaze_xy: np.ndarray,
    correspondences: CorrespondenceSet,
    config: Config,
    radius: float,
) -> LocalTransfer:
    gaze_uv = np.asarray(gaze_xy, dtype=np.float32)
    # This function receives pixel coordinates in the scene frame.  Convert
    # using the normalized coordinate system required by the roadmap.
    scene_size = np.array(
        [correspondences.scene_transform.original_width, correspondences.scene_transform.original_height],
        dtype=np.float32,
    )
    gaze_uv = gaze_uv / scene_size
    distances = np.linalg.norm(correspondences.scene_uv - gaze_uv[None, :], axis=1)
    nearby = np.flatnonzero(distances <= radius)
    if len(nearby) == 0:
        return LocalTransfer(nearest_match_distance=float(np.nanmin(distances)) if len(distances) else float("nan"))

    order = nearby[np.argsort(distances[nearby])]
    selected = order[: config.local_match_k]
    selected_distances = distances[selected]
    selected_scene = correspondences.scene_uv[selected]
    selected_action = correspondences.action_uv[selected]
    selected_conf = correspondences.confidence_norm[selected]
    nearest = float(selected_distances[0])

    # Local affine is the primary mapping.  The threshold is in normalized
    # coordinates and intentionally local; no global homography is fitted.
    if len(selected) >= config.min_local_matches:
        try:
            affine, mask = cv2.estimateAffine2D(
                selected_scene.astype(np.float32),
                selected_action.astype(np.float32),
                method=cv2.RANSAC,
                ransacReprojThreshold=0.025,
                maxIters=5000,
                confidence=0.99,
                refineIters=10,
            )
        except cv2.error:
            affine, mask = None, None
        if affine is not None and mask is not None:
            inlier_mask = mask.reshape(-1).astype(bool)
            inlier_count = int(inlier_mask.sum())
            if (
                inlier_count >= 4
                and _non_degenerate_support(selected_scene[inlier_mask])
                and _non_degenerate_support(selected_action[inlier_mask])
                and _transform_well_conditioned(affine, selected_scene[inlier_mask], homography=False)
            ):
                pred_uv = cv2.transform(gaze_uv.reshape(1, 1, 2), affine).reshape(2)
                residual = np.linalg.norm(
                    cv2.transform(selected_scene[inlier_mask].reshape(1, -1, 2), affine).reshape(-1, 2)
                    - selected_action[inlier_mask],
                    axis=1,
                )
                residual_norm = float(np.median(residual)) if len(residual) else float("nan")
                mean_conf = float(np.mean(selected_conf[inlier_mask])) if inlier_count else 0.0
                coverage = min(1.0, inlier_count / max(config.min_local_matches, 1))
                geometry = math.exp(-residual_norm / 0.05) if np.isfinite(residual_norm) else 0.0
                match_confidence = float(mean_conf * coverage * geometry)
                action_size = np.array(
                    [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                    dtype=np.float32,
                )
                action_xy = pred_uv * action_size
                inside = bool(
                    np.isfinite(action_xy).all()
                    and 0 <= action_xy[0] < action_size[0]
                    and 0 <= action_xy[1] < action_size[1]
                )
                if inside:
                    return LocalTransfer(
                        action_xy=action_xy.astype(np.float32),
                        valid=bool(match_confidence >= config.min_mast3r_conf),
                        method="affine",
                        match_confidence=match_confidence,
                        local_match_count=int(len(selected)),
                        local_inlier_count=inlier_count,
                        local_residual_norm=residual_norm,
                        nearest_match_distance=nearest,
                    transform_model="affine",
                    transform_matrix=np.asarray(affine, dtype=np.float32),
                    )

    # A projective transform is useful when a locally planar region changes
    # perspective. It is fitted only from the bounded support around this
    # individual gaze sample; no fixation-wide or global homography is reused.
    homography: Optional[np.ndarray] = None
    homography_mask: Optional[np.ndarray] = None
    if len(selected) >= max(int(config.local_homography_min_controls), 4) and _non_degenerate_support(selected_scene):
        try:
            homography, homography_mask = cv2.findHomography(
                selected_scene.astype(np.float32),
                selected_action.astype(np.float32),
                method=cv2.RANSAC,
                ransacReprojThreshold=float(config.local_homography_ransac_threshold_norm),
                maxIters=1000,
                confidence=0.99,
            )
        except cv2.error:
            homography, homography_mask = None, None
    if homography is not None and homography_mask is not None and np.isfinite(homography).all():
        inlier_mask = homography_mask.reshape(-1).astype(bool)
        inlier_count = int(inlier_mask.sum())
        if (
            inlier_count >= int(config.local_homography_min_inliers)
            and _non_degenerate_support(selected_scene[inlier_mask])
            and _non_degenerate_support(selected_action[inlier_mask])
            and _transform_well_conditioned(homography, selected_scene[inlier_mask], homography=True)
        ):
            projected = cv2.perspectiveTransform(
                selected_scene[inlier_mask].reshape(1, -1, 2), homography
            ).reshape(-1, 2)
            residual = np.linalg.norm(projected - selected_action[inlier_mask], axis=1)
            residual_norm = float(np.median(residual)) if len(residual) else float("nan")
            mean_conf = float(np.mean(selected_conf[inlier_mask])) if inlier_count else 0.0
            coverage = min(1.0, inlier_count / max(int(config.min_local_matches), 1))
            geometry = math.exp(-residual_norm / 0.05) if np.isfinite(residual_norm) else 0.0
            match_confidence = float(mean_conf * coverage * geometry)
            action_size = np.array(
                [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                dtype=np.float32,
            )
            if str(config.mapping_mode) in {"samplewise_mast3r", "keyframe_mast3r", "visual_control_cotracker"}:
                action_xy = apply_normalized_transform_to_samples(
                    gaze_uv,
                    homography,
                    tuple(int(value) for value in action_size),
                    homography=True,
                ).reshape(2)
                if not np.isfinite(action_xy).all():
                    return LocalTransfer(
                        local_match_count=int(len(selected)),
                        local_inlier_count=inlier_count,
                        local_residual_norm=residual_norm,
                        nearest_match_distance=nearest,
                        transform_model="homography",
                        transform_matrix=np.asarray(homography, dtype=np.float32),
                    )
            else:
                pred_uv = cv2.perspectiveTransform(gaze_uv.reshape(1, 1, 2), homography).reshape(2)
                action_xy = pred_uv * action_size
            inside = bool(
                np.isfinite(action_xy).all()
                and 0 <= action_xy[0] < action_size[0]
                and 0 <= action_xy[1] < action_size[1]
            )
            if inside:
                return LocalTransfer(
                    action_xy=action_xy.astype(np.float32),
                    valid=bool(match_confidence >= config.min_mast3r_conf),
                    method="homography",
                    match_confidence=match_confidence,
                    local_match_count=int(len(selected)),
                    local_inlier_count=inlier_count,
                    local_residual_norm=residual_norm,
                    nearest_match_distance=nearest,
                    transform_model="homography",
                    transform_matrix=np.asarray(homography, dtype=np.float32),
                )

    # Weighted KNN fallback.  It is deliberately allowed with at least three
    # nearby matches, but remains subject to the same confidence threshold.
    if len(selected) >= 3:
        weights = selected_conf / (selected_distances + 1e-4)
        weights = np.where(np.isfinite(weights) & (weights > 0), weights, 0.0)
        if float(weights.sum()) > 0:
            displacement = np.sum(weights[:, None] * (selected_action - selected_scene), axis=0) / weights.sum()
            pred_uv = gaze_uv + displacement
            action_size = np.array(
                [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                dtype=np.float32,
            )
            action_xy = pred_uv * action_size
            mean_conf = float(np.average(selected_conf, weights=weights))
            count_factor = min(1.0, len(selected) / max(config.min_local_matches, 1))
            proximity = math.exp(-nearest / max(radius, 1e-6))
            match_confidence = float(mean_conf * count_factor * proximity)
            inside = bool(
                np.isfinite(action_xy).all()
                and 0 <= action_xy[0] < action_size[0]
                and 0 <= action_xy[1] < action_size[1]
            )
            if inside:
                return LocalTransfer(
                    action_xy=action_xy.astype(np.float32),
                    valid=bool(match_confidence >= config.min_mast3r_conf),
                    method="knn",
                    match_confidence=match_confidence,
                    local_match_count=int(len(selected)),
                    local_inlier_count=0,
                    local_residual_norm=float("nan"),
                    nearest_match_distance=nearest,
                    transform_model="weighted_knn",
                )

    return LocalTransfer(
        local_match_count=int(len(selected)),
        local_inlier_count=0,
        nearest_match_distance=nearest,
    )


def transfer_gaze_local(gaze_xy: np.ndarray, correspondences: CorrespondenceSet, config: Config) -> LocalTransfer:
    """Transfer one gaze point with bounded, adaptive local-support radii."""
    radii = [float(config.local_match_radius)]
    radii.extend(float(value) for value in config.local_match_radii)
    radii = sorted({value for value in radii if math.isfinite(value) and value > 0})
    best: Optional[LocalTransfer] = None
    for radius in radii:
        transfer = _transfer_gaze_local_radius(gaze_xy, correspondences, config, radius)
        transfer.local_match_radius_used = radius
        if best is None:
            best = transfer
        else:
            transfer_score = (
                int(transfer.valid),
                int(transfer.local_inlier_count),
                int(transfer.local_match_count),
                safe_float(transfer.match_confidence) if math.isfinite(safe_float(transfer.match_confidence)) else -float("inf"),
            )
            best_score = (
                int(best.valid),
                int(best.local_inlier_count),
                int(best.local_match_count),
                safe_float(best.match_confidence) if math.isfinite(safe_float(best.match_confidence)) else -float("inf"),
            )
            if transfer_score > best_score:
                best = transfer
        if transfer.valid:
            return transfer
    return best if best is not None else LocalTransfer()


def read_frame_at(path: Path, frame_index: int) -> Optional[np.ndarray]:
    if frame_index < 0:
        return None
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return None
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


class VideoFrameReader:
    """Read requested frames from one persistent decoder when indices advance.

    The fixation quality scan visits samples in timestamp order. Reusing one
    ``VideoCapture`` per video avoids reopening the decoder and seeking for
    every frame. Backward requests still seek explicitly, preserving the
    existing random-access behavior for non-monotonic input.

    Skipped frames are advanced with ``grab()``, which decodes without the
    colour conversion and retrieval that ``read()`` performs. Only the target
    frame of each request is retrieved.

    With ``read_ahead > 0`` a single daemon worker owns the capture after the
    first successful read and decodes forward into a bounded buffer of at most
    ``read_ahead`` frames past the last requested index. Requests that fall
    behind the worker, or jump more than ``4 * read_ahead`` frames past the
    previous request, stop the worker and use the synchronous path.
    ``hw_accel`` requests FFmpeg hardware-accelerated decoding when the local
    OpenCV build supports it and falls back to the default open otherwise.
    """

    def __init__(self, path: Path, read_ahead: int = 0, hw_accel: bool = False) -> None:
        self.path = path
        self.capture: Optional[cv2.VideoCapture] = None
        self.next_frame_index: Optional[int] = None
        self.seek_supported = True
        self.read_ahead = max(0, int(read_ahead))
        self.hw_accel = bool(hw_accel)
        self.hw_accel_active = False
        self.frames_decoded = 0
        self.frames_grabbed = 0
        self.read_ahead_hits = 0
        self.read_ahead_restarts = 0
        self._cond = Condition()
        self._buffer: dict[int, np.ndarray] = {}
        self._last_requested = -1
        self._worker: Optional[Thread] = None
        self._worker_stop = False
        self._worker_done = False

    def read(self, frame_index: int) -> Optional[np.ndarray]:
        frame_index = int(frame_index)
        if frame_index < 0:
            return None
        if not self.seek_supported:
            return read_frame_at(self.path, frame_index)
        if self.capture is None:
            capture = self._open_capture()
            if capture is None:
                return None
            self.capture = capture

        with self._cond:
            previous_last = self._last_requested
            self._last_requested = frame_index
            self._cond.notify_all()
        if self._worker is not None:
            served, frame = self._serve_from_read_ahead(frame_index, previous_last)
            if served:
                return frame

        frame = self._read_sequential(frame_index)
        if frame is not None and self.seek_supported and self.capture is not None:
            self._start_read_ahead()
        return frame

    def _open_capture(self) -> Optional[cv2.VideoCapture]:
        self.hw_accel_active = False
        if self.hw_accel:
            api = getattr(cv2, "CAP_FFMPEG", None)
            prop = getattr(cv2, "CAP_PROP_HW_ACCELERATION", None)
            accel = getattr(cv2, "VIDEO_ACCELERATION_ANY", None)
            if api is not None and prop is not None and accel is not None:
                hw_capture: Optional[cv2.VideoCapture] = None
                try:
                    hw_capture = cv2.VideoCapture(str(self.path), api, [prop, accel])
                except Exception:
                    hw_capture = None
                if hw_capture is not None and hw_capture.isOpened():
                    self.hw_accel_active = True
                    return hw_capture
                if hw_capture is not None:
                    hw_capture.release()
        capture = cv2.VideoCapture(str(self.path))
        if not capture.isOpened():
            capture.release()
            return None
        return capture

    def _read_sequential(self, frame_index: int) -> Optional[np.ndarray]:
        if self.next_frame_index is None:
            if frame_index > 0 and not self.capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index):
                self._disable_sequential_reader()
                return read_frame_at(self.path, frame_index)
            self.next_frame_index = frame_index
        elif frame_index < self.next_frame_index:
            if not self.capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index):
                self._disable_sequential_reader()
                return read_frame_at(self.path, frame_index)
            self.next_frame_index = frame_index

        frame: Optional[np.ndarray] = None
        while self.next_frame_index <= frame_index:
            if self.next_frame_index < frame_index:
                if not self.capture.grab():
                    return None
                self.frames_grabbed += 1
            else:
                ok, decoded = self.capture.read()
                if not ok:
                    return None
                self.frames_decoded += 1
                frame = decoded
            self.next_frame_index += 1
        return frame

    def _take_buffered(self, frame_index: int) -> np.ndarray:
        frame = self._buffer.pop(frame_index)
        self.read_ahead_hits += 1
        self._cond.notify_all()
        return frame

    def _serve_from_read_ahead(self, frame_index: int, previous_last: int) -> tuple[bool, Optional[np.ndarray]]:
        with self._cond:
            for stale in [key for key in self._buffer if key < frame_index]:
                del self._buffer[stale]
            if frame_index in self._buffer:
                return True, self._take_buffered(frame_index)
            worker_position = int(self.next_frame_index)
            reachable = worker_position <= frame_index and frame_index - previous_last <= 4 * self.read_ahead
            if reachable:
                while (
                    frame_index not in self._buffer
                    and not self._worker_done
                    and self.next_frame_index <= frame_index
                ):
                    self._cond.wait()
                if frame_index in self._buffer:
                    return True, self._take_buffered(frame_index)
        self.read_ahead_restarts += 1
        self._stop_read_ahead()
        return False, None

    def _start_read_ahead(self) -> None:
        if self.read_ahead <= 0 or self.capture is None or self._worker is not None:
            return
        with self._cond:
            self._buffer.clear()
            self._worker_stop = False
            self._worker_done = False
        worker = Thread(
            target=self._read_ahead_loop,
            args=(self.capture,),
            name="VideoFrameReader-read-ahead",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _read_ahead_loop(self, capture: cv2.VideoCapture) -> None:
        try:
            while True:
                with self._cond:
                    while True:
                        if self._worker_stop or self._worker_done:
                            return
                        index = int(self.next_frame_index)
                        if index <= self._last_requested + self.read_ahead:
                            break
                        self._cond.wait()
                    store = index >= self._last_requested
                if store:
                    ok, decoded = capture.read()
                else:
                    ok, decoded = capture.grab(), None
                with self._cond:
                    if not ok:
                        self._worker_done = True
                        self._cond.notify_all()
                        return
                    self.next_frame_index = index + 1
                    if store:
                        self.frames_decoded += 1
                        if index >= self._last_requested:
                            self._buffer[index] = decoded
                    else:
                        self.frames_grabbed += 1
                    self._cond.notify_all()
        except Exception:
            # The synchronous path re-decodes from next_frame_index on the next request.
            with self._cond:
                self._worker_done = True
                self._cond.notify_all()

    def _stop_read_ahead(self) -> None:
        worker = self._worker
        if worker is not None:
            with self._cond:
                self._worker_stop = True
                self._cond.notify_all()
            worker.join()
            self._worker = None
        with self._cond:
            self._buffer.clear()
            self._worker_stop = False
            self._worker_done = False

    def _disable_sequential_reader(self) -> None:
        self.close()
        self.seek_supported = False

    def close(self) -> None:
        self._stop_read_ahead()
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        self.next_frame_index = None
        with self._cond:
            self._last_requested = -1


def read_frame_range(path: Path, start_frame: int, end_frame: int) -> list[np.ndarray]:
    if end_frame < start_frame:
        return []
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        return []
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(start_frame))
    frames: list[np.ndarray] = []
    for _ in range(int(end_frame - start_frame + 1)):
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    return frames


def safe_float(value: Any) -> float:
    try:
        value = float(value)
        return value if math.isfinite(value) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _small_gray(image: np.ndarray, max_side: int = 320) -> np.ndarray:
    """Grayscale copy, area-downscaled so its longest side is at most ``max_side``."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    height, width = gray.shape[:2]
    if max_side > 0 and max(height, width) > max_side:
        scale = max_side / max(height, width)
        gray = cv2.resize(
            gray,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return gray


def _frame_sharpness(frame: np.ndarray, max_side: int = 320) -> float:
    """Variance of the Laplacian on the small grayscale copy (the quality gate's sharpness)."""
    return float(cv2.Laplacian(_small_gray(frame, max_side), cv2.CV_64F).var())


def compute_frame_quality(
    frame: Optional[np.ndarray],
    previous_frame: Optional[np.ndarray] = None,
    min_sharpness: float = 500.0,
    max_frame_diff: float = 30.0,
    max_side: int = 320,
) -> FrameQuality:
    """Return simple, observable quality gates for a video frame.

    ``sharpness`` is the variance of the Laplacian on a small grayscale copy.
    ``frame_diff`` is the mean absolute difference from the previous video
    frame.  The metrics are intentionally used as conservative gates rather
    than interpreted as probabilities: a blurred/rapidly changing frame is a
    poor place to initialise a cross-camera correspondence or trust a point
    track, even when a neural model reports high confidence.
    """
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return FrameQuality(valid=False, reason="frame_unreadable")

    sharpness = _frame_sharpness(frame, max_side)
    frame_diff = float("nan")
    if previous_frame is not None and isinstance(previous_frame, np.ndarray) and previous_frame.size:
        gray = _small_gray(frame, max_side)
        previous_gray = _small_gray(previous_frame, max_side)
        if previous_gray.shape != gray.shape:
            previous_gray = cv2.resize(previous_gray, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_AREA)
        frame_diff = float(cv2.absdiff(gray, previous_gray).mean())

    reasons: list[str] = []
    if math.isfinite(min_sharpness) and sharpness < min_sharpness:
        reasons.append("low_sharpness")
    if math.isfinite(max_frame_diff) and math.isfinite(frame_diff) and frame_diff > max_frame_diff:
        reasons.append("high_frame_diff")
    return FrameQuality(
        sharpness=sharpness,
        frame_diff=frame_diff,
        valid=not reasons,
        reason=";".join(reasons),
    )


def compute_head_motion(
    frame: Optional[np.ndarray],
    previous_frame: Optional[np.ndarray],
    config: Config,
    max_side: int = 320,
) -> HeadMotionMetrics:
    """Estimate dominant scene-camera motion from adjacent frames.

    Sparse Lucas–Kanade tracks are fitted with a RANSAC similarity transform.
    A large dominant translation/rotation or a large flow tail marks a likely
    head/camera-motion interval.  The estimate is deliberately independent of
    the gaze point, so it cannot be made artificially stable by the gaze
    trajectory itself.
    """
    if frame is None or previous_frame is None or frame.size == 0 or previous_frame.size == 0:
        return HeadMotionMetrics(valid=True if previous_frame is None else False, reason="" if previous_frame is None else "head_motion_frame_unreadable")

    def to_small_gray(image: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        height, width = gray.shape[:2]
        if max_side > 0 and max(height, width) > max_side:
            scale = max_side / max(height, width)
            gray = cv2.resize(
                gray,
                (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        return gray

    previous_gray = to_small_gray(previous_frame)
    current_gray = to_small_gray(frame)
    if previous_gray.shape != current_gray.shape:
        current_gray = cv2.resize(current_gray, (previous_gray.shape[1], previous_gray.shape[0]), interpolation=cv2.INTER_AREA)

    points = cv2.goodFeaturesToTrack(
        previous_gray,
        maxCorners=500,
        qualityLevel=0.01,
        minDistance=5,
        blockSize=7,
    )
    if points is None or len(points) < config.head_motion_min_features:
        return HeadMotionMetrics(
            feature_count=0 if points is None else int(len(points)),
            valid=False,
            reason="head_motion_insufficient_features",
        )

    next_points, status, _ = cv2.calcOpticalFlowPyrLK(
        previous_gray,
        current_gray,
        points,
        None,
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if next_points is None or status is None:
        return HeadMotionMetrics(valid=False, reason="head_motion_tracking_failed")
    keep = status.reshape(-1).astype(bool)
    previous_points = points.reshape(-1, 2)[keep]
    current_points = next_points.reshape(-1, 2)[keep]
    finite = np.isfinite(previous_points).all(axis=1) & np.isfinite(current_points).all(axis=1)
    previous_points = previous_points[finite]
    current_points = current_points[finite]
    if len(previous_points) < config.head_motion_min_features:
        return HeadMotionMetrics(
            feature_count=int(len(previous_points)),
            valid=False,
            reason="head_motion_insufficient_tracks",
        )

    flow = np.linalg.norm(current_points - previous_points, axis=1)
    transform, inlier_mask = cv2.estimateAffinePartial2D(
        previous_points.astype(np.float32),
        current_points.astype(np.float32),
        method=cv2.RANSAC,
        ransacReprojThreshold=2.0,
        maxIters=2000,
        confidence=0.99,
        refineIters=10,
    )
    if transform is None or inlier_mask is None:
        return HeadMotionMetrics(
            feature_count=int(len(previous_points)),
            flow_median_px=float(np.median(flow)),
            flow_p95_px=float(np.percentile(flow, 95)),
            valid=False,
            reason="head_motion_model_failed",
        )

    inliers = inlier_mask.reshape(-1).astype(bool)
    inlier_ratio = float(inliers.mean()) if len(inliers) else float("nan")
    tx, ty = float(transform[0, 2]), float(transform[1, 2])
    global_shift = float(np.hypot(tx, ty))
    rotation = float(np.degrees(np.arctan2(transform[1, 0], transform[0, 0])))
    reasons: list[str] = []
    if math.isfinite(inlier_ratio) and inlier_ratio < config.head_motion_min_inlier_ratio:
        reasons.append("head_motion_low_inlier_ratio")
    if math.isfinite(global_shift) and global_shift > config.head_motion_max_shift_px:
        reasons.append("head_motion_global_shift")
    flow_p95 = float(np.percentile(flow, 95))
    if math.isfinite(flow_p95) and flow_p95 > config.head_motion_max_flow_p95_px:
        reasons.append("head_motion_flow_p95")
    if math.isfinite(rotation) and abs(rotation) > config.head_motion_max_rotation_deg:
        reasons.append("head_motion_rotation")
    return HeadMotionMetrics(
        feature_count=int(len(previous_points)),
        inlier_ratio=inlier_ratio,
        flow_median_px=float(np.median(flow)),
        flow_p95_px=flow_p95,
        global_shift_px=global_shift,
        rotation_deg=rotation,
        valid=not reasons,
        reason=";".join(reasons),
    )


def assess_head_motion_at(
    path: Path,
    frame_index: int,
    config: Config,
    motion_cache: dict[tuple[str, int], HeadMotionMetrics],
    frame: Optional[np.ndarray] = None,
    previous_frame: Optional[np.ndarray] = None,
) -> HeadMotionMetrics:
    """Estimate scene head motion once per frame and cache the scalar result."""
    key = (str(path), int(frame_index))
    if key in motion_cache:
        return motion_cache[key]
    current = frame if frame is not None else read_frame_at(path, int(frame_index))
    previous = previous_frame
    if previous is None and frame_index > 0:
        previous = read_frame_at(path, int(frame_index) - 1)
    metrics = compute_head_motion(current, previous, config)
    motion_cache[key] = metrics
    return metrics


def _sharpness_sample_indices(frame_count: int, sample_count: int) -> list[int]:
    """Evenly spaced, unique, sorted frame indices over [0, frame_count - 1]."""
    last = max(0, int(frame_count) - 1)
    count = max(1, int(sample_count))
    if count > last:
        return list(range(last + 1))
    return sorted({int(round(value)) for value in np.linspace(0, last, count)})


def _finite_or_none(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sample_sharpness_values(video: VideoMeta, sample_count: int) -> list[float]:
    cap = cv2.VideoCapture(str(video.path))
    if not cap.isOpened():
        return []
    values: list[float] = []
    try:
        for frame_index in _sharpness_sample_indices(video.frame_count, sample_count):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            value = _frame_sharpness(frame)
            if math.isfinite(value):
                values.append(value)
    finally:
        cap.release()
    return values


def calibrate_sharpness_thresholds(
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
) -> dict[str, dict]:
    """Derive the keyframe sharpness gate for each video of this recording.

    In ``relative`` mode each video's gate is the configured percentile of its
    own sampled sharpness values, floored at ``keyframe_sharpness_floor`` and
    capped at ``keyframe_min_sharpness``, so calibration can only relax the
    absolute gate.  ``absolute`` mode returns ``keyframe_min_sharpness`` for
    both videos without reading any frames.  Keys are ``str(video path)``.
    """
    mode = str(config.keyframe_sharpness_threshold_mode)
    absolute_cap = float(config.keyframe_min_sharpness)
    percentile = float(config.keyframe_sharpness_relative_percentile)
    floor = float(config.keyframe_sharpness_floor)
    sample_count = int(config.keyframe_sharpness_sample_frames)
    results: dict[str, dict] = {}
    for video in (scene_meta, action_meta):
        values = [] if mode == "absolute" else _sample_sharpness_values(video, sample_count)
        quantiles: dict[str, Optional[float]] = {}
        if values:
            points = np.percentile(np.asarray(values, dtype=np.float64), [5, 10, 25, 50, 75, 90])
            quantiles = {f"p{p}": _finite_or_none(v) for p, v in zip((5, 10, 25, 50, 75, 90), points)}
        else:
            quantiles = {f"p{p}": None for p in (5, 10, 25, 50, 75, 90)}
        fallback: Optional[str] = None
        if mode == "absolute":
            threshold = absolute_cap
        elif len(values) < 10 or not math.isfinite(absolute_cap):
            threshold = absolute_cap
            fallback = "too_few_samples" if len(values) < 10 else "non_finite_absolute_cap"
        else:
            relative = float(np.percentile(np.asarray(values, dtype=np.float64), percentile))
            threshold = min(absolute_cap, max(floor, relative))
        results[str(video.path)] = {
            "threshold": float(threshold),
            "mode": mode,
            "percentile": percentile if mode == "relative" else None,
            "samples": int(len(values)),
            **quantiles,
            "absolute_cap": absolute_cap,
            "fallback": fallback,
        }
    return results


def _sharpness_calibration_report_lines(run_stats: dict[str, Any]) -> list[str]:
    calibration = run_stats.get("sharpness_calibration") or {}
    lines: list[str] = []
    for video_path, info in calibration.items():
        lines.append(
            f"- sharpness gate `{Path(video_path).name}`: mode `{info.get('mode')}`; "
            f"threshold `{info.get('threshold')}` (absolute cap `{info.get('absolute_cap')}`); "
            f"p10 `{info.get('p10')}`; p50 `{info.get('p50')}`; samples `{info.get('samples')}`"
        )
    return lines


def assess_frame_quality_at(
    path: Path,
    frame_index: int,
    config: Config,
    quality_cache: dict[tuple[str, int], FrameQuality],
    frame: Optional[np.ndarray] = None,
    previous_frame: Optional[np.ndarray] = None,
) -> FrameQuality:
    """Assess one video frame while caching only the small quality result."""
    key = (str(path), int(frame_index))
    if key in quality_cache:
        return quality_cache[key]
    current = frame if frame is not None else read_frame_at(path, int(frame_index))
    previous = previous_frame
    if previous is None and frame_index > 0:
        previous = read_frame_at(path, int(frame_index) - 1)
    quality = compute_frame_quality(
        current,
        previous,
        min_sharpness=config.sharpness_threshold_by_path.get(str(path), config.keyframe_min_sharpness),
        max_frame_diff=config.keyframe_max_frame_diff,
    )
    quality_cache[key] = quality
    return quality


def pair_quality_reason(
    scene_quality: FrameQuality,
    action_quality: FrameQuality,
    scene_head_motion: Optional[HeadMotionMetrics] = None,
) -> str:
    reasons: list[str] = []
    if not scene_quality.valid:
        reasons.extend(f"scene_{part}" for part in scene_quality.reason.split(";") if part)
    if not action_quality.valid:
        reasons.extend(f"action_{part}" for part in action_quality.reason.split(";") if part)
    if scene_head_motion is not None and not scene_head_motion.valid:
        reasons.extend(part for part in scene_head_motion.reason.split(";") if part)
    return ";".join(dict.fromkeys(reasons))


# ---------------------------------------------------------------------------
# Fixation-centric V2 P0 helpers
# ---------------------------------------------------------------------------


def rank_anchor_candidates(
    candidates: Iterable[AnchorCandidate],
    max_candidates: Optional[int] = None,
) -> list[AnchorCandidate]:
    """Return quality-ranked candidates with the fixation centre as a tie-break.

    Candidate quality is computed from both camera views by
    :func:`scan_fixation_frame_quality`.  Keeping this ordering as a small pure
    function makes the "middle-first, but quality wins" rule deterministic and
    directly testable without loading either model.
    """
    ranked = sorted(
        list(candidates),
        key=lambda item: (
            bool(item.pair_quality_ok),
            safe_float(item.anchor_score) if math.isfinite(safe_float(item.anchor_score)) else -float("inf"),
            safe_float(item.pair_quality_score) if math.isfinite(safe_float(item.pair_quality_score)) else -float("inf"),
            safe_float(item.center_score) if math.isfinite(safe_float(item.center_score)) else -float("inf"),
            -int(item.sample_position),
        ),
        reverse=True,
    )
    if max_candidates is None or int(max_candidates) <= 0:
        return ranked
    return ranked[: int(max_candidates)]


def _normalize_quality_values(values: np.ndarray, *, inverse: bool = False) -> np.ndarray:
    """Normalize a fixation-local quality vector to [0, 1] without fabrication."""
    values = np.asarray(values, dtype=np.float64)
    finite = np.isfinite(values)
    output = np.zeros(len(values), dtype=np.float64)
    if not finite.any():
        return output
    finite_values = values[finite]
    low = float(np.min(finite_values))
    high = float(np.max(finite_values))
    if high - low <= 1e-12:
        output[finite] = 1.0
    else:
        output[finite] = (finite_values - low) / (high - low)
    if inverse:
        output[finite] = 1.0 - output[finite]
    return np.clip(output, 0.0, 1.0)


_FRAME_READER_DEFAULTS: dict[str, Any] = {"read_ahead": 0, "hw_accel": False}


def _cached_frame(
    path: Path,
    frame_index: int,
    frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
    frame_readers: Optional[dict[str, VideoFrameReader]] = None,
) -> Optional[np.ndarray]:
    key = (str(path), int(frame_index))
    if key not in frame_cache:
        if frame_index < 0:
            frame_cache[key] = None
        elif frame_readers is None:
            frame_cache[key] = read_frame_at(path, int(frame_index))
        else:
            reader_key = str(path)
            reader = frame_readers.get(reader_key)
            if reader is None:
                reader = VideoFrameReader(path, **_FRAME_READER_DEFAULTS)
                frame_readers[reader_key] = reader
            frame_cache[key] = reader.read(int(frame_index))
    return frame_cache[key]


def _prune_frame_cache(
    frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
    max_frames_per_source: int = 2,
) -> None:
    """Keep only the most recent frame indices per video source path."""
    if not frame_cache:
        return
    keep_limit = max(0, int(max_frames_per_source))
    if keep_limit == 0:
        frame_cache.clear()
        return
    indices_by_path: dict[str, list[int]] = defaultdict(list)
    for path_key, frame_index in frame_cache:
        indices_by_path[path_key].append(int(frame_index))
    for path_key, indices in indices_by_path.items():
        if len(indices) <= keep_limit:
            continue
        for stale_index in sorted(indices)[:-keep_limit]:
            frame_cache.pop((path_key, stale_index), None)


def scan_fixation_frame_quality(
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    quality_cache: Optional[dict[tuple[str, int], FrameQuality]] = None,
    motion_cache: Optional[dict[tuple[str, int], HeadMotionMetrics]] = None,
    frame_cache: Optional[dict[tuple[str, int], Optional[np.ndarray]]] = None,
    frame_readers: Optional[dict[str, VideoFrameReader]] = None,
) -> list[AnchorCandidate]:
    """Scan every unique valid scene/action pair in one fixation.

    The scan is intentionally independent of MASt3R.  It records both-view
    sharpness, frame change, head motion and a centre prior before any model
    call.  This prevents the first sample (or a single blur frame) from
    deciding the fixation's anchor.
    """
    quality_cache = quality_cache if quality_cache is not None else {}
    motion_cache = motion_cache if motion_cache is not None else {}
    frame_cache = frame_cache if frame_cache is not None else {}
    ordered = group.sort_values("timestamp")
    candidates_raw: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for sample_position, (_, row) in enumerate(ordered.iterrows()):
        scene_frame = int(row["scene_frame"])
        action_frame = int(row["action_frame"])
        pair = (scene_frame, action_frame)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        gaze_valid = bool(row.get("valid_input", row.get("gaze_valid", False)))
        gaze_valid = gaze_valid and math.isfinite(safe_float(row.get("gaze_x"))) and math.isfinite(safe_float(row.get("gaze_y")))
        scene_key = (str(scene_meta.path), int(scene_frame))
        action_key = (str(action_meta.path), int(action_frame))
        scene_needs_previous = scene_frame > 0 and (scene_key not in quality_cache or scene_key not in motion_cache)
        action_needs_previous = action_frame > 0 and action_key not in quality_cache
        scene_previous_image = (
            _cached_frame(scene_meta.path, scene_frame - 1, frame_cache, frame_readers)
            if scene_needs_previous
            else None
        )
        action_previous_image = (
            _cached_frame(action_meta.path, action_frame - 1, frame_cache, frame_readers)
            if action_needs_previous
            else None
        )
        scene_frame_image = _cached_frame(scene_meta.path, scene_frame, frame_cache, frame_readers)
        action_frame_image = _cached_frame(action_meta.path, action_frame, frame_cache, frame_readers)
        scene_quality = assess_frame_quality_at(
            scene_meta.path,
            scene_frame,
            config,
            quality_cache,
            frame=scene_frame_image,
            previous_frame=scene_previous_image,
        )
        action_quality = assess_frame_quality_at(
            action_meta.path,
            action_frame,
            config,
            quality_cache,
            frame=action_frame_image,
            previous_frame=action_previous_image,
        )
        if action_frame < 0 or action_frame >= action_meta.frame_count:
            action_quality = FrameQuality(valid=False, reason="action_frame_out_of_range")
        if scene_frame < 0 or scene_frame >= scene_meta.frame_count:
            scene_quality = FrameQuality(valid=False, reason="scene_frame_out_of_range")
        scene_motion = assess_head_motion_at(
            scene_meta.path,
            scene_frame,
            config,
            motion_cache,
            frame=scene_frame_image,
            previous_frame=scene_previous_image,
        )
        if not gaze_valid:
            scene_quality = FrameQuality(
                sharpness=scene_quality.sharpness,
                frame_diff=scene_quality.frame_diff,
                valid=False,
                reason="invalid_gaze" if not scene_quality.reason else f"invalid_gaze;{scene_quality.reason}",
            )
        candidates_raw.append(
            {
                "sample_position": sample_position,
                "sample_id": int(row.get("sample_id", ordered.index[sample_position])),
                "fixation_id": int(row["fixation_id"]),
                "scene_frame": scene_frame,
                "action_frame": action_frame,
                "scene_quality": scene_quality,
                "action_quality": action_quality,
                "head_motion": scene_motion,
                "pair_quality_ok": bool(scene_quality.valid and action_quality.valid and scene_motion.valid),
                "reason": pair_quality_reason(scene_quality, action_quality, scene_motion),
            }
        )
    if not candidates_raw:
        return []

    scene_sharp = _normalize_quality_values(np.asarray([item["scene_quality"].sharpness for item in candidates_raw]))
    action_sharp = _normalize_quality_values(np.asarray([item["action_quality"].sharpness for item in candidates_raw]))
    scene_diff = _normalize_quality_values(np.asarray([item["scene_quality"].frame_diff for item in candidates_raw]), inverse=True)
    action_diff = _normalize_quality_values(np.asarray([item["action_quality"].frame_diff for item in candidates_raw]), inverse=True)
    scene_motion = _normalize_quality_values(
        np.asarray([item["head_motion"].global_shift_px for item in candidates_raw]), inverse=True
    )
    flow_motion = _normalize_quality_values(
        np.asarray([item["head_motion"].flow_p95_px for item in candidates_raw]), inverse=True
    )
    total = max(len(candidates_raw) - 1, 1)
    center_scores = np.asarray(
        [1.0 - abs(2.0 * item["sample_position"] / total - 1.0) for item in candidates_raw],
        dtype=np.float64,
    )
    output: list[AnchorCandidate] = []
    for index, item in enumerate(candidates_raw):
        # The min of the two view scores ensures a sharp scene frame paired
        # with a blurred action frame cannot rank as a strong anchor.
        scene_score = 0.65 * scene_sharp[index] + 0.35 * scene_diff[index]
        action_score = 0.65 * action_sharp[index] + 0.35 * action_diff[index]
        view_score = min(scene_score, action_score)
        motion_score = min(scene_motion[index], flow_motion[index])
        pair_score = float(0.75 * view_score + 0.25 * motion_score)
        anchor_score = float(0.75 * pair_score + 0.25 * center_scores[index])
        output.append(
            AnchorCandidate(
                sample_position=int(item["sample_position"]),
                sample_id=int(item["sample_id"]),
                fixation_id=int(item["fixation_id"]),
                scene_frame=int(item["scene_frame"]),
                action_frame=int(item["action_frame"]),
                center_score=float(center_scores[index]),
                pair_quality_score=pair_score,
                anchor_score=anchor_score,
                pair_quality_ok=bool(item["pair_quality_ok"]),
                scene_quality=item["scene_quality"],
                action_quality=item["action_quality"],
                head_motion=item["head_motion"],
                reason=str(item["reason"]),
            )
        )
    return rank_anchor_candidates(output)


def detect_imu_motion_intervals(
    input_dir: Path,
    sd_threshold: float = 3.0,
    *,
    scene_start_ns: float | None = None,
) -> list[tuple[float, float, float]]:
    """Detect high head-motion time intervals from IMU gyroscope data.

    Returns a list of (start_time_sec, end_time_sec, peak_magnitude_deg_s).
    If IMU data does not exist, has fewer than 20 rows, or lacks gyro columns,
    returns an empty list.
    """
    candidates = [
        input_dir / "imu.csv",
        input_dir / "source" / "imu.csv",
        input_dir / "canonical" / "imu.csv",
        input_dir.parent / "imu.csv",
    ]
    imu_path = next((p for p in candidates if p.is_file() and p.stat().st_size > 200), None)
    if imu_path is None:
        return []
    try:
        df = pd.read_csv(imu_path)
        if len(df) < 20:
            return []
        gyro_cols = None
        for cols in (
            ["gyro_x_deg_s", "gyro_y_deg_s", "gyro_z_deg_s"],
            ["gyro_x", "gyro_y", "gyro_z"],
        ):
            if all(c in df.columns for c in cols):
                gyro_cols = cols
                break
        if gyro_cols is None:
            return []

        df_clean = df.dropna(subset=gyro_cols).copy()
        if len(df_clean) < 20:
            return []

        gx = df_clean[gyro_cols[0]].to_numpy(dtype=float)
        gy = df_clean[gyro_cols[1]].to_numpy(dtype=float)
        gz = df_clean[gyro_cols[2]].to_numpy(dtype=float)
        mag = np.sqrt(gx**2 + gy**2 + gz**2)
        mean_mag = float(np.mean(mag))
        std_mag = float(np.std(mag))
        if std_mag <= 1e-4:
            return []

        threshold = mean_mag + sd_threshold * std_mag
        high_mask = mag > threshold
        if not np.any(high_mask):
            return []

        time_sec = None
        for col, scale in [
            ("host_monotonic_ns", 1e9),
            ("imu_timestamp_ns", 1e9),
            ("utc_time_ns", 1e9),
            ("lsl_time_s", 1.0),
        ]:
            if col in df_clean.columns and df_clean[col].dropna().count() >= 20:
                raw_t = df_clean[col].to_numpy(dtype=float)
                if col == "host_monotonic_ns" and scene_start_ns is not None:
                    time_sec = (raw_t - scene_start_ns) / scale
                else:
                    time_sec = (raw_t - raw_t[0]) / scale
                break

        if time_sec is None:
            return []

        high_times = time_sec[high_mask]
        high_mags = mag[high_mask]

        intervals: list[tuple[float, float, float]] = []
        cur_start = float(high_times[0])
        cur_end = float(high_times[0])
        cur_peak = float(high_mags[0])

        for t_val, m_val in zip(high_times[1:], high_mags[1:]):
            t_f = float(t_val)
            m_f = float(m_val)
            if t_f - cur_end <= 0.5:
                cur_end = t_f
                cur_peak = max(cur_peak, m_f)
            else:
                intervals.append((max(0.0, cur_start - 0.2), cur_end + 0.2, cur_peak))
                cur_start = t_f
                cur_end = t_f
                cur_peak = m_f
        intervals.append((max(0.0, cur_start - 0.2), cur_end + 0.2, cur_peak))
        return intervals
    except Exception:
        return []


def detect_fixation_large_head_motion(
    candidates: list[AnchorCandidate],
    config: Config,
    *,
    imu_intervals: Optional[list[tuple[float, float, float]]] = None,
    fixation_time_range: Optional[tuple[float, float]] = None,
) -> tuple[bool, str]:
    """Detect whether a fixation exhibits significant head/camera motion.

    Checks IMU gyroscope 3-SD threshold crossings first if available.
    Then checks optical head motion metrics (shift, rotation, flow).
    """
    reasons: list[str] = []
    if imu_intervals and fixation_time_range:
        f_start, f_end = fixation_time_range
        for i_start, i_end, peak_mag in imu_intervals:
            if max(f_start, i_start) <= min(f_end, i_end):
                reasons.append(f"imu_gyro_exceeded_3sd(peak={peak_mag:.1f}deg/s)")
                break

    if candidates:
        max_shift = 0.0
        max_flow = 0.0
        max_rot = 0.0
        for cand in candidates:
            hm = cand.head_motion
            if hm is not None:
                if math.isfinite(hm.global_shift_px):
                    max_shift = max(max_shift, float(hm.global_shift_px))
                if math.isfinite(hm.flow_p95_px):
                    max_flow = max(max_flow, float(hm.flow_p95_px))
                if math.isfinite(hm.rotation_deg):
                    max_rot = max(max_rot, abs(float(hm.rotation_deg)))

        threshold_shift = float(getattr(config, "cross_fixation_large_motion_shift_px", 12.0))
        threshold_flow = float(getattr(config, "cross_fixation_large_motion_flow_p95_px", 16.0))
        threshold_rot = float(getattr(config, "cross_fixation_large_motion_rotation_deg", 3.0))

        if max_shift > threshold_shift:
            reasons.append(f"large_head_shift({max_shift:.1f}px>{threshold_shift:.1f}px)")
        if max_flow > threshold_flow:
            reasons.append(f"large_head_flow({max_flow:.1f}px>{threshold_flow:.1f}px)")
        if max_rot > threshold_rot:
            reasons.append(f"large_head_rotation({max_rot:.1f}deg>{threshold_rot:.1f}deg)")

    if reasons:
        return True, ";".join(reasons)
    return False, ""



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


# ---------------------------------------------------------------------------
# Fixation-centric V2 Phase 2 helpers
# ---------------------------------------------------------------------------


def _inside_frame_xy(xy: np.ndarray, frame_size: tuple[int, int]) -> bool:
    """Return whether one action-camera point is finite and inside bounds."""
    point = np.asarray(xy, dtype=np.float64).reshape(-1)
    if point.size != 2 or not np.isfinite(point).all():
        return False
    width, height = [float(value) for value in frame_size]
    return bool(0.0 <= point[0] < width and 0.0 <= point[1] < height)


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


def _local_control_indices(
    scene_gaze_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: Iterable[str],
    target_index: int,
    scene_size: tuple[int, int],
    radius_norm: float,
) -> np.ndarray:
    """Return reliable, local, non-repair controls for one target sample."""
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    mapped_mask = np.asarray(mapped_mask, dtype=bool)
    sources = np.asarray(list(mapping_source), dtype=object)
    if len(scene_gaze_xy) != len(mapped_mask) or len(sources) != len(mapped_mask):
        return np.asarray([], dtype=np.int64)
    if target_index < 0 or target_index >= len(scene_gaze_xy) or not np.isfinite(scene_gaze_xy[target_index]).all():
        return np.asarray([], dtype=np.int64)
    eligible = mapped_mask & np.isfinite(scene_gaze_xy).all(axis=1)
    eligible &= np.asarray([not str(value).endswith("REPAIR") for value in sources], dtype=bool)
    indices = np.flatnonzero(eligible)
    if len(indices) == 0:
        return np.asarray([], dtype=np.int64)
    scene_size_array = np.asarray(scene_size, dtype=np.float64)
    distances = np.linalg.norm((scene_gaze_xy[indices] - scene_gaze_xy[target_index]) / scene_size_array, axis=1)
    return indices[distances <= max(float(radius_norm), 0.0)]


def _non_degenerate_support(points: np.ndarray) -> bool:
    """Require 2-D support before fitting a local geometric transform."""
    points = np.asarray(points, dtype=np.float64)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
        return False
    centered = points - np.mean(points, axis=0, keepdims=True)
    if np.linalg.matrix_rank(centered, tol=1e-7) < 2:
        return False
    hull = cv2.convexHull(points.astype(np.float32))
    return bool(len(hull) >= 3 and cv2.contourArea(hull) > 1e-6)


def _transform_well_conditioned(
    transform: np.ndarray,
    points_uv: np.ndarray,
    *,
    homography: bool,
) -> bool:
    """Reject collapsed, singular, or locally explosive normalized maps."""
    matrix = np.asarray(transform, dtype=np.float64)
    points = np.asarray(points_uv, dtype=np.float64).reshape(-1, 2)
    if not np.isfinite(matrix).all() or not _non_degenerate_support(points):
        return False
    if not homography:
        if matrix.shape != (2, 3):
            return False
        jacobian = matrix[:, :2]
    else:
        if matrix.shape != (3, 3):
            return False
        homogeneous = np.column_stack((points, np.ones(len(points), dtype=np.float64))) @ matrix.T
        denominator = homogeneous[:, 2]
        if (
            not np.isfinite(denominator).all()
            or np.any(np.abs(denominator) < 1e-6)
            or np.any(np.sign(denominator) != np.sign(denominator[0]))
        ):
            return False
        center = np.mean(points, axis=0)
        epsilon = 1e-4
        probe = np.asarray(
            [center, center + [epsilon, 0.0], center + [0.0, epsilon]],
            dtype=np.float64,
        )
        projected_h = np.column_stack((probe, np.ones(len(probe)))) @ matrix.T
        den = projected_h[:, 2]
        if not np.isfinite(den).all() or np.any(np.abs(den) < 1e-6):
            return False
        projected = projected_h[:, :2] / den[:, None]
        jacobian = np.column_stack(
            ((projected[1] - projected[0]) / epsilon, (projected[2] - projected[0]) / epsilon)
        )
    if not np.isfinite(jacobian).all() or abs(float(np.linalg.det(jacobian))) < 1e-6:
        return False
    singular_values = np.linalg.svd(jacobian, compute_uv=False)
    return bool(
        len(singular_values) == 2
        and float(singular_values.min()) >= 0.02
        and float(singular_values.max()) <= 50.0
    )


def _fit_local_affine(
    scene_points: np.ndarray,
    action_points: np.ndarray,
    config: Config,
) -> tuple[Optional[np.ndarray], int, float]:
    """Fit a guarded normalized local affine transform."""
    if len(scene_points) < max(int(config.local_affine_min_controls), 3) or not _non_degenerate_support(scene_points):
        return None, 0, float("nan")
    try:
        affine, mask = cv2.estimateAffine2D(
            np.asarray(scene_points, dtype=np.float32),
            np.asarray(action_points, dtype=np.float32),
            method=cv2.RANSAC,
            ransacReprojThreshold=float(config.local_affine_max_residual_norm),
            maxIters=3000,
            confidence=0.99,
            refineIters=10,
        )
    except cv2.error:
        return None, 0, float("nan")
    if affine is None or mask is None:
        return None, 0, float("nan")
    inliers = mask.reshape(-1).astype(bool)
    inlier_count = int(inliers.sum())
    if inlier_count < max(3, int(config.local_affine_min_controls) - 1):
        return None, inlier_count, float("nan")
    predicted = cv2.transform(np.asarray(scene_points[inliers], dtype=np.float32).reshape(1, -1, 2), affine).reshape(-1, 2)
    residual = np.linalg.norm(predicted - np.asarray(action_points[inliers], dtype=np.float32), axis=1)
    residual_norm = float(np.median(residual)) if len(residual) else float("nan")
    if not np.isfinite(residual_norm) or residual_norm > float(config.local_affine_max_residual_norm):
        return None, inlier_count, residual_norm
    # A rank-deficient set of gaze controls is not a meaningful local affine.
    if not _non_degenerate_support(scene_points[inliers]) or not _non_degenerate_support(action_points[inliers]):
        return None, inlier_count, residual_norm
    return np.asarray(affine, dtype=np.float32), inlier_count, residual_norm


def _fit_local_homography(
    scene_points: np.ndarray,
    action_points: np.ndarray,
    config: Config,
) -> tuple[Optional[np.ndarray], int, float]:
    """Fit a strictly local RANSAC homography with support/QC guards."""
    if len(scene_points) < max(int(config.local_homography_min_controls), 4) or not _non_degenerate_support(scene_points):
        return None, 0, float("nan")
    try:
        homography, mask = cv2.findHomography(
            np.asarray(scene_points, dtype=np.float32),
            np.asarray(action_points, dtype=np.float32),
            method=cv2.RANSAC,
            ransacReprojThreshold=float(config.local_homography_ransac_threshold_norm),
            maxIters=3000,
            confidence=0.99,
        )
    except cv2.error:
        return None, 0, float("nan")
    if homography is None or mask is None or not np.isfinite(homography).all():
        return None, 0, float("nan")
    inliers = mask.reshape(-1).astype(bool)
    inlier_count = int(inliers.sum())
    if inlier_count < int(config.local_homography_min_inliers):
        return None, inlier_count, float("nan")
    projected = cv2.perspectiveTransform(
        np.asarray(scene_points[inliers], dtype=np.float32).reshape(1, -1, 2),
        homography,
    ).reshape(-1, 2)
    residual = np.linalg.norm(projected - np.asarray(action_points[inliers], dtype=np.float32), axis=1)
    residual_norm = float(np.median(residual)) if len(residual) else float("nan")
    if not np.isfinite(residual_norm) or residual_norm > float(config.local_homography_max_residual_norm):
        return None, inlier_count, residual_norm
    if not _non_degenerate_support(scene_points[inliers]) or not _non_degenerate_support(action_points[inliers]):
        return None, inlier_count, residual_norm
    return np.asarray(homography, dtype=np.float32), inlier_count, residual_norm


def apply_normalized_transform_to_samples(
    scene_points_uv: np.ndarray,
    transform: np.ndarray,
    action_size: tuple[int, int],
    *,
    homography: bool = False,
) -> np.ndarray:
    """Apply one normalized frame transform independently to every gaze point.

    The input can contain any number of samples from the same source frame.
    Invalid transforms and predictions outside the external image remain NaN.
    """
    points = np.asarray(scene_points_uv, dtype=np.float32)
    original_shape = points.shape
    if points.ndim == 1:
        points = points.reshape(1, 2)
    else:
        points = points.reshape(-1, 2)
    matrix = np.asarray(transform, dtype=np.float32)
    expected_shape = (3, 3) if homography else (2, 3)
    output = np.full((len(points), 2), np.nan, dtype=np.float32)
    if matrix.shape != expected_shape or not np.isfinite(matrix).all():
        return output.reshape(original_shape)
    finite = np.isfinite(points).all(axis=1)
    if finite.any():
        if homography:
            homogeneous = np.column_stack((points[finite], np.ones(int(finite.sum()), dtype=np.float32))) @ matrix.T
            denominator = homogeneous[:, 2]
            projected = np.full((len(homogeneous), 2), np.nan, dtype=np.float32)
            denominator_ok = np.isfinite(denominator) & (np.abs(denominator) >= 1e-6)
            # Reject a local horizon crossing around a gaze point. OpenCV's
            # perspectiveTransform can return a finite zero-like value when
            # the homogeneous denominator is exactly zero.
            finite_points = points[finite]
            neighborhood_offsets = np.asarray(
                [
                    [0.0, 0.0],
                    [0.02, 0.0],
                    [-0.02, 0.0],
                    [0.0, 0.02],
                    [0.0, -0.02],
                    [0.02, 0.02],
                    [0.02, -0.02],
                    [-0.02, 0.02],
                    [-0.02, -0.02],
                ],
                dtype=np.float32,
            )
            neighborhood = finite_points[:, None, :] + neighborhood_offsets[None, :, :]
            neighborhood_h = np.concatenate(
                (neighborhood, np.ones((*neighborhood.shape[:2], 1), dtype=np.float32)), axis=2
            ) @ matrix.T
            neighborhood_denominator = neighborhood_h[..., 2]
            neighborhood_safe = (
                np.isfinite(neighborhood_denominator).all(axis=1)
                & (np.abs(neighborhood_denominator) >= 1e-6).all(axis=1)
                & (
                    np.sign(neighborhood_denominator)
                    == np.sign(neighborhood_denominator[:, :1])
                ).all(axis=1)
            )
            denominator_ok &= neighborhood_safe
            projected[denominator_ok] = homogeneous[denominator_ok, :2] / denominator[denominator_ok, None]
        else:
            try:
                projected = cv2.transform(points[finite].reshape(1, -1, 2), matrix).reshape(-1, 2)
            except cv2.error:
                return output.reshape(original_shape)
        pixel_size = np.asarray(action_size, dtype=np.float32).reshape(2)
        projected *= pixel_size
        inside = (
            np.isfinite(projected).all(axis=1)
            & (projected[:, 0] >= 0)
            & (projected[:, 0] < pixel_size[0])
            & (projected[:, 1] >= 0)
            & (projected[:, 1] < pixel_size[1])
        )
        finite_indices = np.flatnonzero(finite)
        output[finite_indices[inside]] = projected[inside]
    return output.reshape(original_shape)


def samplewise_transform_refresh_reason(
    *,
    previous_fixation_id: Optional[int],
    fixation_id: int,
    scene_stable: bool,
    action_stable: bool,
    support_count: int,
    minimum_support: int,
    occluded: bool = False,
    geometry_ok: bool = True,
) -> str:
    """Explain why a prior paired-view transform cannot be reused."""
    if previous_fixation_id is None or int(previous_fixation_id) != int(fixation_id):
        return "fixation_boundary"
    if not scene_stable or not action_stable:
        return "motion_qc"
    if occluded:
        return "occlusion"
    if int(support_count) < max(int(minimum_support), 1):
        return "poor_support"
    if not geometry_ok:
        return "geometry_error"
    return "stable_views"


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


def _predict_local_transform(
    scene_point: np.ndarray,
    action_size: tuple[int, int],
    transform: np.ndarray,
    *,
    homography: bool,
) -> Optional[np.ndarray]:
    """Apply a normalized local transform and enforce action bounds."""
    point = np.asarray(scene_point, dtype=np.float32).reshape(1, 1, 2)
    try:
        if homography:
            predicted = cv2.perspectiveTransform(point, transform).reshape(2)
        else:
            predicted = cv2.transform(point, transform).reshape(2)
    except cv2.error:
        return None
    if not np.isfinite(predicted).all():
        return None
    action_width, action_height = [float(value) for value in action_size]
    if not (0.0 <= float(predicted[0]) < 1.0 and 0.0 <= float(predicted[1]) < 1.0):
        return None
    return (predicted * np.asarray([action_width, action_height], dtype=np.float32)).astype(np.float32)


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


# ---------------------------------------------------------------------------
# Debug and rendering
# ---------------------------------------------------------------------------


def resize_for_display(frame: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    height, width = frame.shape[:2]
    if max_side <= 0 or max(height, width) <= max_side:
        return frame.copy(), 1.0
    scale = max_side / max(height, width)
    out = cv2.resize(frame, (int(round(width * scale)), int(round(height * scale))), interpolation=cv2.INTER_AREA)
    return out, scale


def draw_point(frame: np.ndarray, xy: Iterable[float], color: tuple[int, int, int], radius: int = 10, label: str = "") -> None:
    x, y = [safe_float(v) for v in xy]
    if not math.isfinite(x) or not math.isfinite(y):
        return
    point = (int(round(x)), int(round(y)))
    cv2.circle(frame, point, radius + 3, (0, 0, 0), thickness=5, lineType=cv2.LINE_AA)
    cv2.circle(frame, point, radius, color, thickness=3, lineType=cv2.LINE_AA)
    if label:
        cv2.putText(frame, label, (point[0] + 12, point[1] - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(frame, label, (point[0] + 12, point[1] - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.65, color, 2, cv2.LINE_AA)


def save_keyframe_debug(
    debug_dir: Path,
    sequence_number: int,
    scene_frame: np.ndarray,
    action_frame: np.ndarray,
    gaze_xy: np.ndarray,
    transfer: LocalTransfer,
    correspondences: Optional[CorrespondenceSet],
) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    stem = f"keyframe_{sequence_number:04d}"
    scene_display, scene_scale = resize_for_display(scene_frame, 900)
    action_display, action_scale = resize_for_display(action_frame, 900)
    draw_point(scene_display, np.asarray(gaze_xy) * scene_scale, (0, 165, 255), radius=12, label="scene gaze")
    if transfer.valid:
        draw_point(action_display, transfer.action_xy * action_scale, (0, 220, 0), radius=12, label=f"{transfer.method} {transfer.match_confidence:.2f}")
    cv2.imwrite(str(debug_dir / f"{stem}_scene.jpg"), scene_display, [cv2.IMWRITE_JPEG_QUALITY, 90])
    cv2.imwrite(str(debug_dir / f"{stem}_action.jpg"), action_display, [cv2.IMWRITE_JPEG_QUALITY, 90])

    scene_panel = scene_display.copy()
    action_panel = action_display.copy()
    height = max(scene_panel.shape[0], action_panel.shape[0])
    canvas = np.zeros((height, scene_panel.shape[1] + action_panel.shape[1], 3), dtype=np.uint8)
    canvas[: scene_panel.shape[0], : scene_panel.shape[1]] = scene_panel
    canvas[: action_panel.shape[0], scene_panel.shape[1] :] = action_panel
    if correspondences is not None and len(correspondences.scene_xy):
        scores = correspondences.confidence_norm
        chosen = np.argsort(-scores)[: min(80, len(scores))]
        for i in chosen:
            p1 = correspondences.scene_xy[i] * scene_scale
            p2 = correspondences.action_xy[i] * action_scale + np.array([scene_panel.shape[1], 0], dtype=np.float32)
            color = (int(255 * (1 - scores[i])), int(255 * scores[i]), 80)
            cv2.line(canvas, tuple(np.round(p1).astype(int)), tuple(np.round(p2).astype(int)), color, 1, cv2.LINE_AA)
        draw_point(canvas, np.asarray(gaze_xy) * scene_scale, (0, 165, 255), radius=12, label="scene gaze")
        if transfer.valid:
            draw_point(canvas, transfer.action_xy * action_scale + np.array([scene_panel.shape[1], 0]), (0, 220, 0), radius=12, label="transfer")
    cv2.putText(canvas, f"local={transfer.local_match_count} inliers={transfer.local_inlier_count}", (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.imwrite(str(debug_dir / f"{stem}_matches.jpg"), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])


def build_frame_annotations(
    samples: pd.DataFrame,
    *,
    display_points: Optional[list[dict[str, Any]] | tuple[dict[str, Any], ...]] = None,
) -> tuple[dict[int, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
    scene_annotations: dict[int, list[dict[str, Any]]] = defaultdict(list)
    action_annotations: dict[int, list[dict[str, Any]]] = defaultdict(list)
    fixation_ids = pd.to_numeric(
        samples.get("fixation_id", pd.Series(0, index=samples.index)),
        errors="coerce",
    ).fillna(0).astype(int)
    event_types = (
        samples["event_type"].fillna("unknown").astype(str).str.strip().str.casefold()
        if "event_type" in samples
        else pd.Series("unknown", index=samples.index)
    )
    annotation_groups = [
        f"fixation:{fixation_id}"
        if fixation_id > 0
        else f"event:{event_type if event_type else 'unknown'}"
        for fixation_id, event_type in zip(fixation_ids, event_types)
    ]
    annotation_samples = samples.copy(deep=False)
    annotation_samples["_annotation_group"] = annotation_groups

    def _annotation_identity(group_name: str) -> tuple[int, str]:
        if group_name.startswith("fixation:"):
            return int(group_name.split(":", 1)[1]), "fixation"
        return 0, group_name.split(":", 1)[1]

    candidate_mask = samples["valid"].astype(bool)
    if "candidate_available" in samples:
        candidate_mask |= samples["candidate_available"].astype(bool)
    valid = samples[candidate_mask & np.isfinite(samples["action_gaze_x"]) & np.isfinite(samples["action_gaze_y"])]
    for frame, group in annotation_samples.groupby("scene_frame"):
        for group_name, fix_group in group.groupby("_annotation_group"):
            fixation_id, event_type = _annotation_identity(str(group_name))
            gaze_x = float(np.nanmedian(fix_group["scene_gaze_x"]))
            gaze_y = float(np.nanmedian(fix_group["scene_gaze_y"]))
            if math.isfinite(gaze_x) and math.isfinite(gaze_y):
                scene_annotations[int(frame)].append(
                    {
                        "fixation_id": fixation_id,
                        "event_type": event_type,
                        "xy": (gaze_x, gaze_y),
                    }
                )
    for frame, group in valid.merge(
        annotation_samples[["_annotation_group"]],
        left_index=True,
        right_index=True,
    ).groupby("action_frame"):
        for group_name, fix_group in group.groupby("_annotation_group"):
            fixation_id, event_type = _annotation_identity(str(group_name))
            x = float(np.nanmedian(fix_group["action_gaze_x"]))
            y = float(np.nanmedian(fix_group["action_gaze_y"]))
            if math.isfinite(x) and math.isfinite(y):
                source_values = (
                    fix_group["transfer_source"].fillna("").astype(str).str.strip()
                    if "transfer_source" in fix_group
                    else pd.Series("", index=fix_group.index)
                )
                if "mapping_source" in fix_group:
                    source_values = source_values.where(
                        source_values != "",
                        fix_group["mapping_source"].fillna("").astype(str).str.strip(),
                    )
                source_values = source_values.where(source_values != "", "unknown")
                source = str(Counter(source_values).most_common(1)[0][0])
                match_values = pd.to_numeric(fix_group["match_confidence"], errors="coerce")
                track_values = pd.to_numeric(fix_group["track_confidence"], errors="coerce")
                match_conf = float(np.nanmedian(match_values)) if np.isfinite(match_values).any() else float("nan")
                track_conf = float(np.nanmedian(track_values)) if np.isfinite(track_values).any() else float("nan")
                action_annotations[int(frame)].append(
                    {
                        "fixation_id": fixation_id,
                        "event_type": event_type,
                        "xy": (x, y),
                        "source": source,
                        "confidence_level": str(Counter(fix_group["confidence_level"]).most_common(1)[0][0]) if "confidence_level" in fix_group else "UNAVAILABLE",
                        "manual_review_required": bool(fix_group.get("manual_review_required", pd.Series(False, index=fix_group.index)).any()),
                        "mapping_reason": str(Counter(fix_group["mapping_reason"]).most_common(1)[0][0]) if "mapping_reason" in fix_group else "",
                        "match_confidence": match_conf,
                        "track_confidence": track_conf,
                    }
                )
    # Display-only rows come from the separate fixation_display_points.csv
    # export, never from the analytical sample table. They share this builder
    # with the ordinary transfer annotations so a rendered display export
    # uses precisely the same bounded interpolation as playback.
    for point in display_points or ():
        def _flag(name: str) -> bool:
            value = point.get(name)
            if isinstance(value, str):
                return value.strip().casefold() not in {"", "0", "false", "no", "n", "f"}
            return bool(value)

        if not (
            _flag("is_synthetic")
            and _flag("display_only")
            and _flag("exclude_from_statistics")
        ):
            continue
        try:
            frame = int(point["action_frame_index"])
            x = float(point["action_gaze_x"])
            y = float(point["action_gaze_y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        action_annotations[frame].append(
            {
                "fixation_id": point.get("transfer_fixation_id") or "display",
                "xy": (x, y),
                "source": "display_only",
                "confidence_level": "DISPLAY ONLY",
                "match_confidence": float("nan"),
                "track_confidence": float("nan"),
                "display_only": True,
                "display_method": str(point.get("display_method") or ""),
            }
        )
    return scene_annotations, action_annotations


def render_video(
    input_path: Path,
    output_path: Path,
    fps: float,
    annotations: dict[int, list[dict[str, Any]]],
    render_max_side: int,
    kind: str,
    logger: CsvLogger,
    progress_callback: Optional[Callable[[float], None]] = None,
    cancellation_callback: Optional[Callable[[], bool]] = None,
) -> None:
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        logger.error("render_video", f"Could not open input for rendering: {input_path}", input_file=str(input_path))
        return
    ok, first = cap.read()
    if not ok:
        cap.release()
        logger.error("render_video", f"Could not read first frame: {input_path}", input_file=str(input_path))
        return
    first_display, scale = resize_for_display(first, render_max_side)
    writer = cv2.VideoWriter(
        str(output_path),
        cv2.VideoWriter_fourcc(*"mp4v"),
        fps,
        (first_display.shape[1], first_display.shape[0]),
    )
    if not writer.isOpened():
        cap.release()
        logger.error("render_video", f"Could not open output writer: {output_path}", output_file=str(output_path))
        return

    frame_index = 0
    frame = first
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    progress_step = max(1, total_frames // 100) if total_frames > 0 else 10
    try:
        while True:
            if cancellation_callback is not None and cancellation_callback():
                raise PipelineCancelled(f"Gaze transfer cancelled during render_{kind}.")
            display, scale = resize_for_display(frame, render_max_side)
            for ann in annotations.get(frame_index, []):
                if kind == "scene":
                    color = (0, 165, 255)
                    label = (
                        f"F{ann['fixation_id']}"
                        if ann["fixation_id"] > 0
                        else str(ann.get("event_type") or "unknown").upper()
                    )
                    radius = 12
                elif ann.get("display_only"):
                    color = (190, 40, 210)
                    label = (
                        f"F{ann['fixation_id']} DISPLAY "
                        f"{ann.get('display_method', '')}"
                    ).strip()
                    radius = 11
                else:
                    source = ann.get("source", "mast3r")
                    review_only = bool(ann.get("manual_review_required", False))
                    color = (0, 180, 255) if review_only else ((0, 220, 0) if source == "cotracker" else (255, 160, 0))
                    confidence_level = ann.get("confidence_level", "")
                    event_type = str(ann.get("event_type") or "fixation")
                    prefix = (
                        f"F{ann['fixation_id']}"
                        if ann["fixation_id"] > 0
                        else event_type.upper()
                    )
                    label = f"{prefix} {'REVIEW ' if review_only else ''}{source} {confidence_level} m={ann.get('match_confidence', float('nan')):.2f} t={ann.get('track_confidence', float('nan')):.2f}"
                    radius = 10 if source == "cotracker" else 14
                draw_point(display, np.asarray(ann["xy"]) * scale, color, radius=radius, label=label)
            cv2.putText(display, f"frame={frame_index}  {kind}", (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(display, f"frame={frame_index}  {kind}", (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)
            writer.write(display)
            frame_index += 1
            if progress_callback is not None and (
                frame_index == 1 or frame_index % progress_step == 0
            ):
                progress_callback(
                    min(1.0, frame_index / max(total_frames, frame_index, 1))
                )
            ok, frame = cap.read()
            if not ok:
                break
    finally:
        writer.release()
        cap.release()
    if progress_callback is not None:
        progress_callback(1.0)
    logger.log(
        "render_video",
        f"Rendered {kind} overlay video",
        output_file=str(output_path),
        frames=frame_index,
        width=int(first_display.shape[1]),
        height=int(first_display.shape[0]),
    )


def choose_qa_fixations(samples: pd.DataFrame, count: int = 20) -> list[int]:
    ids = sorted(int(x) for x in samples.loc[samples["fixation_id"] > 0, "fixation_id"].unique())
    if len(ids) <= count:
        return ids
    positions = np.linspace(0, len(ids) - 1, count).round().astype(int)
    return [ids[int(i)] for i in positions]


def make_qa_contact_sheet(
    samples: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    output_dir: Path,
    logger: CsvLogger,
    cancellation_callback: Optional[Callable[[], bool]] = None,
) -> list[int]:
    qa_dir = output_dir / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    fixation_ids = choose_qa_fixations(samples, 20)
    tiles: list[np.ndarray] = []
    review_rows: list[dict[str, Any]] = []
    tile_width, tile_height = 580, 330
    panel_width = 280
    panel_max_side = min(panel_width, tile_height - 54)
    scene_reader = VideoFrameReader(scene_meta.path)
    action_reader = VideoFrameReader(action_meta.path)
    try:
        for fixation_id in fixation_ids:
            if cancellation_callback is not None and cancellation_callback():
                raise PipelineCancelled("Gaze transfer cancelled during QA output.")
            group = samples[samples["fixation_id"] == fixation_id].sort_values("timestamp")
            candidate_mask = group["valid"].astype(bool)
            if "candidate_available" in group:
                candidate_mask |= group["candidate_available"].astype(bool)
            valid_group = group[candidate_mask & np.isfinite(group["action_gaze_x"]) & np.isfinite(group["action_gaze_y"])]
            row = valid_group.iloc[len(valid_group) // 2] if len(valid_group) else group.iloc[len(group) // 2]
            scene_frame_index = int(row["scene_frame"])
            action_frame_index = int(row["action_frame"])
            scene_frame = scene_reader.read(scene_frame_index)
            action_frame = (
                action_reader.read(action_frame_index)
                if 0 <= action_frame_index < action_meta.frame_count
                else None
            )
            tile = np.full((tile_height, tile_width, 3), 30, dtype=np.uint8)
            if scene_frame is not None:
                scene_display, scene_scale = resize_for_display(scene_frame, panel_max_side)
                x0 = (panel_width - scene_display.shape[1]) // 2
                y0 = 54 + (tile_height - 54 - scene_display.shape[0]) // 2
                tile[y0 : y0 + scene_display.shape[0], x0 : x0 + scene_display.shape[1]] = scene_display
                draw_point(tile, np.asarray([row["scene_gaze_x"], row["scene_gaze_y"]]) * scene_scale + np.array([x0, y0]), (0, 165, 255), radius=7)
            if action_frame is not None:
                action_display, action_scale = resize_for_display(action_frame, panel_max_side)
                x0 = panel_width + (panel_width - action_display.shape[1]) // 2
                y0 = 54 + (tile_height - 54 - action_display.shape[0]) // 2
                tile[y0 : y0 + action_display.shape[0], x0 : x0 + action_display.shape[1]] = action_display
                if math.isfinite(safe_float(row.get("action_gaze_x", float("nan")))) and math.isfinite(safe_float(row.get("action_gaze_y", float("nan")))):
                    action_color = (0, 180, 255) if bool(row.get("manual_review_required", False)) else (0, 220, 0)
                    draw_point(tile, np.asarray([row["action_gaze_x"], row["action_gaze_y"]]) * action_scale + np.array([x0, y0]), action_color, radius=7)
            cv2.putText(tile, f"F{fixation_id}  S{scene_frame_index} -> A{action_frame_index}", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.putText(tile, "scene gaze", (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 165, 255), 1, cv2.LINE_AA)
            cv2.putText(tile, "action transfer", (panel_width + 10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 220, 0), 1, cv2.LINE_AA)
            cv2.imwrite(str(qa_dir / f"fixation_F{fixation_id:02d}.jpg"), tile, [cv2.IMWRITE_JPEG_QUALITY, 95])
            tiles.append(tile)
            review_rows.append(
                {
                    "fixation_id": fixation_id,
                    "scene_frame": scene_frame_index,
                    "action_frame": action_frame_index,
                    "scene_gaze_x": safe_float(row["scene_gaze_x"]),
                    "scene_gaze_y": safe_float(row["scene_gaze_y"]),
                    "action_gaze_x": safe_float(row.get("action_gaze_x", float("nan"))),
                    "action_gaze_y": safe_float(row.get("action_gaze_y", float("nan"))),
                    "valid": bool(row.get("valid", False)),
                    "match_confidence": safe_float(row.get("match_confidence", float("nan"))),
                    "track_confidence": safe_float(row.get("track_confidence", float("nan"))),
                    "manual_object_label": "",
                    "manual_notes": "",
                }
            )
    finally:
        scene_reader.close()
        action_reader.close()
    columns = 4
    rows = int(math.ceil(len(tiles) / columns)) if tiles else 1
    sheet = np.full((rows * tile_height, columns * tile_width, 3), 0, dtype=np.uint8)
    for i, tile in enumerate(tiles):
        r, c = divmod(i, columns)
        sheet[r * tile_height : (r + 1) * tile_height, c * tile_width : (c + 1) * tile_width] = tile
    cv2.imwrite(str(qa_dir / "fixation_qa_contact_sheet.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    write_csv(qa_dir / "manual_review_template.csv", review_rows)
    logger.log("qa", "Created fixation QA contact sheet and manual review template", output_file=str(qa_dir))
    return fixation_ids


# ---------------------------------------------------------------------------
# Output tables and report
# ---------------------------------------------------------------------------


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: normalize_csv_value(row.get(key)) for key in fieldnames})


def normalize_csv_value(value: Any) -> Any:
    if isinstance(value, (np.floating, float)):
        return "" if not math.isfinite(float(value)) else float(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _summarize_execution_timing(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_stage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_stage[str(row.get("stage", "unknown"))].append(row)

    summary: dict[str, dict[str, Any]] = {}
    for stage, stage_rows in sorted(by_stage.items()):
        elapsed = np.asarray(
            [float(row.get("elapsed_seconds", 0.0)) for row in stage_rows],
            dtype=np.float64,
        )
        process_ids = sorted(
            {int(row["process_id"]) for row in stage_rows if row.get("process_id") is not None}
        )
        thread_names = sorted(
            {str(row["thread_name"]) for row in stage_rows if row.get("thread_name")}
        )
        summary[stage] = {
            "count": int(len(stage_rows)),
            "total_seconds": round(float(elapsed.sum()), 6),
            "mean_seconds": round(float(elapsed.mean()), 6),
            "median_seconds": round(float(np.median(elapsed)), 6),
            "p95_seconds": round(float(np.percentile(elapsed, 95)), 6),
            "process_ids": process_ids,
            "process_count": int(len(process_ids)),
            "thread_names": thread_names,
        }
    return summary


def _write_execution_timing(output_dir: Path, run_stats: dict[str, Any]) -> None:
    rows = run_stats.pop("execution_timing_events", [])
    run_stats["execution_timing_summary"] = _summarize_execution_timing(rows)
    write_csv(output_dir / "execution_timing.csv", rows)


def _flush_execution_timing(output_dir: Path, run_stats: dict[str, Any]) -> None:
    if "execution_timing_summary" not in run_stats:
        _write_execution_timing(output_dir, run_stats)


def get_git_revision(path: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )
        return result.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def smooth_results(samples: pd.DataFrame, window: int) -> None:
    samples["action_gaze_x_raw"] = samples["action_gaze_x"]
    samples["action_gaze_y_raw"] = samples["action_gaze_y"]
    samples["action_gaze_x"] = np.nan
    samples["action_gaze_y"] = np.nan
    for fixation_id, index in samples.groupby("fixation_id").groups.items():
        if fixation_id <= 0:
            continue
        group = samples.loc[index].sort_values("timestamp")
        x = pd.to_numeric(group["action_gaze_x_raw"], errors="coerce")
        y = pd.to_numeric(group["action_gaze_y_raw"], errors="coerce")
        smoothed_x = x.rolling(window=max(1, int(window)), center=True, min_periods=1).median()
        smoothed_y = y.rolling(window=max(1, int(window)), center=True, min_periods=1).median()
        evidence_index = group.index[
            group["valid"]
            & np.isfinite(group["action_gaze_x_raw"])
            & np.isfinite(group["action_gaze_y_raw"])
        ]
        samples.loc[evidence_index, "action_gaze_x"] = smoothed_x.loc[evidence_index]
        samples.loc[evidence_index, "action_gaze_y"] = smoothed_y.loc[evidence_index]
        # A forced review candidate must stay visible but must not be silently
        # smoothed into an evidence-backed trajectory.
        review_index = group.index[
            group.get("candidate_available", False)
            & ~group["valid"]
            & np.isfinite(group["action_gaze_x_raw"])
            & np.isfinite(group["action_gaze_y_raw"])
        ]
        samples.loc[review_index, "action_gaze_x"] = samples.loc[review_index, "action_gaze_x_raw"]
        samples.loc[review_index, "action_gaze_y"] = samples.loc[review_index, "action_gaze_y_raw"]


def build_fixation_summary(samples: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for fixation_id, group in samples[samples["fixation_id"] > 0].groupby("fixation_id"):
        input_mask = (
            group["gaze_valid"]
            & np.isfinite(group["scene_gaze_x"])
            & np.isfinite(group["scene_gaze_y"])
            if "gaze_valid" in group
            else pd.Series(True, index=group.index)
        )
        candidate_mask = (
            group["candidate_available"]
            if "candidate_available" in group
            else group["valid"]
        )
        candidate = group[
            input_mask
            & candidate_mask
            & np.isfinite(group["action_gaze_x"])
            & np.isfinite(group["action_gaze_y"])
        ]
        valid = group[group["valid"] & np.isfinite(group["action_gaze_x"]) & np.isfinite(group["action_gaze_y"])]
        evidence_mask = candidate["evidence_backed"] if "evidence_backed" in candidate else pd.Series(False, index=candidate.index)
        low_confidence_mask = candidate["manual_review_required"] if "manual_review_required" in candidate else pd.Series(False, index=candidate.index)
        evidence = candidate[evidence_mask] if len(candidate) else candidate
        low_confidence = candidate[low_confidence_mask] if len(candidate) else candidate
        confidence_series = candidate["mapping_confidence"] if "mapping_confidence" in candidate else pd.Series(dtype=float)
        confidence_values = pd.to_numeric(confidence_series, errors="coerce") if len(candidate) else pd.Series(dtype=float)
        confidence_values = confidence_values[np.isfinite(confidence_values)]
        confidence_levels = [
            str(value).strip().upper()
            for value in (candidate["confidence_level"] if "confidence_level" in candidate else pd.Series(dtype=object)).tolist()
            if str(value).strip()
        ]
        level_rank = {"VERY_LOW": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
        confidence_level = min(confidence_levels, key=lambda value: level_rank.get(value, -1)) if confidence_levels else "UNAVAILABLE"
        reasons: list[str] = []
        for value in (candidate["mapping_reason"] if "mapping_reason" in candidate else pd.Series(dtype=object)).tolist():
            for token in (part.strip() for part in str(value or "").split(";") if part.strip()):
                if token not in reasons:
                    reasons.append(token)
        candidate_count = int(len(candidate))
        input_count = int(input_mask.sum())
        status = "UNMAPPED"
        if candidate_count:
            if len(low_confidence):
                status = (
                    "FULLY_MAPPED_LOW_CONFIDENCE"
                    if candidate_count >= input_count
                    else "PARTIALLY_MAPPED_LOW_CONFIDENCE"
                )
            else:
                status = "FULLY_MAPPED" if candidate_count >= input_count else "PARTIALLY_MAPPED"
        rows.append(
            {
                "fixation_id": int(fixation_id),
                "start_timestamp": int(group["timestamp"].min()),
                "end_timestamp": int(group["timestamp"].max()),
                "duration_ms": float((group["timestamp"].max() - group["timestamp"].min()) / 1000.0),
                "sample_count": int(len(group)),
                "valid_transfer_count": int(len(valid)),
                "valid_transfer_ratio": float(len(valid) / len(group)) if len(group) else float("nan"),
                "candidate_transfer_count": candidate_count,
                "candidate_transfer_ratio": float(candidate_count / input_count) if input_count else float("nan"),
                "evidence_transfer_count": int(len(evidence)),
                "evidence_transfer_ratio": float(len(evidence) / input_count) if input_count else float("nan"),
                "low_confidence_count": int(len(low_confidence)),
                "mapping_status": status,
                "mapping_confidence_median": float(confidence_values.median()) if len(confidence_values) else float("nan"),
                "confidence_level": confidence_level,
                "manual_review_required": bool(len(low_confidence)),
                "evidence_backed": bool(len(candidate) and len(evidence) == len(candidate)),
                "mapping_reason": ";".join(reasons),
                "scene_gaze_x_median": float(np.nanmedian(group["scene_gaze_x"])),
                "scene_gaze_y_median": float(np.nanmedian(group["scene_gaze_y"])),
                "action_gaze_x_median": float(np.nanmedian(valid["action_gaze_x"])) if len(valid) else float("nan"),
                "action_gaze_y_median": float(np.nanmedian(valid["action_gaze_y"])) if len(valid) else float("nan"),
                "match_confidence_median": float(np.nanmedian(valid["match_confidence"])) if len(valid) and np.isfinite(valid["match_confidence"]).any() else float("nan"),
                "track_confidence_median": float(np.nanmedian(valid["track_confidence"])) if len(valid) and np.isfinite(valid["track_confidence"]).any() else float("nan"),
                "dominant_transfer_source": Counter(valid["transfer_source"]).most_common(1)[0][0] if len(valid) else "invalid",
            }
        )
    return pd.DataFrame(rows)


def fixation_mapping_summary_row(
    results: list[dict[str, Any]],
    state: FixationMappingState,
    anchor_candidate_count: int,
    selected_anchor_count: int,
    anchor: Optional[Anchor],
    anchors: Optional[Iterable[Anchor]] = None,
) -> dict[str, Any]:
    """Serialize fixation completeness, anchor, repair, and QC counters."""
    valid_input = [bool(row.get("gaze_valid", False)) and math.isfinite(safe_float(row.get("scene_gaze_x"))) and math.isfinite(safe_float(row.get("scene_gaze_y"))) for row in results]
    mapped = state.action_xy
    candidate_mask = np.asarray(state.mapping_source, dtype=object) != "UNMAPPED"
    candidate_mask &= np.isfinite(mapped).all(axis=1)
    low_confidence_mask = np.asarray(
        [_is_low_confidence_mapping(str(value)) for value in state.mapping_source], dtype=bool
    )
    evidence_mask = candidate_mask & ~low_confidence_mask
    valid_gaze_count = int(sum(valid_input))
    mapped_count = int(np.sum(evidence_mask & np.asarray(valid_input, dtype=bool)))
    candidate_count = int(np.sum(candidate_mask & np.asarray(valid_input, dtype=bool)))
    candidate_coverage = float(candidate_count / valid_gaze_count) if valid_gaze_count else 0.0
    evidence_coverage = float(mapped_count / valid_gaze_count) if valid_gaze_count else 0.0
    mapped_xy = mapped[candidate_mask & np.asarray(valid_input, dtype=bool)]
    if len(mapped_xy):
        median_xy = np.nanmedian(mapped_xy, axis=0)
        dispersion = np.linalg.norm(mapped_xy - median_xy[None, :], axis=1)
        dispersion_median = float(np.nanmedian(dispersion))
        dispersion_p90 = float(np.nanpercentile(dispersion, 90))
    else:
        median_xy = np.array([np.nan, np.nan], dtype=np.float32)
        dispersion_median = float("nan")
        dispersion_p90 = float("nan")
    sources = [str(value) for value in state.mapping_source]
    selected_anchors = list(anchors) if anchors is not None else ([anchor] if anchor is not None else [])
    selected_scene_frames = ";".join(str(item.scene_frame) for item in selected_anchors)
    selected_action_frames = ";".join(str(item.action_frame) for item in selected_anchors)
    selected_anchor_ids = ";".join(str(item.anchor_id) for item in selected_anchors)
    source_counts = Counter(sources)
    secondary_mapped_count = int(sum(bool(row.get("valid", False)) and str(row.get("anchor_role", "")) == "secondary" for row in results))
    secondary_quality_override_count = int(sum(str(row.get("mapping_reason", "")) == "secondary_frame_quality_guarded" for row in results))
    unmapped_reasons = Counter(
        str(row.get("mapping_reason", "")) or str(row.get("mapping_status", "UNMAPPED"))
        for row in results
        if not bool(row.get("valid", False)) or not bool(row.get("candidate_available", False))
    )
    low_confidence_reasons = Counter(
        str(row.get("mapping_reason", "")) or "low_confidence_mapping"
        for row in results
        if bool(row.get("manual_review_required", False))
    )
    confidence_levels = Counter(str(row.get("confidence_level", "UNAVAILABLE")) for row in results)
    return {
        "fixation_id": int(state.fixation_id),
        "sample_count": int(len(results)),
        "valid_gaze_count": valid_gaze_count,
        "anchor_candidate_count": int(anchor_candidate_count),
        "selected_anchor_count": int(selected_anchor_count),
        "best_anchor_scene_frame": int(anchor.scene_frame) if anchor is not None else float("nan"),
        "best_anchor_action_frame": int(anchor.action_frame) if anchor is not None else float("nan"),
        "selected_anchor_scene_frames": selected_scene_frames,
        "selected_anchor_action_frames": selected_action_frames,
        "selected_anchor_ids": selected_anchor_ids,
        "secondary_anchor_scene_frame": int(selected_anchors[1].scene_frame) if len(selected_anchors) > 1 else float("nan"),
        "secondary_anchor_action_frame": int(selected_anchors[1].action_frame) if len(selected_anchors) > 1 else float("nan"),
        "secondary_mapped_count": secondary_mapped_count,
        "secondary_quality_override_count": secondary_quality_override_count,
        "direct_count": int(sum(source.endswith("MAST3R_DIRECT") or source.endswith("MAST3R_DIRECT_SECONDARY") for source in sources)),
        "forward_track_count": int(sum("COTRACKER_FORWARD" in source and "MERGED" not in source for source in sources)),
        "backward_track_count": int(sum("COTRACKER_BACKWARD" in source and "MERGED" not in source for source in sources)),
        "merged_track_count": int(sum("COTRACKER_MERGED" in source for source in sources)),
        "affine_repair_count": int(sum(source == "FIXATION_LOCAL_AFFINE_REPAIR" for source in sources)),
        "homography_repair_count": int(sum(source == "FIXATION_LOCAL_HOMOGRAPHY_REPAIR" for source in sources)),
        "offset_repair_count": int(sum(source in {"FIXATION_OFFSET_REPAIR", "FIXATION_EDGE_OFFSET_REPAIR"} for source in sources)),
        "edge_repair_count": int(sum(source == "FIXATION_EDGE_OFFSET_REPAIR" for source in sources)),
        "interpolation_count": int(sum(source == "FIXATION_INTERPOLATED" for source in sources)),
        "outlier_repair_count": int(sum(source == "FIXATION_OUTLIER_REPAIR" for source in sources)),
        "repair_count": int(np.asarray(state.repaired_mask, dtype=bool).sum()),
        "evidence_mapped_count": mapped_count,
        "candidate_mapped_count": candidate_count,
        "unmapped_count": int(max(0, valid_gaze_count - candidate_count)),
        # ``coverage`` is the effective synchronized-video coordinate coverage
        # now that low-confidence candidates are consumable.  Keep the
        # evidence-only coverage explicit for downstream QA and user review.
        "coverage": candidate_coverage,
        "candidate_coverage": candidate_coverage,
        "evidence_coverage": evidence_coverage,
        "low_confidence_count": int(sum(bool(row.get("manual_review_required", False)) for row in results)),
        "confidence_level_counts": json.dumps(dict(sorted(confidence_levels.items())), ensure_ascii=False),
        "action_gaze_median_x": float(median_xy[0]),
        "action_gaze_median_y": float(median_xy[1]),
        "action_dispersion_median_px": dispersion_median,
        "action_dispersion_p90_px": dispersion_p90,
        "status": str(state.status),
        "analysis_source_id": str(results[0].get("analysis_source_id", "")) if results else "",
        "source_counts": json.dumps(dict(sorted(source_counts.items())), ensure_ascii=False),
        "unmapped_reason_counts": json.dumps(dict(sorted(unmapped_reasons.items())), ensure_ascii=False),
        "low_confidence_reason_counts": json.dumps(dict(sorted(low_confidence_reasons.items())), ensure_ascii=False),
    }


def write_report(
    config: Config,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    input_stats: dict[str, Any],
    samples: pd.DataFrame,
    fixation_summary: pd.DataFrame,
    run_stats: dict[str, Any],
    selected_qa: list[int],
    logger: CsvLogger,
    frame_sync_map: FrameSyncMap | None = None,
) -> None:
    output_dir = config.output_dir
    valid = samples[samples["valid"]]
    match_conf = pd.to_numeric(valid["match_confidence"], errors="coerce") if len(valid) else pd.Series(dtype=float)
    track_conf = pd.to_numeric(valid["track_confidence"], errors="coerce") if len(valid) else pd.Series(dtype=float)
    temporal_map_report = (
        "- temporal map: `frame_sync_map exact scene_frame lookup; "
        f"sha256={frame_sync_map.sha256}; rows={len(frame_sync_map.rows)}`"
        if frame_sync_map is not None
        else "- temporal map: `action_time = "
        f"{config.action_time_scale if config.action_time_scale is not None else 1.0} * scene_time + "
        f"{config.action_time_intercept_sec if config.action_time_intercept_sec is not None else config.action_time_offset_sec} sec`"
    )
    lines = [
        "# Gaze Transfer Processing Report",
        "",
        f"Generated: {utc_now()}",
        "",
        "## Input",
        "",
        f"- input directory: `{config.input_dir}`",
        f"- scene video: `{scene_meta.path.name}` ({scene_meta.width}x{scene_meta.height}, {scene_meta.fps:.6f} fps, {scene_meta.frame_count} frames, {scene_meta.duration_sec:.3f} s)",
        f"- action video: `{action_meta.path.name}` ({action_meta.width}x{action_meta.height}, {action_meta.fps:.6f} fps, {action_meta.frame_count} frames, {action_meta.duration_sec:.3f} s)",
        f"- gaze samples: {input_stats.get('gaze_rows', 0)}; fixation samples: {input_stats.get('fixation_rows', 0)}; valid fixation samples: {input_stats.get('valid_fixation_rows', 0)}",
        f"- fixation runs: {input_stats.get('fixation_runs', 0)}",
        f"- coordinate mode: `{input_stats.get('gaze_coord_mode', 'unknown')}`",
        "",
        "## Parameters",
        "",
        temporal_map_report,
        f"- analysis source ID: `{config.analysis_source_id}`",
        f"- selected fixation IDs: `{', '.join(str(x) for x in sorted(config.fixation_ids)) if config.fixation_ids else 'all'}`",
        f"- algorithm: `{mapping_algorithm_name(config.mapping_mode, config.mapping_phase)}`",
        f"- spatial mapping mode: `{config.mapping_mode}`",
        f"- mapping phase: `{config.mapping_phase}`; max fixation anchors: `{config.max_fixation_anchor_count}`; min anchor separation: `{config.min_anchor_separation_samples}` samples",
        f"- MAX_ANCHOR_CANDIDATES: `{config.max_anchor_candidates}`",
        f"- MAX_INTERNAL_REPAIR_GAP_SAMPLES: `{config.max_internal_repair_gap_samples}`; MAX_INTERNAL_REPAIR_GAP_MS: `{config.max_internal_repair_gap_ms}`",
        f"- MAX_FIXATION_SCENE_GAZE_JUMP_NORM: `{config.max_fixation_scene_gaze_jump_norm}`",
        f"- KEYFRAME_MIN_SHARPNESS: `{config.keyframe_min_sharpness}`; KEYFRAME_MAX_FRAME_DIFF: `{config.keyframe_max_frame_diff}`",
        f"- KEYFRAME_SHARPNESS_THRESHOLD_MODE: `{config.keyframe_sharpness_threshold_mode}`; percentile `{config.keyframe_sharpness_relative_percentile}`; sample frames `{config.keyframe_sharpness_sample_frames}`; floor `{config.keyframe_sharpness_floor}`",
        *_sharpness_calibration_report_lines(run_stats),
        f"- MAX_KEYFRAME_JUMP_PX: `{config.max_keyframe_jump_px}`; MAX_TRACK_STEP_PX: `{config.max_track_step_px}`",
        f"- HEAD_MOTION_MAX_SHIFT_PX: `{config.head_motion_max_shift_px}`; HEAD_MOTION_MAX_FLOW_P95_PX: `{config.head_motion_max_flow_p95_px}`; HEAD_MOTION_MAX_ROTATION_DEG: `{config.head_motion_max_rotation_deg}`",
        f"- HEAD_MOTION_MIN_INLIER_RATIO: `{config.head_motion_min_inlier_ratio}`; COTRACKER_MAX_FB_ERROR_PX: `{config.cotracker_max_fb_error_px}`",
        f"- MASt3R input size: `{config.mast3r_size}` (the released checkpoint is trained around 512 px inputs)",
        f"- MASt3R descriptor subsample: `{config.mast3r_subsample}`",
        f"- MASt3R correspondence search device: `{run_stats.get('mast3r_correspondence_device', config.mast3r_match_device)}`",
        f"- LOCAL_MATCH_RADIUS: `{config.local_match_radius}` normalized scene coordinates",
        f"- LOCAL_MATCH_K: `{config.local_match_k}`; MIN_LOCAL_MATCHES: `{config.min_local_matches}`",
        f"- MIN_MAST3R_CONF: `{config.min_mast3r_conf}` after `1 - exp(-raw_desc_conf)` normalization",
        f"- COTRACKER_MIN_CONF: `{config.cotracker_min_conf}`",
        (
            f"- FALLBACK_MAPPING_CONFIDENCE: `{config.fallback_mapping_confidence}`; legacy fallback candidates require user review"
            if config.mapping_mode == "legacy_anchor_tracking"
            else "- New mapping modes fail closed when a transform is unavailable; they do not fabricate fallback coordinates."
        ),
        "- Analytical action gaze preserves the per-sample trajectory; no fixation-wide median smoothing is applied.",
        f"- CoTracker required by mode: `{run_stats.get('cotracker_required_by_mode', False)}`; available: `{run_stats.get('cotracker_available', False)}`",
        f"- CoTracker mixed precision: `{config.cotracker_mixed_precision}`",
        f"- SAM 2 enabled: `{config.enable_sam2}` (not required for gaze transfer; no SAM 2 package/checkpoint was supplied)",
        "",
        "## Processing",
        "",
        f"- fixation frame-quality pairs scanned: {run_stats.get('fixation_quality_scans', 0)}; ranked anchor candidates considered: {run_stats.get('anchor_candidate_count', 0)}; candidate attempts: {run_stats.get('anchor_candidates_attempted', 0)}; retries: {run_stats.get('anchor_retries', 0)}",
        f"- anchor attempts: {run_stats.get('mast3r_keyframe_attempts', 0)}; valid anchors: {run_stats.get('mast3r_keyframe_successes', 0)}; low-confidence/failed attempts: {run_stats.get('mast3r_keyframe_failures', 0)}; quality rejections: {run_stats.get('anchor_quality_rejections', 0)}",
        f"- reciprocal correspondences per attempted pair: median {run_stats.get('correspondence_median', float('nan')):.1f}; min {run_stats.get('correspondence_min', float('nan')):.0f}; max {run_stats.get('correspondence_max', float('nan')):.0f}",
        f"- valid fixation transfers: {int(samples['valid'].sum())} / {len(samples)} ({float(samples['valid'].mean() * 100) if len(samples) else 0:.1f}%)",
        f"- low-confidence review candidates: {int(samples['manual_review_required'].sum()) if 'manual_review_required' in samples else 0}; evidence-backed samples: {int(samples['evidence_backed'].sum()) if 'evidence_backed' in samples else 0}",
        f"- fixation status counts: {run_stats.get('fixation_status_counts', {})}",
        f"- repaired samples: {run_stats.get('repair_samples', 0)}",
        f"- secondary-anchor candidates: {run_stats.get('secondary_anchor_candidates', 0)}; guarded low-frame-quality samples accepted: {run_stats.get('secondary_quality_overrides', 0)}",
        f"- local affine repair samples: {run_stats.get('affine_repair_samples', 0)}; local homography repair samples: {run_stats.get('homography_repair_samples', 0)}; outlier repairs: {run_stats.get('outlier_repair_samples', 0)}",
        f"- median match confidence among valid transfers: {float(match_conf.median()) if len(match_conf.dropna()) else float('nan'):.3f}",
        f"- median track confidence among valid transfers: {float(track_conf.median()) if len(track_conf.dropna()) else float('nan'):.3f}",
        f"- independent CoTracker fixation passes: {run_stats.get('cotracker_attempts', 0)}; successful bidirectional merges: {run_stats.get('cotracker_successes', 0)}; propagated samples: {run_stats.get('cotracker_propagated_samples', 0)}; rejected samples: {run_stats.get('cotracker_rejected_samples', 0)}",
        f"- sample-wise samples/pairs: {run_stats.get('samplewise_samples', 0)} / {run_stats.get('samplewise_pair_count', 0)}; MASt3R pair matches attempted/succeeded/failed: {run_stats.get('samplewise_match_attempts', 0)} / {run_stats.get('samplewise_match_successes', 0)} / {run_stats.get('samplewise_match_failures', 0)}; unavailable samples: {run_stats.get('samplewise_unmapped_samples', 0)}",
        f"- keyframe mode seeds/matches/reused/flow-reused/refreshes/fallbacks: {run_stats.get('keyframe_seed_successes', 0)} / {run_stats.get('keyframe_mast3r_match_attempts', 0)} / {run_stats.get('keyframe_reused_samples', 0)} / {run_stats.get('keyframe_flow_reuse_samples', 0)} / {run_stats.get('keyframe_refresh_attempts', 0)} / {run_stats.get('keyframe_budget_samplewise_fallbacks', 0)}; validations passed/failed: {run_stats.get('keyframe_validation_successes', 0)} / {run_stats.get('keyframe_validation_failures', 0)}; LK frame steps: {run_stats.get('keyframe_lk_frame_steps', 0)}",
        f"- MASt3R weight residency: {run_stats.get('mast3r_weight_residency', 'unknown')}; capacity decision: {run_stats.get('mast3r_residency_decision', {})}; resident OOM fallbacks: {run_stats.get('mast3r_resident_fallback_count', 0)}; periodic/pressure/end cleanup calls: {run_stats.get('mast3r_resident_cleanup_count', 0)} ({run_stats.get('mast3r_resident_cleanup_seconds', 0.0)} s)",
        f"- MASt3R CPU view prefetch queued/consumed/on-demand/discarded/cancelled/failed/cache-miss: {run_stats.get('mast3r_view_prefetch_queued', 0)} / {run_stats.get('mast3r_view_prefetch_consumed', 0)} / {run_stats.get('mast3r_view_prefetch_on_demand', 0)} / {run_stats.get('mast3r_view_prefetch_discarded', 0)} / {run_stats.get('mast3r_view_prefetch_cancelled', 0)} / {run_stats.get('mast3r_view_prefetch_failed', 0)} / {run_stats.get('mast3r_view_prefetch_cache_miss', 0)}; wait/preparation/discard-wait seconds: {run_stats.get('mast3r_view_prefetch_wait_seconds', 0.0)} / {run_stats.get('mast3r_view_prefetch_prepare_seconds', 0.0)} / {run_stats.get('mast3r_view_prefetch_discard_wait_seconds', 0.0)}",
        f"- cross-fixation seeds/reused samples/LK frame steps: {run_stats.get('cross_fixation_seed_successes', 0)} / {run_stats.get('cross_fixation_reused_samples', 0)} / {run_stats.get('cross_fixation_lk_frame_steps', 0)}; cache attempts / paired propagation attempts / rejections: {run_stats.get('cross_fixation_seed_attempts', 0)} / {run_stats.get('cross_fixation_propagation_attempts', 0)} / {run_stats.get('cross_fixation_seed_rejections', 0)}; rejection reasons: {run_stats.get('cross_fixation_rejection_counts', {})}",
        *(
            [
                f"- global keyframes / budget deferrals / failure refreshes / motion invalidations / adaptive min interval: {run_stats.get('global_keyframe_count', 0)} / {run_stats.get('global_keyframe_budget_deferrals', 0)} / {run_stats.get('global_keyframe_failure_refreshes', 0)} / {run_stats.get('global_keyframe_motion_invalidations', 0)} / {float(run_stats.get('global_keyframe_min_interval_sec', float('nan'))):.3f} s"
            ]
            if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r"
            else []
        ),
        f"- visual-control fits attempted/failed/updated: {run_stats.get('visual_control_fit_attempts', 0)} / {run_stats.get('visual_control_fit_failures', 0)} / {run_stats.get('visual_control_update_count', 0)}; refresh reasons: {run_stats.get('samplewise_refresh_reason_counts', {})}",
        f"- total wall seconds: {run_stats.get('run_wall_seconds', float('nan'))}; CUDA peak allocated/reserved bytes: {run_stats.get('gpu_peak_allocated_bytes', 'unavailable')} / {run_stats.get('gpu_peak_reserved_bytes', 'unavailable')}",
        "- Runtime admission, fallback, cleanup, and prefetch detail: `runtime_execution_metrics.json`",
        f"- QA fixation IDs: {', '.join(str(x) for x in selected_qa) if selected_qa else 'none'}",
        "",
        "## Pipeline",
        "",
        (
            "Scene gaze sample -> exact accepted paired frame -> MASt3R reciprocal correspondences cached only for that exact frame pair within the fixation -> independently fitted gaze-local transform for every real sample -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "samplewise_mast3r"
            else "Bounded prior-fixation MASt3R seed (origin age at most 1 second) -> paired-view adjacent LK with forward/backward, bounds and survival checks -> current gaze-local support and cross-view residual validation -> independent local fit per real sample -> exact-pair MASt3R refresh on any failed age, gap, flow, support or fit guard."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "Quality-ranked fixation-local MASt3R keyframe -> paired-view pyramidal LK with forward/backward and local cross-view checks -> independently fitted gaze-local transform per real sample -> bounded exact-pair MASt3R refresh on support, occlusion, geometry, residual or gaze-support failure -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "keyframe_mast3r"
            else "Scene gaze sample -> exact accepted paired frame -> gaze-local MASt3R visual controls -> bounded paired-view CoTracker -> guarded per-frame affine/homography update with MASt3R refresh on motion, support, visibility, geometry or error failures -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "visual_control_cotracker"
            else "Legacy fixation anchor -> bounded anchor-centred CoTracker and repair path; retained only for reproducibility."
        ),
        "",
        "## Interpretation and limitations",
        "",
        "- This is a validation run, not an inferential statistical analysis. The unit of analysis is the fixation/sample, and no independent action-camera gaze/object ground-truth label is supplied by the selected input lineage.",
        f"- The selected scene/action video assets are `{scene_meta.path.name}` and `{action_meta.path.name}`; the temporal-map source and exact frame-sync map identity are recorded above and in `mapping_provenance.json`.",
        "- No global homography, automatic synchronization, stereo calibration, 3-D reconstruction, semantic object classification, or unlimited interpolation was used.",
        (
            "- Legacy P2 local affine/homography repairs are bounded to one fixation and require support/QC guards."
            if config.mapping_mode == "legacy_anchor_tracking" and config.mapping_phase == "p2"
            else "- Sample-wise outputs use gaze-local transforms and retain per-sample status and transform lineage."
            if config.mapping_mode != "legacy_anchor_tracking"
            else "- Legacy P0 uses its bounded anchor-based mapping path."
        ),
        "- MASt3R descriptor confidence and CoTracker model confidence are model confidence-like screening signals, not calibrated probabilities. Direction-specific confidence, forward/backward disagreement, repair method and fixation status remain separate fields.",
        (
            "- New sample-wise modes do not invent fallback coordinates: if a local transform cannot produce an in-frame candidate, coordinates are unavailable and the failure reason is recorded. Finite but low-confidence candidates remain review-only and are rendered with a distinct review marker."
            if config.mapping_mode != "legacy_anchor_tracking"
            else "- Legacy mode retains its historical bounded low-confidence fallback for reproducibility."
        ),
        (
            "- Sample-wise MASt3R rematches each distinct exact scene/action frame pair within a fixation; it does not reuse a correspondence transform across different pairs."
            if config.mapping_mode == "samplewise_mast3r"
            else "- Cross-fixation mode retains the original MASt3R seed time and lineage across reuse; successful optical-flow updates do not reset the 1-second origin-age limit. A stale, unsupported, or poorly fitted state triggers exact-pair MASt3R."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "- Keyframe mode tries a bounded quality-ranked shortlist, then uses the earliest successful keyframe in that shortlist for sequential propagation. The ranking screens and bounds seed selection; it does not select a globally best future keyframe for every sample."
            if config.mapping_mode == "keyframe_mast3r"
            else "- Visual-control mode tries stable candidates in paired-view quality order and seeds from the highest-ranked candidate with sufficient gaze-local MASt3R controls, bounded by MAX_ANCHOR_CANDIDATES."
            if config.mapping_mode == "visual_control_cotracker"
            else "- Legacy anchor selection retains the historical bounded candidate ranking."
        ),
        (
            "- Visual-control updates remain gaze-local and refresh from per-sample MASt3R when support, motion, visibility, geometry, error or gaze-surface checks fail."
            if config.mapping_mode == "visual_control_cotracker"
            else "- Cross-fixation LK is bounded by the actual MASt3R seed time, the gap from the last accepted control state, and frame spans in both videos. Both streams are propagated one frame at a time and fail-closed when support, visibility, gaze-local fit, or cross-view residual checks fail."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "- Keyframe flow is checked locally in both views. Failed propagation triggers exact-pair MASt3R refresh; after the bounded refresh count, exact-pair matching continues so samples are not dropped to meet a runtime target. Low frame-quality samples remain review-only even when a candidate coordinate is finite."
            if config.mapping_mode == "keyframe_mast3r"
            else "- The visual-control refresh budget is bounded per fixation."
        ),
        "- Head motion is estimated from dominant RANSAC Lucas–Kanade scene-frame flow; it is a camera-motion proxy, not a direct IMU measurement.",
        "- The QA contact sheet and `qa/manual_review_template.csv` support manual review of whether each transferred point remains on the same semantic object.",
        "",
        "## Outputs",
        "",
        f"- full overlay videos: {'`scene_fixation_overlay.mp4` and `action_gaze_transfer.mp4` were rendered.' if config.render_videos else 'not rendered (`--no-render-videos`).'}",
        f"- QA/debug frames: {'fixation QA contact sheet and manual review template were generated.' if config.save_debug_frames else 'not generated (`--no-debug-frames`).'}",
        "- `gaze_transfer_results.csv`: sample-level transfer coordinates, independent direction fields, mapping source/status and repair provenance.",
        "- `fixation_summary.csv`: legacy-compatible fixation-level counts and medians.",
        f"- `fixation_mapping_summary.csv`: {config.mapping_phase.upper()} fixation completeness, anchor, direction, repair and dispersion report.",
        "- `mapping_provenance.json`: source ID, read-only input lineage, temporal map, model/backend and output snapshot.",
        "- `execution_timing.csv`: per-fixation totals and timed model/mapping stages, including process and thread IDs.",
        "- `qa/`: selected-fixation contact sheet, per-fixation debug frames, and manual review template when QA/debug output is enabled.",
        "- `logs/`: processing and error logs.",
        "",
        "## Package and runtime",
        "",
        f"- Python: `{sys.version.split()[0]}`; PyTorch: `{torch.__version__}`; OpenCV: `{cv2.__version__}`; device: `{run_stats.get('device', 'unknown')}`",
        f"- MASt3R revision: `{get_git_revision(config.input_dir.parent / 'github_package' / 'mast3r')}`",
        f"- CoTracker revision: `{get_git_revision(config.input_dir.parent / 'github_package' / 'co-tracker')}`",
        "",
        "## Notes",
        "",
        "Review `qa/fixation_qa_contact_sheet.jpg` and fill `qa/manual_review_template.csv` before making a claim about object-level transfer accuracy. In particular, a valid model correspondence is not by itself proof that the transferred point landed on the same semantic object.",
        "",
    ]
    timing_summary = run_stats.get("execution_timing_summary", {})
    lines.extend(
        [
            "## Execution timing baseline",
            "",
            "Durations are wall-clock seconds. Rows marked `event_kind=total` include nested stage timings, so do not sum them with their child stages. Process and thread IDs identify where each call ran.",
            "",
            "| stage | calls | total (s) | mean (s) | median (s) | p95 (s) | process IDs |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    if timing_summary:
        for stage, stats in sorted(timing_summary.items()):
            process_ids = ", ".join(str(value) for value in stats.get("process_ids", []))
            lines.append(
                f"| `{stage}` | {stats.get('count', 0)} | {stats.get('total_seconds', 0.0):.6f} | "
                f"{stats.get('mean_seconds', 0.0):.6f} | {stats.get('median_seconds', 0.0):.6f} | "
                f"{stats.get('p95_seconds', 0.0):.6f} | {process_ids} |"
            )
    else:
        lines.append("| timing data unavailable | 0 | 0 | 0 | 0 | 0 | |")
    (output_dir / "processing_report.md").write_text("\n".join(lines), encoding="utf-8")
    readme = "# Gaze transfer analysis outputs\n\nSee `processing_report.md` for parameters, limitations, execution timing summary and `execution_timing.csv` for per-call details. Raw source files were not modified.\n"
    (output_dir / "README_analysis.md").write_text(readme, encoding="utf-8")
    logger.log("report", "Wrote processing report and README", output_file=str(output_dir / "processing_report.md"))


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------


def select_device(requested: str) -> str:
    if requested != "auto":
        if requested == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("Requested CUDA but torch.cuda.is_available() is False")
        if requested == "mps" and not torch.backends.mps.is_available():
            raise RuntimeError("Requested MPS but torch.backends.mps.is_available() is False")
        return requested
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def base_result(row: pd.Series) -> dict[str, Any]:
    result = {
        "sample_id": int(row["sample_id"]),
        "timestamp": int(row["timestamp"]),
        # Preserve the accepted time projection in the root result table.
        # Downstream artifact publication must not reconstruct timestamps from
        # frame numbers (which would lose the source clock and drift).
        "scene_time_sec": safe_float(row.get("scene_time_sec")),
        "action_time_sec": safe_float(row.get("action_time_sec")),
        "event_timestamp": int(row["event_timestamp"]) if pd.notna(row.get("event_timestamp")) else None,
        "t_session_us": int(row["t_session_us"]) if pd.notna(row.get("t_session_us")) else None,
        "event_type": str(row["event_type"]),
        "event_id": str(row.get("event_id") or ""),
        "event_source_kind": str(row.get("event_source_kind") or ""),
        "event_source_id": str(row.get("event_source_id") or ""),
        "source_row_number": int(row["source_row_number"]) if pd.notna(row.get("source_row_number")) else None,
        "source_timestamp_ms": int(row["source_timestamp_ms"]) if pd.notna(row.get("source_timestamp_ms")) else None,
        "timestamp_occurrence": int(row["timestamp_occurrence"]) if pd.notna(row.get("timestamp_occurrence")) else None,
        "scene_frame": int(row["scene_frame"]),
        "action_frame": int(row["action_frame"]),
        "fixation_id": int(row["fixation_id"]),
        "scene_gaze_x": safe_float(row["gaze_x"]),
        "scene_gaze_y": safe_float(row["gaze_y"]),
        "action_gaze_x": float("nan"),
        "action_gaze_y": float("nan"),
        "action_gaze_x_raw": float("nan"),
        "action_gaze_y_raw": float("nan"),
        "transfer_source": "invalid",
        "mapping_source": "UNMAPPED",
        "mapping_status": "UNMAPPED",
        "mapping_reason": "",
        "confidence_level": "UNAVAILABLE",
        "mapping_confidence": float("nan"),
        "manual_review_required": False,
        "evidence_backed": False,
        "candidate_available": False,
        "analysis_source_id": "",
        "mapping_method": "invalid",
        "mapping_mode": "",
        "mapping_transform_id": "",
        "mapping_transform_source": "unavailable",
        "mapping_transform_model": "",
        "mapping_transform_refresh_reason": "",
        "mapping_transform_reused": False,
        "mapping_transform_support_count": 0,
        "mapping_transform_inlier_count": 0,
        "mapping_transform_inlier_ratio": float("nan"),
        "mapping_transform_residual_norm": float("nan"),
        "mapping_transform_held_out_residual_norm": float("nan"),
        "mapping_transform_track_step_px": float("nan"),
        "mapping_transform_track_direction": "",
        "mapping_transform_failure_reason": "",
        "match_confidence": float("nan"),
        "anchor_score": float("nan"),
        "anchor_candidate_count": 0,
        "selected_anchor_count": 0,
        "anchor_role": "none",
        "anchor_scene_frame": -1,
        "anchor_action_frame": -1,
        "anchor_quality_status": "none",
        "scene_sharpness": float("nan"),
        "action_sharpness": float("nan"),
        "scene_frame_diff": float("nan"),
        "action_frame_diff": float("nan"),
        "frame_quality_ok": False,
        "frame_quality_reason": "",
        "head_motion_feature_count": 0,
        "head_motion_inlier_ratio": float("nan"),
        "head_motion_flow_median_px": float("nan"),
        "head_motion_flow_p95_px": float("nan"),
        "head_motion_global_shift_px": float("nan"),
        "head_motion_rotation_deg": float("nan"),
        "head_motion_ok": False,
        "head_motion_reason": "",
        "track_confidence": float("nan"),
        "track_confidence_raw": float("nan"),
        "forward_track_confidence": float("nan"),
        "backward_track_confidence": float("nan"),
        "forward_action_gaze_x": float("nan"),
        "forward_action_gaze_y": float("nan"),
        "backward_action_gaze_x": float("nan"),
        "backward_action_gaze_y": float("nan"),
        "track_step_px": float("nan"),
        "forward_backward_error_px": float("nan"),
        "forward_backward_consistent": False,
        "tracking_quality": "not_run",
        "tracking_rejection_reason": "",
        "repair_method": "",
        "repair_reason": "",
        "gap_type": "",
        "gap_length_samples": 0,
        "outlier_repaired": False,
        "keyframe_jump_px": float("nan"),
        "keyframe_status": "none",
        "local_match_count": 0,
        "local_inlier_count": 0,
        "local_residual_norm": float("nan"),
        "nearest_match_distance": float("nan"),
        "local_match_radius_used": float("nan"),
        "anchor_id": -1,
        "gaze_valid": bool(row["gaze_valid"]),
        "valid": False,
    }
    return result


def _compat_transfer_source(mapping_source: str) -> str:
    if mapping_source.startswith("SAMPLEWISE_MAST3R"):
        return "mast3r"
    if mapping_source.startswith("VISUAL_CONTROL_COTRACKER"):
        return "cotracker"
    if mapping_source.startswith("FIXATION_MAST3R_DIRECT"):
        return "mast3r"
    if mapping_source.startswith("FIXATION_COTRACKER"):
        return "cotracker"
    if mapping_source.startswith("FIXATION_") and mapping_source.endswith("REPAIR"):
        return "repair"
    if mapping_source.startswith("FIXATION_FORCED_"):
        return "low_confidence_fallback"
    if mapping_source.startswith("FIXATION_FALLBACK_"):
        return "low_confidence_fallback"
    return "invalid"


def _is_low_confidence_mapping(mapping_source: str) -> bool:
    """Return whether a coordinate is available but requires user review."""
    return mapping_source.startswith((
        "FIXATION_FORCED_",
        "FIXATION_FALLBACK_",
        "SAMPLEWISE_MAST3R_LOW_CONFIDENCE",
        "VISUAL_CONTROL_COTRACKER_LOW_CONFIDENCE",
    ))


def _bounded_confidence(value: Any, fallback: float = 0.0) -> float:
    """Convert a model-like score into the explicit [0, 1] mapping field."""
    number = safe_float(value)
    if not math.isfinite(number):
        number = float(fallback)
    return float(np.clip(number, 0.0, 1.0))


def cotracker_required_for_mode(config: Config) -> bool:
    """Return whether the selected mapping mode can consume CoTracker."""
    mode = str(getattr(config, "mapping_mode", "legacy_anchor_tracking"))
    return bool(config.enable_cotracker and mode in {"legacy_anchor_tracking", "visual_control_cotracker"})


def validate_mapping_mode_config(config: Config) -> None:
    """Reject invalid mode combinations before loading models or videos."""
    allowed_modes = {
        "samplewise_mast3r",
        "keyframe_mast3r",
        "cross_fixation_keyframe_mast3r",
        "visual_control_cotracker",
        "legacy_anchor_tracking",
    }
    mode = str(config.mapping_mode)
    if mode not in allowed_modes:
        raise ValueError(f"mapping_mode must be one of {sorted(allowed_modes)}, got {mode!r}")
    if mode == "visual_control_cotracker" and not bool(config.enable_cotracker):
        raise ValueError(
            "visual_control_cotracker mode requires CoTracker; enable it or select samplewise_mast3r"
        )
    sharpness_mode = str(config.keyframe_sharpness_threshold_mode)
    if sharpness_mode not in {"relative", "absolute"}:
        raise ValueError(
            f"keyframe_sharpness_threshold_mode must be 'relative' or 'absolute', got {sharpness_mode!r}"
        )
    percentile = float(config.keyframe_sharpness_relative_percentile)
    if not (0.0 <= percentile <= 100.0):
        raise ValueError(f"keyframe_sharpness_relative_percentile must be in [0, 100], got {percentile!r}")


def mapping_algorithm_name(mapping_mode: str, mapping_phase: str) -> str:
    phase = str(mapping_phase)
    algorithms = {
        "samplewise_mast3r": f"fixation-samplewise-v1-{phase}",
        "keyframe_mast3r": f"fixation-keyframe-mast3r-v1-{phase}",
        "cross_fixation_keyframe_mast3r": f"fixation-cross-keyframe-mast3r-v1-{phase}",
        "visual_control_cotracker": f"fixation-samplewise-visual-control-cotracker-v1-{phase}",
        "legacy_anchor_tracking": f"fixation-centric-v2-{phase}",
    }
    try:
        return algorithms[str(mapping_mode)]
    except KeyError as exc:
        raise ValueError(f"Unsupported gaze mapping mode: {mapping_mode!r}") from exc


def _apply_candidate_quality(result: dict[str, Any], candidate: Optional[AnchorCandidate]) -> None:
    if candidate is None:
        return
    result.update(
        {
            "scene_sharpness": candidate.scene_quality.sharpness,
            "action_sharpness": candidate.action_quality.sharpness,
            "scene_frame_diff": candidate.scene_quality.frame_diff,
            "action_frame_diff": candidate.action_quality.frame_diff,
            "frame_quality_ok": bool(candidate.pair_quality_ok),
            "frame_quality_reason": candidate.reason,
            "head_motion_feature_count": candidate.head_motion.feature_count,
            "head_motion_inlier_ratio": candidate.head_motion.inlier_ratio,
            "head_motion_flow_median_px": candidate.head_motion.flow_median_px,
            "head_motion_flow_p95_px": candidate.head_motion.flow_p95_px,
            "head_motion_global_shift_px": candidate.head_motion.global_shift_px,
            "head_motion_rotation_deg": candidate.head_motion.rotation_deg,
            "head_motion_ok": bool(candidate.head_motion.valid),
            "head_motion_reason": candidate.head_motion.reason,
            "anchor_score": candidate.anchor_score,
        }
    )


def _track_secondary_anchor(
    ordered: pd.DataFrame,
    segment: FixationSegment,
    anchor: Anchor,
    scene_size: tuple[int, int],
    action_meta: VideoMeta,
    cotracker: CoTrackerRunner,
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


def _samplewise_transform_window(
    anchor_frame: int,
    fps: float,
    frame_count: int,
    window_sec: float,
) -> tuple[int, int]:
    """Return a bounded frame interval that contains one control keyframe."""
    span = max(2, int(round(max(float(fps), 1.0) * max(float(window_sec), 0.05))))
    span = min(span, max(int(frame_count), 2))
    start = max(0, min(int(anchor_frame) - span // 2, int(frame_count) - span))
    end = min(int(frame_count) - 1, start + span - 1)
    if anchor_frame < start or anchor_frame > end:
        start = max(0, min(int(anchor_frame), int(frame_count) - 2))
        end = min(int(frame_count) - 1, start + span - 1)
        start = max(0, end - span + 1)
    return int(start), int(end)


def _gaze_near_visual_controls(
    gaze_xy: np.ndarray,
    controls_xy: np.ndarray,
    scene_size: tuple[int, int],
    radius_norm: float,
) -> bool:
    gaze = np.asarray(gaze_xy, dtype=np.float32).reshape(2)
    controls = np.asarray(controls_xy, dtype=np.float32).reshape(-1, 2)
    if not np.isfinite(gaze).all() or not np.isfinite(controls).all() or len(controls) < 4:
        return False
    scale = np.asarray(scene_size, dtype=np.float32).reshape(2)
    distances = np.linalg.norm(controls / scale - gaze[None, :] / scale, axis=1)
    return bool(np.isfinite(distances).any() and float(np.nanmin(distances)) <= max(float(radius_norm), 0.0))


def _gaze_within_visual_control_hull(
    gaze_xy: np.ndarray,
    controls_xy: np.ndarray,
) -> bool:
    """Require a finite gaze inside the 2-D hull of at least four controls."""
    gaze = np.asarray(gaze_xy, dtype=np.float32).reshape(2)
    controls = np.asarray(controls_xy, dtype=np.float32).reshape(-1, 2)
    if not np.isfinite(gaze).all() or not np.isfinite(controls).all() or len(controls) < 4:
        return False
    unique_controls = np.unique(controls, axis=0)
    if len(unique_controls) < 4:
        return False
    centered = unique_controls.astype(np.float64) - unique_controls.mean(axis=0, dtype=np.float64)
    if int(np.linalg.matrix_rank(centered, tol=1e-3)) < 2:
        return False
    contour = cv2.convexHull(unique_controls.reshape(-1, 1, 2))
    if len(contour) < 3 or float(cv2.contourArea(contour)) <= 1e-3:
        return False
    return bool(
        cv2.pointPolygonTest(
            contour,
            (float(gaze[0]), float(gaze[1])),
            False,
        ) >= 0
    )


def _sample_time_seconds(row: pd.Series) -> float:
    """Read the canonical scene time, with the pipeline's raw-ms fallback."""
    scene_time = safe_float(row.get("scene_time_sec"))
    if math.isfinite(scene_time):
        return float(scene_time)
    timestamp = safe_float(row.get("timestamp"))
    return float(timestamp / 1000.0) if math.isfinite(timestamp) else float("nan")


def _track_keyframe_view_controls(
    video_path: Path,
    start_frame: int,
    end_frame: int,
    points_xy: np.ndarray,
    valid_mask: np.ndarray,
    frame_meta: VideoMeta,
    config: Config,
    frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
    frame_readers: Optional[dict[str, VideoFrameReader]],
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    """Propagate paired controls in one view with checked, adjacent-frame LK.

    This is intentionally a cheap verifier/propagator for a small set of
    MASt3R-selected points. It never tracks gaze itself. Each adjacent step is
    checked by tracking forward and back, bounds, point survival, and motion.
    """
    points = np.asarray(points_xy, dtype=np.float32).reshape(-1, 2).copy()
    valid = np.asarray(valid_mask, dtype=bool).reshape(-1).copy()
    metrics: dict[str, Any] = {
        "steps": 0,
        "valid_count": int(valid.sum()),
        "max_fb_error_px": 0.0,
        "max_step_px": 0.0,
        "reason": "stable",
    }
    start_frame = int(start_frame)
    end_frame = int(end_frame)
    if start_frame == end_frame:
        return points, valid, metrics
    direction = 1 if end_frame > start_frame else -1
    current_index = start_frame
    current_image = _cached_frame(video_path, current_index, frame_cache, frame_readers)
    minimum = max(4, int(config.keyframe_min_control_points))
    if current_image is None:
        metrics["reason"] = "frame_unreadable"
        return points, np.zeros_like(valid), metrics
    current_gray = cv2.cvtColor(current_image, cv2.COLOR_BGR2GRAY) if current_image.ndim == 3 else current_image
    original_height, original_width = current_gray.shape[:2]
    scale = min(1.0, max(float(config.keyframe_flow_max_side), 32.0) / max(original_width, original_height, 1))
    if scale < 1.0:
        current_gray = cv2.resize(
            current_gray,
            (max(1, int(round(original_width * scale))), max(1, int(round(original_height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    frame_wh = np.asarray([frame_meta.width, frame_meta.height], dtype=np.float32)
    if int(valid.sum()) < minimum:
        metrics["reason"] = "poor_support"
        return points, np.zeros_like(valid), metrics

    while current_index != end_frame:
        next_index = current_index + direction
        next_image = _cached_frame(video_path, next_index, frame_cache, frame_readers)
        if next_image is None:
            metrics["reason"] = "frame_unreadable"
            return points, np.zeros_like(valid), metrics
        next_gray = cv2.cvtColor(next_image, cv2.COLOR_BGR2GRAY) if next_image.ndim == 3 else next_image
        if next_gray.shape[:2] != (original_height, original_width):
            metrics["reason"] = "frame_geometry_changed"
            return points, np.zeros_like(valid), metrics
        if scale < 1.0:
            next_gray = cv2.resize(
                next_gray,
                (max(1, int(round(original_width * scale))), max(1, int(round(original_height * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        active = np.flatnonzero(valid)
        if len(active) < minimum:
            metrics["reason"] = "poor_support"
            return points, np.zeros_like(valid), metrics
        source = (points[active] * scale).reshape(-1, 1, 2)
        try:
            forward, forward_status, _ = cv2.calcOpticalFlowPyrLK(
                current_gray,
                next_gray,
                source,
                None,
                winSize=(21, 21),
                maxLevel=3,
                criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
                minEigThreshold=1e-4,
            )
            if forward is None or forward_status is None:
                raise ValueError("forward LK did not return points")
            backward, backward_status, _ = cv2.calcOpticalFlowPyrLK(
                next_gray,
                current_gray,
                forward,
                None,
                winSize=(21, 21),
                maxLevel=3,
                criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
                minEigThreshold=1e-4,
            )
            if backward is None or backward_status is None:
                raise ValueError("backward LK did not return points")
        except Exception as exc:
            metrics["reason"] = f"lk_error:{type(exc).__name__}"
            return points, np.zeros_like(valid), metrics

        next_points = np.asarray(forward, dtype=np.float32).reshape(-1, 2) / scale
        returned_points = np.asarray(backward, dtype=np.float32).reshape(-1, 2) / scale
        forward_ok = np.asarray(forward_status, dtype=bool).reshape(-1)
        backward_ok = np.asarray(backward_status, dtype=bool).reshape(-1)
        fb_error = np.linalg.norm(returned_points - points[active], axis=1)
        step_px = np.linalg.norm(next_points - points[active], axis=1)
        bounds_ok = (
            (next_points[:, 0] >= 0)
            & (next_points[:, 0] < frame_wh[0])
            & (next_points[:, 1] >= 0)
            & (next_points[:, 1] < frame_wh[1])
        )
        step_ok = np.isfinite(step_px) & (step_px <= max(float(config.keyframe_max_flow_step_px), 0.0))
        fb_ok = np.isfinite(fb_error) & (fb_error <= max(float(config.keyframe_max_flow_fb_error_px), 0.0))
        survived = forward_ok & backward_ok & bounds_ok & step_ok & fb_ok & np.isfinite(next_points).all(axis=1)
        updated = np.full_like(points, np.nan, dtype=np.float32)
        updated_valid = np.zeros_like(valid)
        if survived.any():
            surviving_indices = active[survived]
            updated[surviving_indices] = next_points[survived]
            updated_valid[surviving_indices] = True
        metrics["steps"] = int(metrics["steps"]) + 1
        metrics["valid_count"] = int(updated_valid.sum())
        metrics["max_fb_error_px"] = max(
            float(metrics["max_fb_error_px"]),
            float(np.max(fb_error[survived])) if survived.any() else 0.0,
        )
        metrics["max_step_px"] = max(
            float(metrics["max_step_px"]),
            float(np.max(step_px[survived])) if survived.any() else 0.0,
        )
        if int(updated_valid.sum()) < minimum:
            metrics["reason"] = "occlusion_or_poor_support"
            return updated, updated_valid, metrics
        points, valid = updated, updated_valid
        current_index = next_index
        current_gray = next_gray

    return points, valid, metrics


def _correspondences_from_keyframe_controls(
    template: CorrespondenceSet,
    scene_xy: np.ndarray,
    action_xy: np.ndarray,
    confidence: np.ndarray,
) -> CorrespondenceSet:
    """Build the per-frame correspondence view consumed by local gaze fitting."""
    scene = np.asarray(scene_xy, dtype=np.float32).reshape(-1, 2)
    action = np.asarray(action_xy, dtype=np.float32).reshape(-1, 2)
    conf = np.asarray(confidence, dtype=np.float32).reshape(-1)
    scene_wh = np.asarray(
        [template.scene_transform.original_width, template.scene_transform.original_height],
        dtype=np.float32,
    )
    action_wh = np.asarray(
        [template.action_transform.original_width, template.action_transform.original_height],
        dtype=np.float32,
    )
    return CorrespondenceSet(
        scene_xy=scene,
        action_xy=action,
        scene_uv=scene / scene_wh,
        action_uv=action / action_wh,
        confidence_raw=conf.copy(),
        confidence_norm=conf.copy(),
        scene_transform=template.scene_transform,
        action_transform=template.action_transform,
    )


def _nearest_cached_correspondence_pair(
    match_cache: dict[tuple[int, int], tuple[Optional[CorrespondenceSet], str]],
    pair: tuple[int, int],
) -> Optional[tuple[int, int]]:
    """Return the cached successful exact pair closest in scene frame to ``pair``."""
    best: Optional[tuple[int, int]] = None
    best_distance = None
    for cached_pair, (cached_corr, _reason) in match_cache.items():
        if cached_corr is None or not len(cached_corr.scene_xy):
            continue
        distance = abs(int(cached_pair[0]) - int(pair[0])) + abs(int(cached_pair[1]) - int(pair[1]))
        if best_distance is None or distance < best_distance:
            best, best_distance = cached_pair, distance
    return best


def _bump_stat(run_stats: dict[str, Any], key: str, amount: int = 1) -> None:
    """Increment an integer run-level counter, creating it on first use."""
    run_stats[key] = int(run_stats.get(key, 0)) + int(amount)


class GlobalKeyframeBank:
    """Run-level, video-time keyframe bank for ``cross_fixation_keyframe_mast3r``.

    Keyframes are MASt3R correspondence sets refreshed by video time rather
    than by fixation. Between keyframes a spatially spread subset of control
    points is carried to the sample's frame pair with one direct,
    forward-backward checked pyramidal LK jump per view. A token bucket caps
    MASt3R calls; its refill interval adapts to the measured cost of a call
    and to the overhead observed per second of video, so total wall time
    tracks the target real-time factor on slower hardware.
    """

    KEYFRAME_HISTORY = 8
    TRACK_CACHE_LIMIT = 64
    GRAY_CACHE_LIMIT = 16
    GRID_COLUMNS = 20
    GRID_ROWS = 15
    EMA_ALPHA = 0.3
    TRACK_HOP_FRAMES = 2

    def __init__(self, config: Config) -> None:
        floor = max(float(config.global_keyframe_min_interval_floor_sec), 1e-3)
        self.floor_sec = floor
        self.ceil_sec = max(float(config.global_keyframe_min_interval_ceil_sec), floor)
        self.adaptive = bool(config.global_keyframe_adaptive)
        self.target_factor = float(config.global_keyframe_target_realtime_factor)
        self.interval_sec = float(config.global_keyframe_interval_sec)
        self.burst = max(float(config.global_keyframe_budget_burst), 1.0)
        self.track_points = max(int(config.global_keyframe_track_points), 4)
        self.token_count = self.burst
        self.last_token_time: Optional[float] = None
        self.invalid_before_time = -math.inf
        initial = max(floor, 0.5) if self.adaptive else floor
        self.min_interval_sec = min(initial, self.ceil_sec)
        self.overhead_per_video_sec = 0.0
        self.mast3r_call_seconds_ema: Optional[float] = None
        self.mast3r_wall_total = 0.0
        self.wall_started: Optional[float] = None
        self.video_started: Optional[float] = None
        self.keyframes: list[dict[str, Any]] = []
        self.track_cache: dict[tuple[int, int, int], tuple[Any, ...]] = {}
        self.gray_cache: dict[tuple[str, int], tuple[Optional[np.ndarray], float]] = {}
        self.last_tracked: dict[tuple[int, str], tuple[int, np.ndarray, Optional[np.ndarray], float]] = {}
        self.next_id = 1
        self.run_stats: dict[str, Any] = {}

    # Token bucket and adaptive rate -------------------------------------
    def observe(self, video_time_sec: float) -> None:
        """Advance the video clock and refill the MASt3R token bucket."""
        time_sec = float(video_time_sec)
        if not math.isfinite(time_sec):
            return
        if self.wall_started is None:
            self.wall_started = time.perf_counter()
            self.video_started = time_sec
        if self.last_token_time is None:
            self.last_token_time = time_sec
            return
        if time_sec > self.last_token_time:
            elapsed = time_sec - self.last_token_time
            self.token_count = min(self.burst, self.token_count + elapsed / self.min_interval_sec)
            self.last_token_time = time_sec

    def can_spend(self) -> bool:
        """Return True when at least one whole MASt3R call is budgeted."""
        return self.token_count >= 1.0

    def spend(self) -> None:
        """Consume one MASt3R token."""
        self.token_count = max(0.0, self.token_count - 1.0)

    def record_mast3r_call(self, seconds: float, video_time_sec: float) -> None:
        """Record one MASt3R call and, when adaptive, recompute the refill interval.

        The allowed MASt3R share of each video second is the target real-time
        factor minus the non-MASt3R overhead observed so far per video second.
        The refill interval is the call-cost EMA divided by that share, clamped
        to the configured floor and ceiling.
        """
        cost = float(seconds)
        cost = max(0.0, cost) if math.isfinite(cost) else 0.0
        if self.mast3r_call_seconds_ema is None:
            ema = cost
        else:
            ema = self.EMA_ALPHA * cost + (1.0 - self.EMA_ALPHA) * self.mast3r_call_seconds_ema
        self.mast3r_call_seconds_ema = ema
        self.mast3r_wall_total += cost
        time_sec = float(video_time_sec)
        if (
            self.adaptive
            and self.wall_started is not None
            and self.video_started is not None
            and math.isfinite(time_sec)
        ):
            elapsed_video = max(time_sec - self.video_started, 1.0)
            wall_elapsed = time.perf_counter() - self.wall_started
            self.overhead_per_video_sec = max(0.0, (wall_elapsed - self.mast3r_wall_total) / elapsed_video)
            allowed = max(self.target_factor - self.overhead_per_video_sec, 0.05)
            self.min_interval_sec = min(max(ema / allowed, self.floor_sec), self.ceil_sec)
        self.run_stats["global_keyframe_min_interval_sec"] = float(self.min_interval_sec)
        self.run_stats["global_keyframe_mast3r_sec_ema"] = float(ema)
        self.run_stats["global_keyframe_overhead_per_video_sec"] = float(self.overhead_per_video_sec)

    def refresh_interval_sec(self) -> float:
        """Preferred maximum keyframe age before a refresh is requested."""
        return max(self.interval_sec, self.min_interval_sec)

    # Keyframe selection --------------------------------------------------
    def invalidate_before(self, video_time_sec: float) -> None:
        """Hide keyframes older than ``video_time_sec`` after large head motion."""
        time_sec = float(video_time_sec)
        if math.isfinite(time_sec):
            self.invalid_before_time = max(self.invalid_before_time, time_sec)

    def best_keyframe(self, video_time_sec: float) -> Optional[dict[str, Any]]:
        """Return the latest valid keyframe at or before ``video_time_sec``."""
        time_sec = float(video_time_sec)
        best: Optional[dict[str, Any]] = None
        for keyframe in self.keyframes:
            key_time = float(keyframe["time_sec"])
            if self.invalid_before_time <= key_time <= time_sec + 1e-6:
                if best is None or key_time >= float(best["time_sec"]):
                    best = keyframe
        return best

    def _spread_subset(
        self,
        indices: np.ndarray,
        scene_xy: np.ndarray,
        confidence: np.ndarray,
        scene_transform: ImageTransform,
    ) -> np.ndarray:
        """Keep the most confident point per scene grid cell, capped at track_points."""
        if len(indices) == 0:
            return indices
        width = max(float(scene_transform.original_width), 1.0)
        height = max(float(scene_transform.original_height), 1.0)
        columns = np.clip(
            np.floor(scene_xy[indices, 0] / width * self.GRID_COLUMNS).astype(np.int64), 0, self.GRID_COLUMNS - 1
        )
        rows = np.clip(
            np.floor(scene_xy[indices, 1] / height * self.GRID_ROWS).astype(np.int64), 0, self.GRID_ROWS - 1
        )
        cells = rows * self.GRID_COLUMNS + columns
        order = np.lexsort((-confidence[indices], cells))
        sorted_cells = cells[order]
        first = np.ones(len(order), dtype=bool)
        first[1:] = sorted_cells[1:] != sorted_cells[:-1]
        chosen = indices[order[first]]
        if len(chosen) > self.track_points:
            ranked = np.argsort(-confidence[chosen], kind="stable")[: self.track_points]
            chosen = chosen[ranked]
        return chosen

    def add_keyframe(
        self,
        pair: tuple[int, int],
        time_sec: float,
        corr: CorrespondenceSet,
        fixation_id: int,
        sample_id: int,
        source_grays: Optional[dict[str, tuple[Optional[np.ndarray], float]]] = None,
    ) -> dict[str, Any]:
        """Store a MASt3R result as a keyframe with a spatially spread tracked subset."""
        scene_xy = np.asarray(corr.scene_xy, dtype=np.float32).reshape(-1, 2)
        action_xy = np.asarray(corr.action_xy, dtype=np.float32).reshape(-1, 2)
        confidence = np.asarray(corr.confidence_norm, dtype=np.float32).reshape(-1)
        count = min(len(scene_xy), len(action_xy), len(confidence))
        scene_xy, action_xy, confidence = scene_xy[:count], action_xy[:count], confidence[:count]
        finite = np.isfinite(scene_xy).all(axis=1) & np.isfinite(action_xy).all(axis=1) & np.isfinite(confidence)
        chosen = self._spread_subset(np.flatnonzero(finite), scene_xy, confidence, corr.scene_transform)
        keyframe = {
            "id": int(self.next_id),
            "pair": (int(pair[0]), int(pair[1])),
            "time_sec": float(time_sec),
            "fixation_id": int(fixation_id),
            "sample_id": int(sample_id),
            "corr": corr,
            "scene_xy": scene_xy[chosen].copy(),
            "action_xy": action_xy[chosen].copy(),
            "confidence": confidence[chosen].copy(),
            "source_gray": dict(source_grays or {}),
        }
        self.next_id += 1
        self.keyframes.append(keyframe)
        if len(self.keyframes) > self.KEYFRAME_HISTORY:
            dropped_ids = {int(item["id"]) for item in self.keyframes[: -self.KEYFRAME_HISTORY]}
            del self.keyframes[: -self.KEYFRAME_HISTORY]
            for key in [key for key in self.last_tracked if key[0] in dropped_ids]:
                del self.last_tracked[key]
            for key in [key for key in self.track_cache if key[0] in dropped_ids]:
                del self.track_cache[key]
        _bump_stat(self.run_stats, "global_keyframe_count")
        return keyframe

    def cached_track(self, key: tuple[int, int, int]) -> Optional[tuple[Any, ...]]:
        """Return tracked controls for (keyframe id, scene frame, action frame)."""
        return self.track_cache.get(key)

    def store_track(self, key: tuple[int, int, int], value: tuple[Any, ...]) -> None:
        """Store tracked controls, keeping at most TRACK_CACHE_LIMIT entries."""
        if key not in self.track_cache and len(self.track_cache) >= self.TRACK_CACHE_LIMIT:
            self.track_cache.pop(next(iter(self.track_cache)))
        self.track_cache[key] = value

    # Frame access and tracking -------------------------------------------
    def gray(
        self,
        path: Path,
        frame_index: int,
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
        frame_readers: Optional[dict[str, VideoFrameReader]],
        max_side: int,
    ) -> tuple[Optional[np.ndarray], float]:
        """Return a cached, downscaled grayscale frame and its scale factor."""
        key = (str(path), int(frame_index))
        if key in self.gray_cache:
            return self.gray_cache[key]
        image = _cached_frame(Path(path), int(frame_index), frame_cache, frame_readers)
        value: tuple[Optional[np.ndarray], float]
        if image is None:
            value = (None, 1.0)
        else:
            gray_image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
            height, width = gray_image.shape[:2]
            scale = min(1.0, max(float(max_side), 32.0) / max(width, height, 1))
            if scale < 1.0:
                gray_image = cv2.resize(
                    gray_image,
                    (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
                    interpolation=cv2.INTER_AREA,
                )
            value = (gray_image, scale)
        if len(self.gray_cache) >= self.GRAY_CACHE_LIMIT:
            self.gray_cache.pop(next(iter(self.gray_cache)))
        self.gray_cache[key] = value
        return value

    def _source_gray(
        self,
        keyframe: dict[str, Any],
        path: Path,
        frame_index: int,
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
        frame_readers: Optional[dict[str, VideoFrameReader]],
        max_side: int,
    ) -> tuple[Optional[np.ndarray], float]:
        """Keyframe grayscale images are kept with the keyframe so eviction never re-reads them."""
        stored = keyframe.get("source_gray", {}).get(str(path))
        if stored is not None and stored[0] is not None:
            return stored
        return self.gray(path, frame_index, frame_cache, frame_readers, max_side)

    def track(
        self,
        kf: dict[str, Any],
        path: Path,
        from_frame: int,
        to_frame: int,
        points: np.ndarray,
        meta: VideoMeta,
        config: Config,
        frame_cache: dict[tuple[str, int], Optional[np.ndarray]],
        frame_readers: Optional[dict[str, VideoFrameReader]],
    ) -> tuple[np.ndarray, np.ndarray]:
        """Carry keyframe points in one view from ``from_frame`` to ``to_frame``.

        The keyframe's points are propagated in short LK hops of at most
        TRACK_HOP_FRAMES frames. Each hop is checked by a backward pass, the
        bounds, and a maximum displacement. A point that fails a hop is lost for
        this keyframe and view and is never re-seeded from an older position.
        The tracked state of the last call is kept, so the next call for the
        same keyframe and view continues from it; the keyframe points are used
        only when no state exists yet.

        A single jump across several frames was tried first. During fast head
        turns it converged to wrong texture that still passed the checks, with
        errors above 100 px, so long jumps are split into hops.
        """
        pts = np.asarray(points, dtype=np.float32).reshape(-1, 2).copy()
        from_frame = int(from_frame)
        to_frame = int(to_frame)
        if from_frame == to_frame:
            return pts, np.isfinite(pts).all(axis=1)
        _bump_stat(self.run_stats, "global_keyframe_lk_tracks")
        minimum = max(4, int(config.keyframe_min_control_points))
        max_side = int(config.keyframe_flow_max_side)
        max_step_px = max(float(config.keyframe_max_flow_step_px), 0.0)
        max_fb_px = max(float(config.keyframe_max_flow_fb_error_px), 0.0)
        max_level = max(0, int(config.global_keyframe_lk_max_level))
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01)
        key = (int(kf["id"]), str(path))
        state = self.last_tracked.get(key)
        if state is not None and state[0] <= to_frame:
            current, positions, cur_gray, cur_scale = int(state[0]), state[1].copy(), state[2], float(state[3])
        else:
            current, positions = from_frame, pts.copy()
            cur_gray, cur_scale = self._source_gray(kf, path, from_frame, frame_cache, frame_readers, max_side)
            cur_scale = float(cur_scale)
        if cur_gray is None or current > to_frame:
            _bump_stat(self.run_stats, "global_keyframe_lk_failures")
            return np.full_like(pts, np.nan, dtype=np.float32), np.zeros(len(pts), dtype=bool)
        valid = np.isfinite(positions).all(axis=1)
        while current < to_frame:
            if int(valid.sum()) < minimum:
                break
            nxt = min(to_frame, current + max(1, int(self.TRACK_HOP_FRAMES)))
            nxt_gray, nxt_scale = self.gray(path, nxt, frame_cache, frame_readers, max_side)
            if nxt_gray is None or nxt_gray.shape != cur_gray.shape or float(nxt_scale) != cur_scale:
                _bump_stat(self.run_stats, "global_keyframe_lk_failures")
                valid[:] = False
                positions[:] = np.nan
                break
            idx = np.flatnonzero(valid)
            source = (positions[idx] * cur_scale).reshape(-1, 1, 2).astype(np.float32)
            try:
                forward, forward_status, _ = cv2.calcOpticalFlowPyrLK(
                    cur_gray, nxt_gray, source, None,
                    winSize=(21, 21), maxLevel=max_level, criteria=criteria, minEigThreshold=1e-4,
                )
                if forward is None or forward_status is None:
                    raise ValueError("forward LK did not return points")
                backward, backward_status, _ = cv2.calcOpticalFlowPyrLK(
                    nxt_gray, cur_gray, forward, None,
                    winSize=(21, 21), maxLevel=max_level, criteria=criteria, minEigThreshold=1e-4,
                )
                if backward is None or backward_status is None:
                    raise ValueError("backward LK did not return points")
            except cv2.error:
                _bump_stat(self.run_stats, "global_keyframe_lk_failures")
                valid[:] = False
                positions[:] = np.nan
                break
            next_xy = np.asarray(forward, dtype=np.float32).reshape(-1, 2) / cur_scale
            back_xy = np.asarray(backward, dtype=np.float32).reshape(-1, 2) / cur_scale
            origin_xy = positions[idx]
            fb_error = np.linalg.norm(back_xy - origin_xy, axis=1)
            step_px = np.linalg.norm(next_xy - origin_xy, axis=1)
            in_bounds = (
                (next_xy[:, 0] >= 0)
                & (next_xy[:, 0] < float(meta.width))
                & (next_xy[:, 1] >= 0)
                & (next_xy[:, 1] < float(meta.height))
            )
            survived = (
                np.asarray(forward_status, dtype=bool).reshape(-1)
                & np.asarray(backward_status, dtype=bool).reshape(-1)
                & in_bounds
                & np.isfinite(next_xy).all(axis=1)
                & np.isfinite(fb_error)
                & (fb_error <= max_fb_px)
                & np.isfinite(step_px)
                & (step_px <= max_step_px)
            )
            updated = np.full_like(positions, np.nan, dtype=np.float32)
            updated_valid = np.zeros_like(valid)
            updated[idx[survived]] = next_xy[survived]
            updated_valid[idx[survived]] = True
            positions, valid = updated, updated_valid
            cur_gray, cur_scale, current = nxt_gray, float(nxt_scale), nxt
        if current != to_frame:
            # The hop chain stopped early, so these positions are not at to_frame.
            valid[:] = False
            positions[:] = np.nan
        self.last_tracked[key] = (current, positions.copy(), cur_gray, cur_scale)
        if int(valid.sum()) < minimum:
            _bump_stat(self.run_stats, "global_keyframe_lk_failures")
        return positions.astype(np.float32), valid


def _global_keyframe_bank(
    cross_fixation_cache: list[Any],
    config: Config,
    run_stats: Optional[dict[str, Any]] = None,
) -> GlobalKeyframeBank:
    """Return the run-level bank stored in the shared cross-fixation list."""
    bank = next((item for item in cross_fixation_cache if isinstance(item, GlobalKeyframeBank)), None)
    if bank is None:
        bank = GlobalKeyframeBank(config)
        cross_fixation_cache.append(bank)
    if run_stats is not None:
        bank.run_stats = run_stats
    return bank


def _global_keyframe_motion_trigger(
    candidate: AnchorCandidate,
    config: Config,
    imu_intervals: Optional[list[tuple[float, float, float]]],
    time_sec: float,
) -> bool:
    """Return True when this sample's frame motion or IMU interval demands a fresh keyframe."""
    motion = getattr(candidate, "head_motion", None)
    if motion is not None:
        shift = safe_float(getattr(motion, "global_shift_px", float("nan")))
        rotation = safe_float(getattr(motion, "rotation_deg", float("nan")))
        flow_p95 = safe_float(getattr(motion, "flow_p95_px", float("nan")))
        if math.isfinite(shift) and shift > float(config.cross_fixation_large_motion_shift_px):
            return True
        if math.isfinite(rotation) and abs(rotation) > float(config.cross_fixation_large_motion_rotation_deg):
            return True
        if math.isfinite(flow_p95) and flow_p95 > float(config.cross_fixation_large_motion_flow_p95_px):
            return True
    return any(float(start) <= time_sec <= float(end) for start, end, _peak in (imu_intervals or []))


def _global_keyframe_postfixation_snapshot(
    fixation_id: int,
    source: Optional[dict[str, Any]],
    ordered: pd.DataFrame,
) -> Optional[dict[str, Any]]:
    """Export the last mapped sample's paired controls for the post-fixation stage.

    Same schema as the keyframe_mast3r export: the controls were already
    accepted by the fixation mapper and are copied, not refit.
    """
    if source is None:
        return None
    scene_controls, action_controls, confidence = (
        np.asarray(item, dtype=np.float64) for item in source["controls"]
    )
    scene_controls = scene_controls.reshape(-1, 2)
    action_controls = action_controls.reshape(-1, 2)
    confidence = confidence.reshape(-1)
    finite = (
        np.isfinite(scene_controls).all(axis=1)
        & np.isfinite(action_controls).all(axis=1)
        & np.isfinite(confidence)
    )
    if int(finite.sum()) < 4:
        return None
    end_time = float("nan")
    if len(ordered):
        end_time = _sample_time_seconds(ordered.iloc[-1])
    source_time = float(source.get("time_sec", float("nan")))
    pair = tuple(int(value) for value in source["pair"])
    return {
        "schema_version": 1,
        "fixation_id": int(fixation_id),
        "source_sample_id": int(source["sample_id"]),
        "source_scene_frame": pair[0],
        "source_action_frame": pair[1],
        "source_time_sec": source_time,
        "fixation_last_sample_time_sec": end_time,
        "sample_tail_age_sec": max(0.0, end_time - source_time)
        if math.isfinite(end_time) and math.isfinite(source_time)
        else None,
        "control_state_transform_id": str(source.get("transform_id") or ""),
        "seed_sample_id": int(source.get("seed_sample_id", -1)),
        "scene_xy": scene_controls[finite].tolist(),
        "action_xy": action_controls[finite].tolist(),
        "confidence": confidence[finite].tolist(),
        "control_count": int(finite.sum()),
        "source_mapping_status": str(source.get("mapping_status") or ""),
        "source_mapper": "global_keyframe_bank",
    }


def map_fixation_global_keyframe(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: Mast3RMatcher,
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


def map_fixation_keyframe_mast3r(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: Mast3RMatcher,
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


def map_fixation_samplewise(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: Mast3RMatcher,
    cotracker: CoTrackerRunner,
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


def map_fixation_v2(
    fixation_id: int,
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    mast3r: Mast3RMatcher,
    cotracker: CoTrackerRunner,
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


# Modes whose fixation mapper exports paired control snapshots, so the
# separate post-fixation stage can give saccade/unknown samples coordinates.
POSTFIXATION_CONTROL_EXPORT_MODES = frozenset({"keyframe_mast3r", "cross_fixation_keyframe_mast3r"})


def run_pipeline(config: Config) -> int:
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
    mast3r: Optional[Mast3RMatcher] = None
    cotracker: Optional[CoTrackerRunner] = None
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

        device = select_device(config.device)
        run_stats["device"] = device
        run_stats["cotracker_required_by_mode"] = bool(cotracker_required_for_mode(config))
        logger.log("runtime", "Selected inference device", device=device)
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

        mast3r_stage_before = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        mast3r_stage_started = time.perf_counter()
        try:
            mast3r = _timed_call(
                run_stats,
                "mast3r_model_init",
                Mast3RMatcher,
                config,
                logger,
                device,
                memory_plan=memory_plan,
            )
        except TypeError:
            mast3r = _timed_call(
                run_stats,
                "mast3r_model_init",
                Mast3RMatcher,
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
        cotracker_stage_before = probe_cuda_memory(
            device, requested_device=str(config.device), torch_module=torch
        )
        cotracker_stage_started = time.perf_counter()
        try:
            cotracker = _timed_call(
                run_stats,
                "cotracker_model_init",
                CoTrackerRunner,
                config,
                logger,
                device,
                memory_plan=memory_plan,
            )
        except TypeError:
            cotracker = _timed_call(
                run_stats,
                "cotracker_model_init",
                CoTrackerRunner,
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
    parser.add_argument("--mast3r-size", type=int, default=512)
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


if __name__ == "__main__":
    raise SystemExit(run_pipeline(parse_args()))
