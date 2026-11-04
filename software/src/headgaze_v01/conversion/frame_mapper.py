from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import numpy as np
import numpy.typing as npt

from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.enums import FrameMappingMethod

@dataclass(frozen=True)
class FrameTimeline:
    frame_indices: npt.NDArray[np.int64]
    timestamps_ms: npt.NDArray[np.int64]
    scene_frame_0_ms: int
    last_frame_end_ms: Optional[int]
    boundary_source: str

def build_frame_timeline(
    video_timestamp_csv_path: Path,
    media_duration_s: Optional[float] = None,
) -> FrameTimeline:
    if not video_timestamp_csv_path.exists():
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"video_timestamp.csv not found at '{video_timestamp_csv_path}'",
        )

    # Read CSV
    try:
        data = np.genfromtxt(
            video_timestamp_csv_path,
            delimiter=",",
            skip_header=1,
            dtype=np.int64,
        )
    except Exception as e:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_READABLE,
            f"Failed to parse video_timestamp.csv: {e}",
        ) from e

    if data.ndim == 1:
        data = data.reshape(1, -1)

    if data.shape[1] < 2:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "video_timestamp.csv must contain at least 2 columns (timestamp, frame_index)",
        )

    timestamps_ms = data[:, 0]
    frame_indices = data[:, 1]

    # Validate frame indices contiguous from 0
    if len(frame_indices) == 0:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "video_timestamp.csv contains 0 frame rows",
        )

    if frame_indices[0] != 0:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            f"First frame index in video_timestamp.csv must be 0, got {frame_indices[0]}",
        )

    index_diffs = np.diff(frame_indices)
    if not np.all(index_diffs == 1):
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "Frame indices in video_timestamp.csv must be contiguous (0, 1, 2, ...)",
        )

    # Validate non-decreasing timestamps
    ts_diffs = np.diff(timestamps_ms)
    if not np.all(ts_diffs >= 0):
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "Timestamps in video_timestamp.csv must be non-decreasing",
        )

    scene_frame_0_ms = int(timestamps_ms[0])
    
    last_frame_end_ms: Optional[int] = None
    boundary_source = "median_frame_interval"
    if media_duration_s and media_duration_s > 0:
        last_frame_end_ms = scene_frame_0_ms + int(media_duration_s * 1000)
        boundary_source = "media_duration"
    elif len(timestamps_ms) > 1:
        median_dt = int(np.median(ts_diffs))
        last_frame_end_ms = int(timestamps_ms[-1]) + max(1, median_dt)

    return FrameTimeline(
        frame_indices=frame_indices,
        timestamps_ms=timestamps_ms,
        scene_frame_0_ms=scene_frame_0_ms,
        last_frame_end_ms=last_frame_end_ms,
        boundary_source=boundary_source,
    )

def map_gaze_timestamps_to_frames(
    gaze_timestamps_ms: npt.NDArray[np.int64],
    timeline: FrameTimeline,
) -> tuple[npt.NDArray[np.object_], npt.NDArray[np.object_], npt.NDArray[np.object_], npt.NDArray[np.object_], npt.NDArray[np.object_]]:
    """
    Vectorized interval frame mapping.
    Returns: (scene_frame_indices, scene_frame_timestamps_ms, scene_frame_times_us, mapping_methods, residual_us)
    """
    n_samples = len(gaze_timestamps_ms)
    
    mapped_indices = np.full(n_samples, None, dtype=object)
    mapped_ts_ms = np.full(n_samples, None, dtype=object)
    mapped_time_us = np.full(n_samples, None, dtype=object)
    mapping_methods = np.full(n_samples, FrameMappingMethod.UNMAPPED.value, dtype=object)
    residual_us = np.full(n_samples, None, dtype=object)

    if len(timeline.timestamps_ms) == 0:
        return mapped_indices, mapped_ts_ms, mapped_time_us, mapping_methods, residual_us

    # Intervals: searchsorted side='right' - 1
    raw_idx = np.searchsorted(timeline.timestamps_ms, gaze_timestamps_ms, side="right") - 1

    valid_mask = (raw_idx >= 0) & (raw_idx < len(timeline.timestamps_ms))
    if timeline.last_frame_end_ms is not None:
        valid_mask = valid_mask & (gaze_timestamps_ms <= timeline.last_frame_end_ms)

    for i in np.where(valid_mask)[0]:
        idx = raw_idx[i]
        f_idx = int(timeline.frame_indices[idx])
        f_ts = int(timeline.timestamps_ms[idx])
        f_time_us = (f_ts - timeline.scene_frame_0_ms) * 1000
        res_us = (int(gaze_timestamps_ms[i]) - f_ts) * 1000

        mapped_indices[i] = f_idx
        mapped_ts_ms[i] = f_ts
        mapped_time_us[i] = f_time_us
        mapping_methods[i] = FrameMappingMethod.VIDEO_TIMESTAMP_INTERVAL.value
        residual_us[i] = res_us

    return mapped_indices, mapped_ts_ms, mapped_time_us, mapping_methods, residual_us
