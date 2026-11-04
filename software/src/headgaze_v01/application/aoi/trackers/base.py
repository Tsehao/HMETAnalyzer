"""Base protocol and capability models for video object trackers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterator, Optional, Protocol
import numpy as np


@dataclass(frozen=True)
class TrackerCapabilities:
    tracker_id: str
    display_name: str
    backend: str
    checkpoint: Optional[str]
    model_version: Optional[str]
    device: Optional[str]
    supports_backward: bool
    supports_multi_object: bool
    reason: Optional[str] = None


class TrackedFrameResult:
    def __init__(
        self,
        frame_idx: int,
        aoi_masks: dict[str, Optional[np.ndarray]],
        model_scores: Optional[dict[str, Optional[float]]] = None,
        frame_time_us: Optional[int] = None,
        frame_pts: Optional[int] = None,
    ) -> None:
        self.frame_idx = frame_idx
        self.aoi_masks = aoi_masks  # aoi_id -> mask (H, W) or None
        self.model_scores = model_scores or {}
        self.frame_time_us = frame_time_us
        self.frame_pts = frame_pts


class VideoObjectTracker(Protocol):
    @property
    def capabilities(self) -> TrackerCapabilities:
        ...

    def initialize(
        self,
        video_path: str,
        anchor_frame: int,
        initial_masks: dict[str, np.ndarray],
    ) -> None:
        """
        Initialize the tracker with a video source, anchor frame, and initial masks.
        initial_masks maps aoi_id -> 2D binary uint8 mask (H, W).
        """
        ...

    def propagate(
        self,
        start_frame: int,
        end_frame: int,
        direction: str = "forward",
        progress: Optional[Callable[[int, int], None]] = None,
        cancellation: Optional[object] = None,
    ) -> Iterator[TrackedFrameResult]:
        """
        Propagate masks sequentially from start_frame to end_frame.
        Yields TrackedFrameResult for each frame.
        """
        ...

    def reset(self) -> None:
        """Clear GPU/memory context and tracker state."""
        ...
