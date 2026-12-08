"""Configuration and small data records for the gaze-transfer pipeline."""

from __future__ import annotations

from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path
from typing import (
    Any,
    Callable,
    Optional,
)
import numpy as np
import pandas as pd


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
    # IMU table chosen by the recording's stream binding. Used only when
    # ``imu_path_explicit`` is True; then ``None`` means "no IMU" (unbound or
    # broken). False keeps the legacy imu.csv lookup.
    imu_path: Optional[Path] = None
    imu_path_explicit: bool = False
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
    # 384 px + FP16 (2026-12-03): half the cost per match of 512 px FP32, so the
    # adaptive budget makes about twice as many matches; see
    # docs/architecture/SYNC_MATCHING_PROFILES_PLAN.md §7.1 and SYNC_MAPPING_COST_FLOW.md §8.
    mast3r_size: int = 384
    mast3r_precision: str = "fp16"  # "fp16" (CUDA only, falls back to fp32) or "fp32"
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
    # 0.7 aims at ~16 min for a 23-min recording (was 1.0, ~25 min). The run
    # cannot be faster than its CPU work plus one MASt3R call every 3 s.
    global_keyframe_target_realtime_factor: float = 0.7  # target wall seconds per video second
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
    # 48 frames (~575 MB for both videos) let decoding run ahead while MASt3R
    # and LK work, instead of stalling the main thread (was 8).
    video_read_ahead_frames: int = 48
    video_hw_accel: bool = False  # opt-in; verify exact-frame equality on your build before enabling
    # Small grayscale copies (LK and quality sizes) kept per video, filled as frames
    # are decoded, so trackers do not seek back; 0 disables the store.
    video_gray_cache_frames: int = 240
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
