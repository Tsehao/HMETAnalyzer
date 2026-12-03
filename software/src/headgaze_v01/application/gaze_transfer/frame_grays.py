"""Small grayscale copies of video frames, computed once per decoded frame.

Two consumers need downscaled grayscale frames: the keyframe LK tracker
(``keyframe_flow_max_side``, 720 px) and the frame-quality gates (320 px).
Both used to convert the full-resolution BGR frame themselves, several times
per frame, and the tracker re-read frames the reader had already passed.

``flow_gray`` and ``quality_gray`` keep the exact resize rules those consumers
used, so a value taken from ``GrayFrameStore`` is identical to one computed
on demand. The store is filled by the frame reader's observer for every frame
it decodes, including frames it would otherwise skip or discard.
"""

from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from typing import Optional

import cv2
import numpy as np

QUALITY_MAX_SIDE = 320


def to_gray(image: np.ndarray) -> np.ndarray:
    """Full-resolution grayscale (a no-op for single-channel input)."""
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image


def flow_gray(gray: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    """The LK tracker's downscale: at most ``max_side`` (floor 32 px), never upscaled."""
    height, width = gray.shape[:2]
    scale = min(1.0, max(float(max_side), 32.0) / max(width, height, 1))
    if scale < 1.0:
        gray = cv2.resize(
            gray,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return gray, scale


def quality_gray(gray: np.ndarray, max_side: int = QUALITY_MAX_SIDE) -> np.ndarray:
    """The quality gates' downscale: longest side at most ``max_side`` (0 keeps the size)."""
    height, width = gray.shape[:2]
    if max_side > 0 and max(height, width) > max_side:
        scale = max_side / max(height, width)
        gray = cv2.resize(
            gray,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return gray


class GrayFrameStore:
    """Bounded, thread-safe store of (flow gray, flow scale, quality gray) per video frame.

    Written by reader threads, read by the mapping thread. Entries are dropped
    oldest-decoded first once a video holds more than ``limit_per_video``
    frames; a missing entry only means the caller falls back to reading the
    frame, never a different value.
    """

    def __init__(self, flow_max_side: int, limit_per_video: int) -> None:
        self.flow_max_side = int(flow_max_side)
        self.limit = max(0, int(limit_per_video))
        self._lock = Lock()
        self._frames: dict[str, OrderedDict[int, tuple[np.ndarray, float, np.ndarray]]] = {}
        self.puts = 0
        self.flow_hits = 0
        self.quality_hits = 0

    def observer(self, path_key: str):
        """Return the callback a frame reader calls with (frame index, BGR frame)."""

        def observe(frame_index: int, frame: Optional[np.ndarray]) -> None:
            if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0 or self.limit <= 0:
                return
            gray = to_gray(frame)
            flow, scale = flow_gray(gray, self.flow_max_side)
            small = quality_gray(gray)
            with self._lock:
                frames = self._frames.setdefault(path_key, OrderedDict())
                frames[int(frame_index)] = (flow, float(scale), small)
                frames.move_to_end(int(frame_index))
                while len(frames) > self.limit:
                    frames.popitem(last=False)
                self.puts += 1

        return observe

    def flow(self, path_key: str, frame_index: int, max_side: int) -> Optional[tuple[np.ndarray, float]]:
        if int(max_side) != self.flow_max_side:
            return None
        with self._lock:
            entry = self._frames.get(path_key, {}).get(int(frame_index))
            if entry is None:
                return None
            self.flow_hits += 1
            return entry[0], entry[1]

    def quality(self, path_key: str, frame_index: int) -> Optional[np.ndarray]:
        with self._lock:
            entry = self._frames.get(path_key, {}).get(int(frame_index))
            if entry is None:
                return None
            self.quality_hits += 1
            return entry[2]

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()
