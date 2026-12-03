"""Video metadata, frame readers and the per-run frame cache."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from threading import (
    Condition,
    Thread,
)
from typing import (
    Any,
    Optional,
)
import cv2
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer.frame_grays import GrayFrameStore
from headgaze_v01.application.gaze_transfer.models import VideoMeta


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

    def __init__(
        self,
        path: Path,
        read_ahead: int = 0,
        hw_accel: bool = False,
        gray_store: Optional[GrayFrameStore] = None,
    ) -> None:
        self.path = path
        # With a gray store every decoded frame, including frames that are only
        # passed over, is reduced once to its small grayscale copies before it
        # is handed out, so trackers never have to seek back for them.
        self._observe = gray_store.observer(str(path)) if gray_store is not None else None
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
            if self.next_frame_index < frame_index and self._observe is None:
                if not self.capture.grab():
                    return None
                self.frames_grabbed += 1
            else:
                ok, decoded = self.capture.read()
                if not ok:
                    return None
                self.frames_decoded += 1
                if self._observe is not None:
                    self._observe(self.next_frame_index, decoded)
                if self.next_frame_index == frame_index:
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
                if store or self._observe is not None:
                    ok, decoded = capture.read()
                    if ok and self._observe is not None:
                        # Observed before the frame becomes visible to readers.
                        self._observe(index, decoded)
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


_FRAME_READER_DEFAULTS: dict[str, Any] = {"read_ahead": 0, "hw_accel": False, "gray_store": None}


def active_gray_store() -> Optional[GrayFrameStore]:
    """The current run's gray store; the pipeline sets it for one run, otherwise None."""
    store = _FRAME_READER_DEFAULTS.get("gray_store")
    return store if isinstance(store, GrayFrameStore) else None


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
