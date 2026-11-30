"""Global keyframe bank and keyframe-view control tracking."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import (
    Any,
    Optional,
)
import cv2
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer._shared import (
    _bump_stat,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.geometry import _sample_time_seconds
from headgaze_v01.application.gaze_transfer.models import (
    AnchorCandidate,
    Config,
    CorrespondenceSet,
    ImageTransform,
    VideoMeta,
)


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
