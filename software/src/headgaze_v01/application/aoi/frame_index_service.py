"""Service for generating and accessing exact frame indices from scene videos."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.media_probe import probe_media_file
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


class FrameIndexService:
    _SCENE_VIDEO_RELATIVE_PATHS = (
        # Current import packages keep immutable source files here.
        "source/sceneview.mp4",
        "source/scene_video.mp4",
        "source/scene.mp4",
        # Keep compatibility with early/hand-created recording packages.
        "raw/sceneview.mp4",
        "raw/scene_video.mp4",
        "raw/scene.mp4",
        "sceneview.mp4",
        "scene_video.mp4",
        "scene.mp4",
    )

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store
        self._index_lock_guard = threading.Lock()
        self._index_locks: dict[tuple[str, str], threading.Lock] = {}

    def _index_lock(self, project_id: str, recording_id: str) -> threading.Lock:
        key = (str(project_id), str(recording_id))
        with self._index_lock_guard:
            return self._index_locks.setdefault(key, threading.Lock())

    def locate_scene_video(self, project_id: str, recording_id: str) -> Path:
        """Return the canonical scene video path for an imported recording.

        Imports currently commit source media under ``source/`` while older
        packages used ``raw/`` or the recording root.  Tracking and frame
        indexing must resolve the same path as sync preview instead of each
        layer assuming a different layout.
        """
        rec_path = self._store.recording_path(project_id, recording_id)
        for relative_path in self._SCENE_VIDEO_RELATIVE_PATHS:
            candidate = rec_path / relative_path
            if candidate.is_file():
                return candidate
        # Preserve support for custom packages with a differently named root
        # MP4 while keeping deterministic selection.
        for candidate in sorted(rec_path.glob("*.mp4")):
            if candidate.is_file():
                return candidate
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"No scene video found for recording '{recording_id}'.",
        )

    def ensure_frame_index(self, project_id: str, recording_id: str) -> Path:
        rec_path = self._store.recording_path(project_id, recording_id)
        frames_parquet = rec_path / "derived" / "aoi" / "frames.parquet"
        if frames_parquet.exists():
            return frames_parquet
        # AOI, Review, and Event can request the first frame concurrently.  A
        # per-recording lock prevents duplicate ffprobe/table construction and
        # both workers writing the same temporary parquet file.
        with self._index_lock(project_id, recording_id):
            if frames_parquet.exists():
                return frames_parquet
            return self._build_frame_index(project_id, recording_id)

    def _build_frame_index(self, project_id: str, recording_id: str) -> Path:
        """
        Ensure frames.parquet exists in recording's aoi/ directory.
        If missing, generates it from probing the recording scene video.
        """
        rec_path = self._store.recording_path(project_id, recording_id)
        aoi_dir = rec_path / "derived" / "aoi"
        aoi_dir.mkdir(parents=True, exist_ok=True)
        frames_parquet = aoi_dir / "frames.parquet"

        if frames_parquet.exists():
            return frames_parquet

        # Locate scene video in the same layout used by sync preview/import.
        raw_video = self.locate_scene_video(project_id, recording_id)

        info = probe_media_file(raw_video)
        fps = info.fps if (info.fps and info.fps > 0) else 30.0
        total_frames = info.total_frames if (info.total_frames and info.total_frames > 0) else int(info.duration_s * fps)
        if total_frames <= 0:
            total_frames = 1

        rec_ids = [recording_id] * total_frames
        frame_indices = list(range(total_frames))
        timestamps = [i / fps for i in range(total_frames)]
        valid_flags = [True] * total_frames

        table = pa.Table.from_arrays(
            [
                pa.array(rec_ids, type=pa.string()),
                pa.array(frame_indices, type=pa.int64()),
                pa.array(timestamps, type=pa.float64()),
                pa.array(valid_flags, type=pa.bool_()),
            ],
            names=["recording_id", "frame_idx", "timestamp", "is_valid_frame"],
        )

        tmp_file = aoi_dir / "frames.parquet.tmp"
        pq.write_table(table, tmp_file)
        os.replace(tmp_file, frames_parquet)
        return frames_parquet

    def get_frame_count(self, project_id: str, recording_id: str) -> int:
        # A cached index is not sufficient evidence that the source media is
        # still available; tracking must never proceed against a stale cache.
        self.locate_scene_video(project_id, recording_id)
        frames_file = self.ensure_frame_index(project_id, recording_id)
        table = pq.read_table(frames_file, columns=["frame_idx"])
        return table.num_rows
