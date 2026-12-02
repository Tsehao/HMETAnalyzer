"""Read-only video-pair discovery and verified motion-DTW alignment.

The implementation in this module is the production boundary for the current
``Test_Sync/auto_video_sync.py`` reference algorithm.  It deliberately keeps
the source videos immutable and writes only derived diagnostics.  A future
TPL implementation can return the same contract without changing the API.

Time semantics are explicit throughout: every source video has its own frame
zero and clock, and the fitted mapping is ``action_time = alpha *
scene_time + beta``.  A positive ``beta`` means the action recording started
first.  Frame indices are zero based and all durations are seconds.
"""

from __future__ import annotations

import csv
import json
import math
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Mapping, Optional
from uuid import uuid4

from headgaze_v01.api.contracts import (
    GetSyncVideoPairRequest,
    ListSyncPreviewSourcesRequest,
    RunSyncAlignmentRequest,
    SyncAlignmentResultDTO,
    SyncPreviewSourceDTO,
    SyncVideoPairDTO,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.application.external_video_link import (
    linked_external_video,
    load_external_video_link,
)
from headgaze_v01.application.media_resolver import (
    resolve_external_video,
    stems_from_provider,
)
from headgaze_v01.application.sync_frame_map import (
    describe_frame_sync_map,
    load_frame_sync_map,
    resolve_declared_frame_sync_map_path,
)
from headgaze_v01.application.sync_preview_service import SyncPreviewService
from headgaze_v01.application.relative_media import (
    load_relative_media_manifest,
    relative_source_identity_status,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import (
    display_dimensions,
    probe_video_frame_timestamps,
)

FEATURE_NAMES = (
    "frame_diff",
    "flow_mean",
    "flow_p50",
    "flow_p90",
    "global_shift",
)


@dataclass(frozen=True)
class _VideoMeta:
    path: Path
    fps: float
    width: int
    height: int
    frame_count: int
    frame_times_sec: tuple[float, ...] = ()
    frame_durations_sec: tuple[float, ...] = ()
    timing_source: str = ""

    @property
    def duration_sec(self) -> float:
        if self.frame_times_sec and self.frame_durations_sec:
            return self.frame_times_sec[-1] + self.frame_durations_sec[-1]
        return self.frame_count / self.fps if self.fps > 0 else float("nan")


@dataclass
class _MotionSequence:
    name: str
    meta: _VideoMeta
    sample_times_sec: Any
    sample_frame_indices: Any
    features_raw: Any
    features_norm: Any
    motion_energy: Any
    sharpness: Any

    @property
    def duration_sec(self) -> float:
        return self.meta.duration_sec


@dataclass
class _DTWPath:
    query_indices: Any
    reference_indices: Any
    pair_costs: Any
    total_cost: float
    mean_cost: float
    start_reference_index: int
    end_reference_index: int


@dataclass
class _Candidate:
    result: dict[str, Any]
    path: _DTWPath
    scene_times: Any
    action_times: Any


def _finite(value: Any, default: float | None = None) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _check_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is not None and cancellation.is_cancelled():
        raise HeadGazeError(ErrorCode.JOB_CANCELLED, "Video alignment was cancelled.")


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys)
        writer.writeheader()
        for row in rows:
            normalized: dict[str, Any] = {}
            for key in keys:
                value = row.get(key)
                if hasattr(value, "item"):
                    value = value.item()
                if isinstance(value, float) and not math.isfinite(value):
                    value = ""
                normalized[key] = value
            writer.writerow(normalized)


def _load_video_meta(
    path: Path,
    *,
    cancellation: CancellationToken | None = None,
    cache_dir: Path | None = None,
) -> _VideoMeta:
    try:
        import cv2
    except ImportError as exc:
        raise HeadGazeError(
            ErrorCode.OPTIONAL_DEPENDENCY_MISSING,
            "OpenCV is required to run motion-DTW video alignment.",
            recoverable=True,
            suggested_action="Install the project's optional OpenCV runtime.",
        ) from exc
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Could not open video: {path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    width = int(round(capture.get(cv2.CAP_PROP_FRAME_WIDTH)))
    height = int(round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    frame_count = int(round(capture.get(cv2.CAP_PROP_FRAME_COUNT)))
    capture.release()
    if fps <= 0 or width <= 0 or height <= 0 or frame_count <= 0:
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Invalid video metadata for {path}")
    timeline = probe_video_frame_timestamps(
        path,
        expected_frame_count=frame_count,
        prefer_packets=True,
        is_cancelled=cancellation.is_cancelled if cancellation is not None else None,
        cache_dir=cache_dir,
    )
    if timeline is None:
        _check_cancelled(cancellation)
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"Could not obtain a complete per-frame presentation timestamp timeline for {path}; "
            "motion-DTW requires ffprobe frame PTS and will not infer VFR timing from average FPS.",
            recoverable=True,
            suggested_action="Install or repair ffprobe, then retry synchronization.",
        )
    frame_times_sec = tuple(value / 1_000_000.0 for value in timeline.frame_times_us)
    frame_durations_sec = tuple(value / 1_000_000.0 for value in timeline.frame_durations_us)
    return _VideoMeta(
        path,
        fps,
        width,
        height,
        len(frame_times_sec),
        frame_times_sec,
        frame_durations_sec,
        timeline.source,
    )


def _sample_video_frames(meta: _VideoMeta, sample_fps: float, progress: Callable[[int], None], cancellation: CancellationToken | None, start_sec: float = 0.0, end_sec: float | None = None, *, max_side: int | None = None) -> tuple[Any, list[Any], Any]:
    import cv2
    import numpy as np

    step = 1.0 / sample_fps
    frame_times = np.asarray(
        getattr(meta, "frame_times_sec", ()) or (), dtype=np.float64
    )
    if frame_times.size != int(meta.frame_count):
        # Compatibility for injected legacy test doubles. Production metadata
        # loading refuses this fallback and requires a complete ffprobe PTS.
        frame_times = np.arange(meta.frame_count, dtype=np.float64) / meta.fps
    actual_end_sec = min(meta.duration_sec, end_sec) if end_sec is not None else meta.duration_sec
    if start_sec >= actual_end_sec:
        start_sec = max(0.0, actual_end_sec - 1.0)
    times = np.arange(start_sec, actual_end_sec, step, dtype=np.float64)
    if times.size == 0:
        times = np.array([start_sec], dtype=np.float64)
    insertion = np.searchsorted(frame_times, times, side="left")
    after = np.clip(insertion, 0, len(frame_times) - 1)
    before = np.clip(insertion - 1, 0, len(frame_times) - 1)
    choose_before = (insertion > 0) & (
        np.abs(times - frame_times[before]) <= np.abs(frame_times[after] - times)
    )
    target_indices = np.where(choose_before, before, after).astype(np.int64)
    unique_indices = np.unique(target_indices)
    capture = cv2.VideoCapture(str(meta.path))
    if not capture.isOpened():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Could not decode video: {meta.path}")
    
    start_frame = int(unique_indices[0])
    capture.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    
    frames: list[Any] = []
    kept_indices: list[int] = []
    target_position = 0
    frame_index = start_frame
    try:
        while target_position < len(unique_indices):
            _check_cancelled(cancellation)
            ok, frame = capture.read()
            if not ok:
                break
            if frame_index == int(unique_indices[target_position]):
                # Retain the existing compact feature image, not full-resolution BGR samples.
                frames.append(_resize_gray(frame, max_side) if max_side is not None else frame)
                kept_indices.append(frame_index)
                target_position += 1
                progress(len(kept_indices))
            frame_index += 1
            if frame_index > int(unique_indices[-1]):
                break
    finally:
        capture.release()
    if len(frames) < 4:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"Only decoded {len(frames)} sampled frames from {meta.path}; at least 4 are required.",
        )
    kept = np.asarray(kept_indices, dtype=np.int64)
    return frame_times[kept], frames, kept


def _frame_times_for_meta(meta: _VideoMeta) -> Any:
    import numpy as np

    values = np.asarray(getattr(meta, "frame_times_sec", ()) or (), dtype=np.float64)
    if values.size == int(meta.frame_count):
        return values
    # Only compatibility for test doubles and pre-PTS callers. The production
    # loader above rejects incomplete frame timestamps before alignment starts.
    return np.arange(meta.frame_count, dtype=np.float64) / float(meta.fps)


def _frame_durations_for_meta(meta: _VideoMeta, frame_times: Any) -> Any:
    import numpy as np

    values = np.asarray(getattr(meta, "frame_durations_sec", ()) or (), dtype=np.float64)
    if values.size == len(frame_times):
        return values
    if len(frame_times) > 1:
        deltas = np.diff(frame_times)
        positive = deltas[deltas > 0]
        fallback = float(np.median(positive)) if positive.size else 1.0 / float(meta.fps)
        return np.concatenate((deltas, np.asarray([fallback], dtype=np.float64)))
    return np.asarray([1.0 / float(meta.fps)], dtype=np.float64)


_EXTRAPOLATION_OFFSET_WINDOW_SEC = 2.0
_DENSE_PATH_MIN_POINTS = 3


def _interpolate_time_map(query_times: Any, reference_times: Any, source_times: Any) -> Any:
    """Interpolate a monotonic time map and extrapolate its end segments."""
    import numpy as np

    x = np.asarray(query_times, dtype=np.float64)
    y = np.asarray(reference_times, dtype=np.float64)
    target = np.asarray(source_times, dtype=np.float64)
    if x.size < 2 or y.size != x.size:
        raise ValueError("A frame time map requires at least two paired temporal anchors.")
    keep = np.concatenate(([True], np.diff(x) > 0))
    x = x[keep]
    y = y[keep]
    if x.size < 2 or np.any(np.diff(y) < -1e-9):
        raise ValueError("The selected DTW path does not define a monotonic time map.")
    mapped = np.interp(target, x, y)
    left = target < x[0]
    right = target > x[-1]
    left_tail = x <= x[0] + _EXTRAPOLATION_OFFSET_WINDOW_SEC
    right_tail = x >= x[-1] - _EXTRAPOLATION_OFFSET_WINDOW_SEC
    # A dense DTW path ends in stair steps, so its last segment can have slope
    # 0 or be very steep. Continue it at real-time rate from a local median
    # offset, never moving backward at the boundary. Sparse anchors are real
    # fitted segments and keep their end slope.
    if int(np.count_nonzero(left_tail)) >= _DENSE_PATH_MIN_POINTS:
        left_offset = float(np.median((y - x)[left_tail]))
        mapped[left] = np.minimum(y[0], target[left] + left_offset)
    else:
        left_slope = (y[1] - y[0]) / (x[1] - x[0])
        mapped[left] = y[0] + left_slope * (target[left] - x[0])
    if int(np.count_nonzero(right_tail)) >= _DENSE_PATH_MIN_POINTS:
        right_offset = float(np.median((y - x)[right_tail]))
        mapped[right] = np.maximum(y[-1], target[right] + right_offset)
    else:
        right_slope = (y[-1] - y[-2]) / (x[-1] - x[-2])
        mapped[right] = y[-1] + right_slope * (target[right] - x[-1])
    return mapped


def _nearest_in_range(frame_times: Any, target_sec: float, duration_sec: float) -> int | None:
    import numpy as np

    if not len(frame_times) or target_sec < float(frame_times[0]) or target_sec >= duration_sec:
        return None
    insertion = int(np.searchsorted(frame_times, target_sec, side="left"))
    if insertion <= 0:
        return 0
    if insertion >= len(frame_times):
        return len(frame_times) - 1
    before = insertion - 1
    return before if target_sec - frame_times[before] <= frame_times[insertion] - target_sec else insertion


def _build_frame_map_artifacts(
    scene_meta: _VideoMeta,
    action_meta: _VideoMeta,
    map_scene_times: Any,
    map_action_times: Any,
    *,
    anchor_scene_times: tuple[float, ...] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Build the compatible one-target map and its frame-interval relation."""
    import numpy as np

    scene_times = _frame_times_for_meta(scene_meta)
    action_times = _frame_times_for_meta(action_meta)
    scene_durations = _frame_durations_for_meta(scene_meta, scene_times)
    action_durations = _frame_durations_for_meta(action_meta, action_times)
    if len(scene_times) > 1:
        scene_durations[:-1] = np.diff(scene_times)
    if len(action_times) > 1:
        action_durations[:-1] = np.diff(action_times)
    projected_pts = _interpolate_time_map(map_scene_times, map_action_times, scene_times)
    action_end_times = action_times + action_durations
    action_duration = float(action_end_times[-1]) if action_end_times.size else 0.0
    anchor_frames = {
        frame
        for raw_time in anchor_scene_times
        if (frame := _nearest_in_range(scene_times, float(raw_time), float(scene_times[-1] + scene_durations[-1]))) is not None
    }

    primary_rows: list[dict[str, Any]] = []
    relation_rows: list[dict[str, Any]] = []
    out_of_range_count = 0
    for scene_frame, source_pts in enumerate(scene_times):
        projected_time = float(projected_pts[scene_frame])
        action_frame = _nearest_in_range(action_times, projected_time, action_duration)
        status = "MAPPED" if action_frame is not None else "OUT_OF_RANGE"
        if action_frame is None:
            out_of_range_count += 1
            action_pts = ""
            selected_action_time = projected_time
            target_duration_us = ""
            action_frame_value = -1
        else:
            action_pts = int(round(float(action_times[action_frame]) * 1_000_000.0))
            selected_action_time = float(action_times[action_frame])
            target_duration_us = int(round(float(action_durations[action_frame]) * 1_000_000.0))
            action_frame_value = int(action_frame)
        source_duration_us = int(round(float(scene_durations[scene_frame]) * 1_000_000.0))
        source_pts_us = int(round(float(source_pts) * 1_000_000.0))
        within_supported_map = float(map_scene_times[0]) <= float(source_pts) <= float(map_scene_times[-1])
        row_map_status = "INTERPOLATED" if within_supported_map else "EXTRAPOLATED"
        primary_rows.append({
            "scene_frame": int(scene_frame),
            "scene_time_sec": float(source_pts),
            "action_frame": action_frame_value,
            "action_time_sec": float(selected_action_time),
            "is_anchor": scene_frame in anchor_frames,
            "mapping_status": status,
            "time_map_status": row_map_status,
            "review_required": status != "MAPPED" or row_map_status == "EXTRAPOLATED",
            "time_basis": "per_video_presentation_timestamp",
            "scene_pts_us": source_pts_us,
            "action_projected_time_sec": projected_time,
            "action_pts_us": action_pts,
            "scene_frame_duration_us": source_duration_us,
            "action_frame_duration_us": target_duration_us,
        })

        mapped_start = float(_interpolate_time_map(
            map_scene_times, map_action_times, np.asarray([source_pts], dtype=np.float64)
        )[0])
        source_end = float(source_pts + scene_durations[scene_frame])
        mapped_end = float(_interpolate_time_map(
            map_scene_times, map_action_times, np.asarray([source_end], dtype=np.float64)
        )[0])
        interval_start, interval_end = sorted((mapped_start, mapped_end))
        first_target = int(np.searchsorted(action_end_times, interval_start, side="right"))
        frame_had_overlap = False
        target_frame = first_target
        while target_frame < len(action_times) and float(action_times[target_frame]) < interval_end:
            overlap_start = max(interval_start, float(action_times[target_frame]))
            overlap_end = min(interval_end, float(action_end_times[target_frame]))
            overlap = overlap_end - overlap_start
            if overlap > 0:
                frame_had_overlap = True
                relation_rows.append({
                    "scene_frame": int(scene_frame),
                    "action_frame": int(target_frame),
                    "mapping_status": "INTERVAL_OVERLAP",
                    "time_map_status": row_map_status,
                    "review_required": row_map_status == "EXTRAPOLATED",
                    "time_basis": "per_video_presentation_timestamp",
                    "scene_pts_us": source_pts_us,
                    "scene_interval_end_us": int(round(source_end * 1_000_000.0)),
                    "projected_action_start_us": int(round(interval_start * 1_000_000.0)),
                    "projected_action_end_us": int(round(interval_end * 1_000_000.0)),
                    "action_pts_us": int(round(float(action_times[target_frame]) * 1_000_000.0)),
                    "action_interval_end_us": int(round(float(action_end_times[target_frame]) * 1_000_000.0)),
                    "overlap_start_us": int(round(overlap_start * 1_000_000.0)),
                    "overlap_end_us": int(round(overlap_end * 1_000_000.0)),
                    "overlap_duration_us": max(1, int(round(overlap * 1_000_000.0))),
                })
            target_frame += 1
        if not frame_had_overlap:
            relation_rows.append({
                "scene_frame": int(scene_frame),
                "action_frame": "",
                "mapping_status": "OUT_OF_RANGE",
                "time_map_status": row_map_status,
                "review_required": True,
                "time_basis": "per_video_presentation_timestamp",
                "scene_pts_us": source_pts_us,
                "scene_interval_end_us": int(round(source_end * 1_000_000.0)),
                "projected_action_start_us": int(round(interval_start * 1_000_000.0)),
                "projected_action_end_us": int(round(interval_end * 1_000_000.0)),
                "action_pts_us": "",
                "action_interval_end_us": "",
                "overlap_start_us": "",
                "overlap_end_us": "",
                "overlap_duration_us": 0,
            })

    metadata = {
        "schema_version": "frame-sync-relations/v1",
        "primary_map_schema_version": "frame-sync-map/v2",
        "time_basis": "per_video_presentation_timestamp",
        "scene_timing_source": getattr(scene_meta, "timing_source", "legacy_constant_rate_test_fixture"),
        "action_timing_source": getattr(action_meta, "timing_source", "legacy_constant_rate_test_fixture"),
        "relation_artifact": "frame_sync_relations.csv",
        "relation_rows": len(relation_rows),
        "primary_rows": len(primary_rows),
        "out_of_range_scene_frames": out_of_range_count,
        "relation_semantics": "positive overlap between mapped source frame interval and target presentation interval",
        "primary_semantics": "nearest target PTS to mapped source-frame PTS; -1 when outside target media interval",
    }
    return primary_rows, relation_rows, metadata


def _resize_gray(frame: Any, max_side: int) -> Any:
    import cv2

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape[:2]
    if max_side > 0 and max(height, width) > max_side:
        scale = max_side / max(height, width)
        gray = cv2.resize(
            gray,
            (max(8, int(round(width * scale))), max(8, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return gray


def _motion_pair_features(previous: Any, current: Any) -> Any:
    import cv2
    import numpy as np

    previous = cv2.GaussianBlur(previous, (5, 5), 0)
    current = cv2.GaussianBlur(current, (5, 5), 0)
    frame_diff = float(cv2.absdiff(previous, current).mean() / 255.0)
    flow = cv2.calcOpticalFlowFarneback(
        previous,
        current,
        None,
        pyr_scale=0.5,
        levels=3,
        winsize=15,
        iterations=3,
        poly_n=5,
        poly_sigma=1.2,
        flags=0,
    )
    magnitude, _ = cv2.cartToPolar(flow[..., 0], flow[..., 1])
    dx = flow[..., 0].reshape(-1)
    dy = flow[..., 1].reshape(-1)
    magnitudes = magnitude.reshape(-1)
    finite = np.isfinite(magnitudes) & np.isfinite(dx) & np.isfinite(dy)
    if not finite.any():
        return np.array([frame_diff, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    magnitudes = magnitudes[finite]
    dx = dx[finite]
    dy = dy[finite]
    return np.array(
        [
            frame_diff,
            float(np.mean(magnitudes)),
            float(np.percentile(magnitudes, 50)),
            float(np.percentile(magnitudes, 90)),
            float(math.hypot(float(np.median(dx)), float(np.median(dy)))),
        ],
        dtype=np.float64,
    )


def _robust_normalize(features: Any) -> Any:
    import numpy as np

    median = np.nanmedian(features, axis=0)
    q25 = np.nanpercentile(features, 25, axis=0)
    q75 = np.nanpercentile(features, 75, axis=0)
    scale = q75 - q25
    fallback = np.nanstd(features, axis=0)
    scale = np.where(scale > 1e-6, scale, fallback)
    scale = np.where(scale > 1e-6, scale, 1.0)
    normalized = (features - median) / scale
    normalized = np.nan_to_num(normalized, nan=0.0, posinf=5.0, neginf=-5.0)
    return np.clip(normalized, -6.0, 6.0)


def _smooth_rows(values: Any, window: int = 3) -> Any:
    import numpy as np

    if window <= 1 or values.shape[0] < 3:
        return values
    radius = window // 2
    padded = np.pad(values, ((radius, radius), (0, 0)), mode="edge")
    output = np.empty_like(values, dtype=np.float64)
    for index in range(values.shape[0]):
        output[index] = np.mean(padded[index : index + window], axis=0)
    return output


def _extract_motion_sequence(
    meta: _VideoMeta,
    sample_fps: float,
    max_side: int,
    progress: Callable[[int], None],
    cancellation: CancellationToken | None,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    feature_progress: Callable[[int, int], None] | None = None,
) -> _MotionSequence:
    import numpy as np

    sample_times, gray_frames, sample_frame_indices = _sample_video_frames(
        meta, sample_fps, progress, cancellation, start_sec, end_sec, max_side=max_side
    )
    _check_cancelled(cancellation)
    raw = np.zeros((len(gray_frames), len(FEATURE_NAMES)), dtype=np.float64)
    sharpness = np.zeros(len(gray_frames), dtype=np.float64)
    import cv2

    for index, gray in enumerate(gray_frames):
        _check_cancelled(cancellation)
        sharpness[index] = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        if index > 0:
            raw[index] = _motion_pair_features(gray_frames[index - 1], gray)
        if feature_progress is not None and (index % max(1, len(gray_frames) // 100) == 0 or index + 1 == len(gray_frames)):
            feature_progress(index + 1, len(gray_frames))
    raw = _smooth_rows(raw, window=3)
    normalized = _robust_normalize(raw)
    energy = np.linalg.norm(normalized, axis=1)
    if energy.size > 1:
        energy[0] = energy[1]
    return _MotionSequence(
        name=meta.path.name,
        meta=meta,
        sample_times_sec=sample_times,
        sample_frame_indices=sample_frame_indices,
        features_raw=raw,
        features_norm=normalized,
        motion_energy=energy,
        sharpness=sharpness,
    )


def _pearson(x: Any, y: Any) -> float:
    import numpy as np

    if x.size < 4 or y.size != x.size:
        return float("nan")
    x = x - np.mean(x)
    y = y - np.mean(y)
    denominator = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(np.dot(x, y) / denominator) if denominator > 1e-9 else float("nan")


def _scan_lags(scene: _MotionSequence, action: _MotionSequence, config: dict[str, float], rows: list[dict[str, Any]], cancellation: CancellationToken | None) -> list[dict[str, float]]:
    import numpy as np

    step_sec = 1.0 / config["sample_fps"]
    min_overlap = max(config["min_overlap_sec"], 4.0 * step_sec)
    min_lag = config.get("min_lag_sec", -config["max_offset_sec"])
    max_lag = config.get("max_lag_sec", config["max_offset_sec"])
    lags = np.arange(min_lag, max_lag + 0.5 * step_sec, step_sec)
    candidates: list[dict[str, float]] = []
    action_times = action.sample_times_sec
    scene_times = scene.sample_times_sec
    min_duration = min(scene.duration_sec, action.duration_sec)
    for index, lag in enumerate(lags):
        if index % 32 == 0:
            _check_cancelled(cancellation)
        projected = scene_times + lag
        valid = (projected >= action_times[0]) & (projected <= action_times[-1])
        overlap_duration = float(np.sum(valid) / config["sample_fps"])
        correlation = float("nan")
        if overlap_duration >= min_overlap and int(valid.sum()) >= 8:
            correlation = _pearson(scene.motion_energy[valid], np.interp(projected[valid], action_times, action.motion_energy))
        overlap_fraction = min(1.0, overlap_duration / max(min_duration, 1e-6))
        score = correlation * (0.5 + 0.5 * overlap_fraction) if math.isfinite(correlation) else float("nan")
        rows.append({
            "lag_sec_action_minus_scene": float(lag),
            "correlation": correlation,
            "overlap_duration_sec": overlap_duration,
            "overlap_fraction_of_shorter": overlap_fraction,
            "score": score,
        })
        if math.isfinite(score):
            candidates.append({"lag_sec": float(lag), "correlation": correlation, "overlap_duration_sec": overlap_duration, "score": score})
    candidates.sort(key=lambda item: item["score"], reverse=True)
    selected: list[dict[str, float]] = []
    for candidate in candidates:
        if all(abs(candidate["lag_sec"] - chosen["lag_sec"]) >= 0.6 for chosen in selected):
            selected.append(candidate)
        if len(selected) >= 5:
            break
    if selected:
        second_score = selected[1]["score"] if len(selected) > 1 else float("nan")
        margin = selected[0]["score"] - second_score if math.isfinite(second_score) else float("nan")
        for candidate in selected:
            candidate["peak_margin"] = margin
    return selected


def _allowed_dtw_cells(query_times: Any, reference_times: Any, lag_sec: float, warp_sec: float) -> Any:
    import numpy as np

    # Keep the same allowed cells without allocating a full float64 distance grid.
    allowed = np.empty((len(query_times), len(reference_times)), dtype=bool)
    for index, query_time in enumerate(query_times):
        allowed[index] = abs(reference_times - (query_time + lag_sec)) <= max(warp_sec, 0.05)
    return allowed


def _subsequence_dtw(query_features: Any, reference_features: Any, allowed: Any, step_penalty: float, cancellation: CancellationToken | None) -> _DTWPath | None:
    import numpy as np

    _check_cancelled(cancellation)
    query_length = query_features.shape[0]
    reference_length = reference_features.shape[0]
    # The recurrence needs only its previous and current row. Retain the same
    # predecessor matrix for an identical traceback, including tie-breaking.
    previous = np.zeros(reference_length + 1, dtype=np.float64)
    current = np.full(reference_length + 1, np.inf, dtype=np.float64)
    predecessor = np.full((query_length + 1, reference_length + 1), -1, dtype=np.int8)
    for i in range(1, query_length + 1):
        if i % 32 == 0:
            _check_cancelled(cancellation)
        current.fill(np.inf)
        columns = np.flatnonzero(allowed[i - 1])
        costs = np.sqrt(np.maximum(np.mean(
            (query_features[i - 1] - reference_features[columns]) ** 2, axis=1
        ), 0.0))
        for column, cost in zip(columns, costs):
            j = int(column) + 1
            options = (previous[j - 1], previous[j] + step_penalty, current[j - 1] + step_penalty)
            predecessor_index = int(np.argmin(options))
            best_previous = options[predecessor_index]
            if math.isfinite(best_previous):
                current[j] = cost + best_previous
                predecessor[i, j] = predecessor_index
        previous, current = current, previous
    end_reference = int(np.argmin(previous[1:]) + 1)
    if not math.isfinite(previous[end_reference]):
        return None
    query_indices: list[int] = []
    reference_indices: list[int] = []
    i, j = query_length, end_reference
    while i > 0 and j > 0:
        move = int(predecessor[i, j])
        if move < 0:
            return None
        query_indices.append(i - 1)
        reference_indices.append(j - 1)
        if move == 0:
            i -= 1
            j -= 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    if i != 0 or not query_indices:
        return None
    query_array = np.asarray(query_indices[::-1], dtype=np.int64)
    reference_array = np.asarray(reference_indices[::-1], dtype=np.int64)
    pair_costs = np.sqrt(np.maximum(np.mean(
        (query_features[query_array] - reference_features[reference_array]) ** 2, axis=1
    ), 0.0))
    return _DTWPath(query_array, reference_array, pair_costs, float(previous[end_reference]), float(np.mean(pair_costs)), int(reference_array[0]), int(reference_array[-1]))


def _robust_affine_fit(x: Any, y: Any) -> tuple[float, float, float, float, Any]:
    import numpy as np

    valid = np.isfinite(x) & np.isfinite(y)
    x = np.asarray(x[valid], dtype=np.float64)
    y = np.asarray(y[valid], dtype=np.float64)
    if x.size < 3 or np.ptp(x) < 1e-9:
        return float("nan"), float("nan"), float("nan"), float("nan"), np.zeros(x.size, dtype=bool)
    inliers = np.ones(x.size, dtype=bool)
    slope = intercept = float("nan")
    for _ in range(6):
        if int(inliers.sum()) < 3:
            break
        slope, intercept = np.polyfit(x[inliers], y[inliers], 1)
        residual = y - (slope * x + intercept)
        median = float(np.median(residual[inliers]))
        mad = float(np.median(np.abs(residual[inliers] - median)))
        scale = max(1.4826 * mad, 0.02)
        updated = np.abs(residual - median) <= max(0.08, 3.0 * scale)
        if np.array_equal(updated, inliers):
            break
        inliers = updated
    residual = y - (slope * x + intercept)
    rmse = float(np.sqrt(np.mean(residual[inliers] ** 2))) if int(inliers.sum()) else float("nan")
    mad = float(np.median(np.abs(residual[inliers] - np.median(residual[inliers])))) if int(inliers.sum()) else float("nan")
    return float(slope), float(intercept), rmse, mad, inliers


def _coverage(times: Any, duration_sec: float) -> float:
    import numpy as np

    if times.size < 2 or duration_sec <= 0:
        return 0.0
    return float(np.clip((np.max(times) - np.min(times)) / duration_sec, 0.0, 1.0))


def _confidence(correlation: float, mean_cost: float, scene_coverage: float, action_coverage: float, rmse: float, path_length: int, query_length: int) -> float:
    corr_score = max(0.0, min(1.0, (correlation + 1.0) / 2.0)) if math.isfinite(correlation) else 0.0
    cost_score = math.exp(-max(mean_cost, 0.0) / 2.0) if math.isfinite(mean_cost) else 0.0
    coverage_score = max(0.0, min(1.0, min(scene_coverage, action_coverage * 1.15)))
    residual_score = math.exp(-max(rmse, 0.0) / 0.35) if math.isfinite(rmse) else 0.0
    path_score = max(0.0, min(1.0, path_length / max(query_length, 1)))
    return float(max(0.0, min(1.0, 0.35 * corr_score + 0.30 * cost_score + 0.18 * coverage_score + 0.12 * residual_score + 0.05 * path_score)))


def _start_order(intercept: float) -> str:
    if not math.isfinite(intercept):
        return "ambiguous"
    if intercept > 0.12:
        return "action_started_first"
    if intercept < -0.12:
        return "scene_started_first"
    return "near_simultaneous"


def _align_at_lag(scene: _MotionSequence, action: _MotionSequence, lag: dict[str, float], config: dict[str, float], scene_query: bool, cancellation: CancellationToken | None) -> _Candidate | None:
    if scene_query:
        query, reference, query_lag = scene, action, lag["lag_sec"]
        direction = "scene_query_action_reference"
    else:
        query, reference, query_lag = action, scene, -lag["lag_sec"]
        direction = "action_query_scene_reference"
    allowed = _allowed_dtw_cells(query.sample_times_sec, reference.sample_times_sec, query_lag, config["dtw_warp_sec"])
    path = _subsequence_dtw(query.features_norm, reference.features_norm, allowed, config["dtw_step_penalty"], cancellation)
    if path is None or path.query_indices.size < 8:
        return None
    if scene_query:
        scene_times = query.sample_times_sec[path.query_indices]
        action_times = reference.sample_times_sec[path.reference_indices]
    else:
        scene_times = reference.sample_times_sec[path.reference_indices]
        action_times = query.sample_times_sec[path.query_indices]
    slope, intercept, rmse, mad, inliers = _robust_affine_fit(scene_times, action_times)
    if not math.isfinite(slope) or slope <= 0:
        return None
    scene_coverage = _coverage(scene_times, scene.duration_sec)
    action_coverage = _coverage(action_times, action.duration_sec)
    path_costs = path.pair_costs[inliers] if inliers.size and int(inliers.sum()) >= 4 else path.pair_costs
    mean_cost = float(path_costs.mean()) if path_costs.size else float("nan")
    confidence = _confidence(lag["correlation"], mean_cost, scene_coverage, action_coverage, rmse, int(path.query_indices.size), int(query.sample_times_sec.size))
    result: dict[str, Any] = {
        "method": "motion_dtw",
        "status": "ok" if confidence >= 0.45 else "ambiguous",
        "scene_video": scene.meta.path.name,
        "action_video": action.meta.path.name,
        "scene_fps": scene.meta.fps,
        "action_fps": action.meta.fps,
        "scene_frame_count": scene.meta.frame_count,
        "action_frame_count": action.meta.frame_count,
        "scene_duration_sec": scene.duration_sec,
        "action_duration_sec": action.duration_sec,
        "sample_fps": config["sample_fps"],
        "direction": direction,
        "coarse_lag_sec": lag["lag_sec"],
        "coarse_correlation": lag["correlation"],
        "coarse_peak_margin": lag.get("peak_margin", float("nan")),
        "dtw_mean_cost": mean_cost,
        "dtw_path_length": int(path.query_indices.size),
        "scene_path_coverage": scene_coverage,
        "action_path_coverage": action_coverage,
        "action_time_per_scene_time": slope,
        "action_time_at_scene_zero_sec": intercept,
        "action_frame_at_scene_zero": intercept * action.meta.fps,
        "scene_time_at_action_zero_sec": -intercept / slope,
        "scene_frame_at_action_zero": -intercept / slope * scene.meta.fps,
        "start_order": _start_order(intercept),
        "fit_rmse_sec": rmse,
        "fit_mad_sec": mad,
        "confidence": confidence,
        "ambiguity_reason": "",
        "notes": [
            "action_time = slope * scene_time + intercept; both times are measured from their own MP4 frame 0",
            "positive intercept means action began earlier than scene; negative intercept means scene began earlier than action",
            "the current implementation uses motion signatures and subsequence DTW, not gaze data or MASt3R correspondence",
        ],
    }
    if not math.isfinite(rmse) or rmse > 0.35:
        result["ambiguity_reason"] = "affine_fit_residual_is_large"
        result["status"] = "ambiguous"
    if scene_coverage < 0.75 or action_coverage < 0.50:
        result["ambiguity_reason"] = "temporal_overlap_coverage_is_low"
        result["status"] = "ambiguous"
    return _Candidate(result, path, scene_times, action_times)


@dataclass(frozen=True)
class ConfirmedSyncArtifacts:
    """Confirmed sync directory prepared by :meth:`VideoSyncService.prepare_frame_sync_confirmation`.

    ``alignment_result.json`` is not written yet; the caller publishes it with
    :meth:`VideoSyncService.write_confirmed_alignment_result` after building the
    result view, so no failed confirmation becomes visible.
    """

    output_dir: str
    diagnostic_files: dict[str, Any]
    frame_sync_map_fields: dict[str, Any]


class VideoSyncService:
    """Resolve scene/action sources and execute the current real alignment method."""

    def __init__(
        self,
        store: FilesystemStore,
        *,
        preview_service: SyncPreviewService | None = None,
    ) -> None:
        self._store = store
        # Keep one catalog service for the lifetime of the engine.  The
        # catalog owns stat-keyed video hash/source caches; constructing one
        # per pair query defeats those caches during project activation.
        self._preview_service = preview_service or SyncPreviewService(store)
        # Settings batch B: bootstrap installs a live provider so the saved
        # search-name list (and the auto-discover toggle) reaches the shared
        # resolver on the next pair query without a restart.
        self.external_video_stems_provider = None
        # Settings batch B (plan §4.2): optional live provider for the
        # configured display label ("外部相机" by default).  Display
        # metadata only — the action descriptor keeps the real file name,
        # hash and identity of the discovered video.
        self.external_video_label_provider = None

    def _recording_dir(self, project_id: str, recording_id: str) -> Path | None:
        try:
            p = self._store.recording_path(project_id, recording_id)
            if p.is_dir():
                return p
        except Exception:
            pass
        try:
            recs_dir = self._store.recordings_dir(project_id)
            if recs_dir.is_dir():
                for child in recs_dir.iterdir():
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    if child.name == recording_id:
                        return child
                    mf = child / "manifest.json"
                    if mf.is_file():
                        import json
                        try:
                            m = json.loads(mf.read_text("utf-8"))
                            for k in ("participant_id", "display_label", "name"):
                                if str(m.get(k) or "").strip().lower() == str(recording_id).strip().lower():
                                    return child
                        except Exception:
                            pass
        except Exception:
            pass
        repo_root = getattr(self._store, "workspace_root", Path("."))
        for root in (
            repo_root / "materials" / "demo_data" / "Demo_DataSol",
            repo_root.parent / "materials" / "demo_data" / "Demo_DataSol",
        ):
            cand = root / recording_id
            if cand.is_dir():
                return cand
        return None

    def get_video_pair(self, request: GetSyncVideoPairRequest) -> SyncVideoPairDTO:
        scene = self._preview_service.get_recording_source(
            project_id=request.project_id,
            recording_id=request.recording_id,
        )
        if not scene.video_available:
            return SyncVideoPairDTO(
                project_id=request.project_id,
                recording_id=request.recording_id,
                scene=scene,
                availability="unavailable",
                unavailable_reason=scene.unavailable_reason or "Scene video is unavailable.",
                provenance="filesystem_pair_discovery; raw_source_read_only=true",
            )
        recording_path = self._store.recording_path(request.project_id, request.recording_id)
        # Shared resolver (settings batch B): unified basenames + extension-
        # case-insensitive matching instead of the previous three-name subset.
        stems = stems_from_provider(self.external_video_stems_provider)
        action_path = (
            resolve_external_video(recording_path, stems) if recording_path else None
        )
        action = (
            self._video_descriptor(
                request.project_id,
                request.recording_id,
                self._configured_action_label() or scene.display_label,
                action_path,
                cache_role="action",
            )
            if action_path
            else None
        )
        reason = None if action else "External/action video is missing from this recording."
        link = load_external_video_link(recording_path)
        link_state = "none"
        if link is not None:
            link_state = "linked" if linked_external_video(recording_path) is not None else "missing"
        return SyncVideoPairDTO(
            external_video_link=link_state,
            linked_file_name=link.file_name if link is not None else None,
            project_id=request.project_id,
            recording_id=request.recording_id,
            scene=scene,
            action=action,
            availability="available" if action else "unavailable",
            unavailable_reason=reason,
            provenance="filesystem_pair_discovery; raw_source_read_only=true; frame_index_base=0; time_unit=sec",
        )

    def _configured_action_label(self) -> str | None:
        """The configured external-video display label, if one is wired."""
        provider = getattr(self, "external_video_label_provider", None)
        if callable(provider):
            label = str(provider() or "").strip()
            if label:
                return label
        return None

    def _video_descriptor(
        self,
        project_id: str,
        recording_id: str,
        display_label: str,
        path: Path,
        *,
        cache_role: str,
    ) -> SyncPreviewSourceDTO:
        recording_path = self._store.recording_path(project_id, recording_id)
        metadata = self._preview_service._get_video_metadata(
            project_id=project_id,
            recording_id=recording_id,
            recording_path=recording_path,
            video_path=path,
            cache_role=cache_role,
        )
        media_info = metadata.media_info
        fps = float(media_info.fps or 0.0)
        width, height = display_dimensions(media_info)
        frame_count = metadata.total_frames
        duration_us = int((frame_count / fps) * 1_000_000) if fps > 0 else 0
        fingerprint = metadata.video_sha256
        relative_manifest = load_relative_media_manifest(recording_path)
        return SyncPreviewSourceDTO(
            project_id=project_id,
            recording_id=recording_id,
            display_label=display_label,
            local_video_path=str(path),
            file_name=path.name,
            width_px=int(width or 0),
            height_px=int(height or 0),
            duration_us=duration_us,
            fps=fps,
            total_frames=frame_count,
            frame_index_base=0,
            video_sha256=fingerprint,
            video_available=True,
            event_run_available=False,
            frame_count_source=metadata.frame_count_source,
            frame_count_exact=metadata.frame_count_exact,
            video_fingerprint_source=(
                "sha256_full_file" if len(fingerprint) == 64 else None
            ),
            video_fingerprint_reliable=len(fingerprint) == 64,
            storage_mode=("relative_link" if relative_manifest is not None else "copy_all"),
            source_identity_status=(
                relative_source_identity_status(recording_path, relative_manifest)
                if relative_manifest is not None
                else "verified"
            ),
        )

    def _scene_sources(self, project_id: str) -> list[SyncPreviewSourceDTO]:
        # Keep the existing sync-preview service as the canonical scene
        # discovery path, including participant labels and source provenance.
        return self._preview_service.list_sources(
            ListSyncPreviewSourcesRequest(project_id=project_id)
        ).sources

    def run_alignment(
        self,
        request: RunSyncAlignmentRequest,
        cancellation: CancellationToken | None = None,
        progress_callback: Optional[Callable[[Any], None]] = None,
    ) -> SyncAlignmentResultDTO:
        pair = self.get_video_pair(GetSyncVideoPairRequest(project_id=request.project_id, recording_id=request.recording_id))
        if pair.action is None or pair.availability != "available":
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, pair.unavailable_reason or "No action video is available for alignment.")
        job_id = f"sync_{request.recording_id}"
        sink = ProgressSink(job_id, callback=progress_callback)
        progress_percent = 0.0

        def emit_stage(stage, completed, total, unit, percent, message, params=None):
            nonlocal progress_percent
            # Individual phases are not whole-job completion. Only the final
            # result, after CSV and JSON publication, is allowed to report 100%.
            ceiling = 100.0 if stage == "completed" else 99.0
            progress_percent = max(progress_percent, min(ceiling, float(percent)))
            sink.emit(stage, completed, total, unit, progress_percent, message, params)

        try:
            _check_cancelled(cancellation)
            emit_stage("prepare_scene_timing", 0, 2, "video", 0.0, "sync.prepare_scene_timing")
            timing_cache = self._timing_cache_dir(pair)
            scene_meta = _load_video_meta(
                Path(pair.scene.local_video_path), cancellation=cancellation, cache_dir=timing_cache
            )
            _check_cancelled(cancellation)
            emit_stage("prepare_action_timing", 1, 2, "video", 1.0, "sync.prepare_action_timing")
            action_meta = _load_video_meta(
                Path(pair.action.local_video_path), cancellation=cancellation, cache_dir=timing_cache
            )
            _check_cancelled(cancellation)
            initial_scene_duration = scene_meta.duration_sec
            initial_action_duration = action_meta.duration_sec
            if getattr(request, "enable_checkpoints", False) or (getattr(request, "initial_window_sec", 0.0) > 0 and request.initial_window_sec < scene_meta.duration_sec):
                initial_scene_duration = min(initial_scene_duration, request.initial_window_sec)
                initial_action_duration = min(initial_action_duration, request.initial_window_sec + request.max_offset_sec)
            total_scene = max(1, int(round(initial_scene_duration * request.sample_fps)) + 1)
            total_action = max(1, int(round(initial_action_duration * request.sample_fps)) + 1)
            progress_lock = Lock()
            sample_counts = {"scene": 0, "action": 0}
            feature_fractions = {"scene": 0.0, "action": 0.0}

            def extraction_percent():
                sample_fraction = min(1.0, sum(sample_counts.values()) / (total_scene + total_action))
                return 2.0 + 26.0 * sample_fraction + 16.0 * sum(feature_fractions.values()) / 2.0

            def on_sample(count: int, *, name: str) -> None:
                with progress_lock:
                    sample_counts[name] = count
                    emit_stage(
                        "extract_motion", sum(sample_counts.values()), total_scene + total_action,
                        "sample", extraction_percent(), "sync.extract_motion", {"video": name},
                    )

            def on_feature(count: int, total: int, *, name: str) -> None:
                with progress_lock:
                    feature_fractions[name] = count / max(1, total)
                    emit_stage(
                        "feature_motion", count, total, "sample", extraction_percent(),
                        "sync.feature_motion", {"video": name},
                    )

            if not getattr(request, "enable_checkpoints", False):
                scene_end = request.initial_window_sec if (getattr(request, "initial_window_sec", 0.0) > 0 and request.initial_window_sec < scene_meta.duration_sec) else None
                action_end = (request.initial_window_sec + request.max_offset_sec) if (getattr(request, "initial_window_sec", 0.0) > 0 and request.initial_window_sec + request.max_offset_sec < action_meta.duration_sec) else None
                with ThreadPoolExecutor(max_workers=2) as executor:
                    scene_future = executor.submit(
                        _extract_motion_sequence,
                        scene_meta,
                        request.sample_fps,
                        request.feature_max_side,
                        lambda count: on_sample(count, name="scene"),
                        cancellation,
                        0.0,
                        scene_end,
                        feature_progress=lambda count, total: on_feature(count, total, name="scene"),
                    )
                    action_future = executor.submit(
                        _extract_motion_sequence,
                        action_meta,
                        request.sample_fps,
                        request.feature_max_side,
                        lambda count: on_sample(count, name="action"),
                        cancellation,
                        0.0,
                        action_end,
                        feature_progress=lambda count, total: on_feature(count, total, name="action"),
                    )
                    scene = scene_future.result()
                    action = action_future.result()
                config = {
                    "sample_fps": request.sample_fps,
                    "max_offset_sec": request.max_offset_sec,
                    "min_overlap_sec": request.min_overlap_sec,
                    "dtw_warp_sec": request.dtw_warp_sec,
                    "dtw_step_penalty": request.dtw_step_penalty,
                }
                lag_rows: list[dict[str, Any]] = []
                emit_stage("lag_scan", 0, 1, "pass", 45.0, "sync.lag_scan")
                lags = _scan_lags(scene, action, config, lag_rows, cancellation)
                if not lags:
                    raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No usable temporal overlap was found during the lag scan.")
                emit_stage("dtw_refinement", 0, 1, "pass", 48.0, "sync.dtw_refinement")
                candidates: list[_Candidate] = []
                candidate_count = min(5, len(lags)) * 2
                for lag_index, lag in enumerate(lags[:5]):
                    for direction_index, scene_query in enumerate((True, False)):
                        candidate = _align_at_lag(scene, action, lag, config, scene_query, cancellation)
                        if candidate is not None:
                            candidates.append(candidate)
                        completed_candidates = lag_index * 2 + direction_index + 1
                        dtw_span = 16.0 if request.enable_checkpoints else 38.0
                        emit_stage(
                            "dtw_refinement", completed_candidates, candidate_count, "candidate",
                            48.0 + dtw_span * completed_candidates / candidate_count,
                            "sync.dtw_refinement",
                        )
                if not candidates:
                    raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "DTW could not construct a valid path around any coarse lag.")
                candidates.sort(key=lambda item: (float(item.result.get("confidence") or 0.0), -float(item.result.get("dtw_mean_cost") or 1e9)), reverse=True)
                best = candidates[0]
                if len(candidates) > 1:
                    second = candidates[1]
                    if abs(float(second.result["action_time_at_scene_zero_sec"]) - float(best.result["action_time_at_scene_zero_sec"])) > 0.25:
                        best.result["coarse_peak_margin"] = min(float(best.result.get("coarse_peak_margin") or 0.0), max(0.0, float(best.result["confidence"]) - float(second.result["confidence"])))
                        if float(best.result["coarse_peak_margin"]) < 0.05:
                            best.result["ambiguity_reason"] = "multiple_temporal_peaks_or_directions_have_similar_scores"
                            best.result["status"] = "ambiguous"
                _check_cancelled(cancellation)
                output_dir = self._output_dir(request, pair)
                output_dir.mkdir(parents=True, exist_ok=True)
                _write_csv(output_dir / "lag_scan.csv", lag_rows)
                _write_csv(output_dir / "dtw_path.csv", [
                    {"path_index": index, "scene_time_sec": float(scene_time), "action_time_sec": float(action_time), "pair_cost": float(cost)}
                    for index, (scene_time, action_time, cost) in enumerate(zip(best.scene_times, best.action_times, best.path.pair_costs))
                ])
                _write_csv(output_dir / f"motion_features_{scene.name.rsplit('.', 1)[0]}.csv", self._motion_rows(scene))
                _write_csv(output_dir / f"motion_features_{action.name.rsplit('.', 1)[0]}.csv", self._motion_rows(action))
                diagnostics = {
                    "lag_scan": str((output_dir / "lag_scan.csv").resolve()),
                    "dtw_path": str((output_dir / "dtw_path.csv").resolve()),
                    "scene_motion_features": str((output_dir / f"motion_features_{scene.name.rsplit('.', 1)[0]}.csv").resolve()),
                    "action_motion_features": str((output_dir / f"motion_features_{action.name.rsplit('.', 1)[0]}.csv").resolve()),
                }
                map_scene_times = best.scene_times
                map_action_times = best.action_times
                anchor_scene_times: tuple[float, ...] = ()
                dtw_supported_intervals = [
                    (float(best.scene_times.min()), float(best.scene_times.max()))
                ]
            else:
                initial_window = request.initial_window_sec
                with ThreadPoolExecutor(max_workers=2) as executor:
                    scene_future = executor.submit(
                        _extract_motion_sequence, scene_meta, request.sample_fps, request.feature_max_side, lambda count: on_sample(count, name="scene"), cancellation, 0.0, initial_window,
                        feature_progress=lambda count, total: on_feature(count, total, name="scene"),
                    )
                    action_future = executor.submit(
                        _extract_motion_sequence, action_meta, request.sample_fps, request.feature_max_side, lambda count: on_sample(count, name="action"), cancellation, 0.0, initial_window + request.max_offset_sec,
                        feature_progress=lambda count, total: on_feature(count, total, name="action"),
                    )
                    scene = scene_future.result()
                    action = action_future.result()
                
                config = {
                    "sample_fps": request.sample_fps,
                    "max_offset_sec": request.max_offset_sec,
                    "min_overlap_sec": request.min_overlap_sec,
                    "dtw_warp_sec": request.dtw_warp_sec,
                    "dtw_step_penalty": request.dtw_step_penalty,
                }
                lag_rows: list[dict[str, Any]] = []
                emit_stage("lag_scan", 0, 1, "pass", 45.0, "sync.lag_scan")
                lags = _scan_lags(scene, action, config, lag_rows, cancellation)
                if not lags:
                    raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "No usable temporal overlap was found during the initial lag scan.")
                candidates: list[_Candidate] = []
                candidate_count = min(5, len(lags)) * 2
                for lag_index, lag in enumerate(lags[:5]):
                    for direction_index, scene_query in enumerate((True, False)):
                        candidate = _align_at_lag(scene, action, lag, config, scene_query, cancellation)
                        if candidate is not None:
                            candidates.append(candidate)
                        completed_candidates = lag_index * 2 + direction_index + 1
                        dtw_span = 16.0 if request.enable_checkpoints else 38.0
                        emit_stage(
                            "dtw_refinement", completed_candidates, candidate_count, "candidate",
                            48.0 + dtw_span * completed_candidates / candidate_count,
                            "sync.dtw_refinement",
                        )
                if not candidates:
                    raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "DTW could not construct a valid path around any coarse lag for the initial window.")
                candidates.sort(key=lambda item: (float(item.result.get("confidence") or 0.0), -float(item.result.get("dtw_mean_cost") or 1e9)), reverse=True)
                best_init = candidates[0]
                dtw_supported_intervals = [
                    (
                        float(best_init.scene_times.min()),
                        float(best_init.scene_times.max()),
                    )
                ]
                
                init_scene_t = scene.sample_times_sec[len(scene.sample_times_sec)//2] if scene.sample_times_sec.size else initial_window/2.0
                init_action_t = init_scene_t * best_init.result["action_time_per_scene_time"] + best_init.result["action_time_at_scene_zero_sec"]
                
                anchor_0 = (0.0, float(best_init.result["action_time_at_scene_zero_sec"]))
                anchor_1 = (float(initial_window), float(initial_window) * best_init.result["action_time_per_scene_time"] + best_init.result["action_time_at_scene_zero_sec"])
                anchors = [anchor_0, anchor_1]
                
                current_shift = init_action_t - init_scene_t
                
                import numpy as np
                mu = np.mean(scene.motion_energy)
                sigma = np.std(scene.motion_energy)
                min_floor = 0.05
                threshold = max(mu - request.min_motion_sigma * sigma, 0.1 * mu, min_floor)
                
                t_scan = request.checkpoint_interval_sec
                while t_scan < scene_meta.duration_sec - request.checkpoint_window_sec:
                    _check_cancelled(cancellation)
                    emit_stage(
                        "checkpoint_alignment", int(t_scan), int(scene_meta.duration_sec), "second",
                        64.0 + 22.0 * min(1.0, t_scan / scene_meta.duration_sec),
                        "sync.checkpoint_alignment",
                    )
                    found_valid = False
                    for step in range(4):
                        t_start = t_scan + step * 15.0
                        t_end = t_start + request.checkpoint_window_sec
                        if t_end > scene_meta.duration_sec:
                            break
                        scene_chk = _extract_motion_sequence(scene_meta, request.sample_fps, request.feature_max_side, lambda count: None, cancellation, t_start, t_end)
                        if np.mean(scene_chk.motion_energy) >= threshold:
                            found_valid = True
                            t_scan = t_start
                            break
                    if found_valid:
                        act_start = t_scan + current_shift - 5.0
                        act_end = t_scan + request.checkpoint_window_sec + current_shift + 5.0
                        act_start = max(0.0, act_start)
                        act_end = min(action_meta.duration_sec, act_end)
                        action_chk = _extract_motion_sequence(action_meta, request.sample_fps, request.feature_max_side, lambda count: None, cancellation, act_start, act_end)
                        
                        chk_config = dict(config)
                        chk_config["min_lag_sec"] = current_shift - 3.0
                        chk_config["max_lag_sec"] = current_shift + 3.0
                        chk_config["min_overlap_sec"] = min(3.0, (act_end - act_start) * 0.5)
                        chk_lags = _scan_lags(scene_chk, action_chk, chk_config, [], cancellation)
                        if chk_lags:
                            chk_cands = []
                            for lag in chk_lags[:3]:
                                for sq in (True, False):
                                    c = _align_at_lag(scene_chk, action_chk, lag, chk_config, sq, cancellation)
                                    if c is not None:
                                        chk_cands.append(c)
                            if chk_cands:
                                chk_cands.sort(key=lambda item: (float(item.result.get("confidence") or 0.0), -float(item.result.get("dtw_mean_cost") or 1e9)), reverse=True)
                                best_chk = chk_cands[0]
                                if best_chk.result["confidence"] > 0.3:
                                    mid_scene = scene_chk.sample_times_sec[len(scene_chk.sample_times_sec)//2] if scene_chk.sample_times_sec.size else t_scan + request.checkpoint_window_sec/2
                                    mid_act = mid_scene * best_chk.result["action_time_per_scene_time"] + best_chk.result["action_time_at_scene_zero_sec"]
                                    expected_act = mid_scene + current_shift
                                    if abs(mid_act - expected_act) < 1.0:
                                        anchors.append((mid_scene, mid_act))
                                        dtw_supported_intervals.append(
                                            (
                                                float(best_chk.scene_times.min()),
                                                float(best_chk.scene_times.max()),
                                            )
                                        )
                                        current_shift = mid_act - mid_scene
                    t_scan += request.checkpoint_interval_sec
                    
                anchors.sort(key=lambda x: x[0])
                output_dir = self._output_dir(request, pair)
                output_dir.mkdir(parents=True, exist_ok=True)
                scene_anchor_times = np.array([a[0] for a in anchors])
                action_anchor_times = np.array([a[1] for a in anchors])
                map_scene_times = scene_anchor_times
                map_action_times = action_anchor_times
                anchor_scene_times = tuple(float(value) for value in scene_anchor_times)
                
                best = best_init
                if isinstance(best.result.get("notes"), list):
                    best.result["notes"].append("Piecewise anchor DTW applied.")
                elif isinstance(best.result.get("notes"), tuple):
                    best.result["notes"] = best.result["notes"] + ("Piecewise anchor DTW applied.",)
                else:
                    best.result["notes"] = ["Piecewise anchor DTW applied."]
                    
                diagnostics = {
                    "frame_sync_map": str((output_dir / "frame_sync_map.csv").resolve()),
                }

            _check_cancelled(cancellation)
            emit_stage("build_frame_map", 0, scene_meta.frame_count, "frame", 88.0, "sync.build_frame_map")
            frame_sync_rows, frame_relation_rows, frame_map_metadata = _build_frame_map_artifacts(
                scene_meta,
                action_meta,
                map_scene_times,
                map_action_times,
                anchor_scene_times=anchor_scene_times,
            )
            frame_map_path = output_dir / "frame_sync_map.csv"
            frame_relations_path = output_dir / "frame_sync_relations.csv"
            frame_map_metadata_path = output_dir / "frame_sync_map_metadata.json"
            frame_map_metadata.update({
                "scene_video": str(scene_meta.path.resolve()),
                "action_video": str(action_meta.path.resolve()),
                "scene_frame_count": scene_meta.frame_count,
                "action_frame_count": action_meta.frame_count,
                "scene_fps_metadata": scene_meta.fps,
                "action_fps_metadata": action_meta.fps,
                "alignment_status": best.result.get("status", "unknown"),
                "alignment_confidence": best.result.get("confidence"),
                "alignment_ambiguity_reason": best.result.get("ambiguity_reason", ""),
                "scene_path_coverage": best.result.get("scene_path_coverage"),
                "action_path_coverage": best.result.get("action_path_coverage"),
                "dtw_supported_scene_intervals_sec": [
                    {"start_sec": start, "end_sec": end}
                    for start, end in sorted(dtw_supported_intervals)
                ],
                "dtw_supported_scene_start_sec": min(start for start, _ in dtw_supported_intervals),
                "dtw_supported_scene_end_sec": max(end for _, end in dtw_supported_intervals),
                "review_required_when": ["alignment_status_not_ok", "time_map_status_extrapolated", "dtw_support_status_extrapolated", "mapping_status_out_of_range"],
            })
            alignment_review_required = str(best.result.get("status", "")).casefold() != "ok"
            for row in frame_sync_rows:
                source_pts_sec = float(row["scene_pts_us"]) / 1_000_000.0
                row["dtw_support_status"] = (
                    "SUPPORTED"
                    if any(start <= source_pts_sec <= end for start, end in dtw_supported_intervals)
                    else "EXTRAPOLATED"
                )
                row["alignment_status"] = str(best.result.get("status", "unknown"))
                row["alignment_confidence"] = best.result.get("confidence", "")
                row["review_required"] = bool(
                    row.get("review_required")
                    or alignment_review_required
                    or row["dtw_support_status"] == "EXTRAPOLATED"
                )
            for row in frame_relation_rows:
                source_pts_sec = float(row["scene_pts_us"]) / 1_000_000.0
                row["dtw_support_status"] = (
                    "SUPPORTED"
                    if any(start <= source_pts_sec <= end for start, end in dtw_supported_intervals)
                    else "EXTRAPOLATED"
                )
                row["alignment_status"] = str(best.result.get("status", "unknown"))
                row["alignment_confidence"] = best.result.get("confidence", "")
                row["review_required"] = bool(
                    row.get("review_required")
                    or alignment_review_required
                    or row["dtw_support_status"] == "EXTRAPOLATED"
                )
            _check_cancelled(cancellation)
            emit_stage("write_frame_map", 0, 2, "file", 94.0, "sync.write_frame_map")
            _write_csv(frame_map_path, frame_sync_rows)
            emit_stage("write_frame_map", 1, 2, "file", 96.0, "sync.write_frame_map")
            _write_csv(frame_relations_path, frame_relation_rows)
            emit_stage("write_frame_map", 2, 2, "file", 98.0, "sync.write_frame_map")
            frame_map_metadata_path.write_text(
                json.dumps(frame_map_metadata, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            diagnostics.update({
                "frame_sync_map": str(frame_map_path.resolve()),
                "frame_sync_relations": str(frame_relations_path.resolve()),
                "frame_sync_map_metadata": str(frame_map_metadata_path.resolve()),
            })

            result_payload = dict(best.result)
            result_payload.update({
                "project_id": request.project_id,
                "recording_id": request.recording_id,
                "frame_index_base": 0,
                "time_unit": "sec",
                "coordinate_space": "scene_time_to_action_time",
                "output_dir": str(output_dir.resolve()),
                "diagnostic_files": diagnostics,
            })
            notes = list(result_payload.get("notes") or [])
            notes.append(
                "Frame timing uses per-video presentation timestamps. "
                f"scene={frame_map_metadata['scene_timing_source']}; "
                f"action={frame_map_metadata['action_timing_source']}."
            )
            result_payload["notes"] = notes
                
            result = SyncAlignmentResultDTO.model_validate(result_payload)
            (output_dir / "alignment_result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
            emit_stage("completed", 1, 1, "result", 100.0, "sync.completed")
            return result
        except HeadGazeError:
            raise
        except Exception as exc:
            raise HeadGazeError(ErrorCode.INTERNAL_ERROR, f"Alignment failed: {exc}") from exc

    @staticmethod
    def _motion_rows(sequence: _MotionSequence) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for index in range(sequence.sample_times_sec.size):
            row: dict[str, Any] = {
                "sample_index": index,
                "time_sec": float(sequence.sample_times_sec[index]),
                "frame_index": int(sequence.sample_frame_indices[index]),
                "sharpness": float(sequence.sharpness[index]),
                "motion_energy": float(sequence.motion_energy[index]),
            }
            for feature_index, name in enumerate(FEATURE_NAMES):
                row[f"{name}_raw"] = float(sequence.features_raw[index, feature_index])
                row[f"{name}_z"] = float(sequence.features_norm[index, feature_index])
            rows.append(row)
        return rows

    def _timing_cache_dir(self, pair: SyncVideoPairDTO) -> Path:
        return self._store.recording_path(pair.project_id, pair.recording_id) / "derived" / "media_cache"

    def _output_dir(self, request: RunSyncAlignmentRequest, pair: SyncVideoPairDTO) -> Path:
        self._store.prepare_project_derived_runs(pair.project_id)
        recording_root = self._store.project_derived_runs_recording_dir(
            pair.project_id, pair.recording_id
        )
        if request.output_dir:
            path = Path(request.output_dir).expanduser().resolve()
            try:
                path.relative_to(recording_root.resolve())
            except ValueError as exc:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Alignment output must be inside this project's recording derived-runs directory.",
                ) from exc
            return path
        # Keep formal recordings and raw source data immutable.  All new
        # project-associated synchronization output lives under the canonical
        # project package.
        return self._store.project_derived_runs_recording_path(
            pair.project_id,
            pair.recording_id,
            "sync",
            request.method,
        )

    def prepare_frame_sync_confirmation(
        self,
        *,
        project_id: str,
        recording_id: str,
        action_time_per_scene_time: Any,
        action_time_at_scene_zero_sec: Any,
        output_dir: str | None,
        diagnostic_files: Any,
        frame_sync_map_error: str | None,
    ) -> ConfirmedSyncArtifacts:
        """Write the confirmed frame map into a new ``confirmed_*`` directory.

        Either copies the selected validated map (when the time map is unchanged)
        or builds an edited affine map from the videos.  Validation runs before
        the target directory is created, and ``alignment_result.json`` is left
        for :meth:`write_confirmed_alignment_result` so the result is published
        last.  Errors are raised as ``ValueError``/``OSError``/``TypeError``
        or ``HeadGazeError`` for the bridge to map.
        """
        alpha = float(action_time_per_scene_time)
        beta = float(action_time_at_scene_zero_sec)
        if not math.isfinite(alpha) or alpha <= 0 or not math.isfinite(beta):
            raise ValueError("The confirmed time map must have finite offset and positive scale.")
        # Validate project/recording identity using the normal store boundary.
        self._store.recording_path(project_id, recording_id)
        runs_root = self._store.prepare_project_derived_runs(project_id)
        if runs_root is None:
            raise ValueError("No project derived-runs directory is available.")
        target = runs_root / recording_id / "sync" / f"confirmed_{uuid4().hex[:12]}"
        original = None
        if output_dir:
            original_path = Path(output_dir) / "alignment_result.json"
            if original_path.is_file():
                original = json.loads(original_path.read_text(encoding="utf-8"))
        unchanged = bool(original) and all(
            original.get(key) == value
            for key, value in (
                ("project_id", project_id),
                ("recording_id", recording_id),
                ("action_time_per_scene_time", action_time_per_scene_time),
                ("action_time_at_scene_zero_sec", action_time_at_scene_zero_sec),
            )
        )
        source_map = resolve_declared_frame_sync_map_path(diagnostic_files, output_dir)
        if frame_sync_map_error:
            raise ValueError(frame_sync_map_error)
        # Validate before making any confirmation artifact visible.
        if unchanged and source_map is not None:
            load_frame_sync_map(source_map)
        target.mkdir(parents=True, exist_ok=False)
        diagnostics = dict(diagnostic_files)
        if unchanged and source_map is not None:
            for key, name in (
                ("frame_sync_map", "frame_sync_map.csv"),
                ("frame_sync_relations", "frame_sync_relations.csv"),
                ("frame_sync_map_metadata", "frame_sync_map_metadata.json"),
            ):
                source = source_map if key == "frame_sync_map" else source_map.parent / name
                if source.is_file():
                    shutil.copy2(source, target / name)
                    diagnostics[key] = str(target / name)
        else:
            pair = self.get_video_pair(GetSyncVideoPairRequest(
                project_id=project_id, recording_id=recording_id,
            ))
            if pair.action is None or pair.availability != "available":
                raise ValueError("Both videos must be readable to save an edited frame map.")
            timing_cache = self._timing_cache_dir(pair)
            scene_meta = _load_video_meta(Path(pair.scene.local_video_path), cache_dir=timing_cache)
            action_meta = _load_video_meta(Path(pair.action.local_video_path), cache_dir=timing_cache)
            scene_times = [scene_meta.frame_times_sec[0], scene_meta.duration_sec]
            action_times = [alpha * t + beta for t in scene_times]
            rows, relations, metadata = _build_frame_map_artifacts(
                scene_meta, action_meta, scene_times, action_times,
            )
            metadata["confirmation_method"] = "user_selected_affine_alignment"
            _write_csv(target / "frame_sync_map.csv", rows)
            _write_csv(target / "frame_sync_relations.csv", relations)
            (target / "frame_sync_map_metadata.json").write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            for key in ("frame_sync_map", "frame_sync_relations", "frame_sync_map_metadata"):
                diagnostics[key] = str(target / (key + (".json" if key.endswith("metadata") else ".csv")))
        fields = describe_frame_sync_map(diagnostics, str(target))
        if not fields["frame_sync_map_declared"] or fields["frame_sync_map_error"]:
            raise ValueError(fields["frame_sync_map_error"] or "The confirmed CSV was not generated.")
        return ConfirmedSyncArtifacts(
            output_dir=str(target),
            diagnostic_files=diagnostics,
            frame_sync_map_fields=fields,
        )

    @staticmethod
    def write_confirmed_alignment_result(output_dir: str, payload: dict[str, Any]) -> None:
        """Publish ``alignment_result.json`` into a confirmed sync directory."""
        (Path(output_dir) / "alignment_result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
        )
