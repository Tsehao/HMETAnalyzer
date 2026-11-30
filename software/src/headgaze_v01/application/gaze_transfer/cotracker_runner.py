"""CoTracker3 runner and tracking-chunk helpers."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import (
    Any,
    Optional,
    Sequence,
)
import cv2
import numpy as np
import torch

from headgaze_v01.application.cuda_memory_policy import (
    CudaMemoryPlan,
    degrade_sync_memory_plan,
)
from headgaze_v01.infrastructure.cuda_memory import (
    is_cuda_oom,
    release_cuda_temporaries,
)

from headgaze_v01.application.gaze_transfer._shared import (
    _record_execution_duration,
    _record_execution_timing,
    empty_cache,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import cotracker_required_for_mode
from headgaze_v01.application.gaze_transfer.logging_io import CsvLogger
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    PreparedCoTrackerCPUClip,
)
from headgaze_v01.application.gaze_transfer.track_merge import merge_bidirectional_tracks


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
