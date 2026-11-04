"""Truthful capability boundary for the official XMem runtime."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterator, Optional

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.trackers.base import (
    TrackerCapabilities,
    TrackedFrameResult,
    VideoObjectTracker,
)


class XMemAdapter(VideoObjectTracker):
    """XMem adapter that requires an explicit real-runtime provider."""

    def __init__(
        self,
        checkpoint_path: Optional[str] = None,
        device: Optional[str] = None,
        runtime_provider: Optional[object] = None,
    ) -> None:
        self._checkpoint_path = checkpoint_path
        self._device = device
        self._runtime_provider = runtime_provider
        self._is_initialized = False

    @property
    def capabilities(self) -> TrackerCapabilities:
        checkpoint = self._checkpoint_path
        if not checkpoint:
            return self._unavailable("XMem checkpoint is not configured.")
        if not Path(checkpoint).is_file():
            return self._unavailable(f"XMem checkpoint does not exist: {checkpoint}")
        if self._runtime_provider is None:
            return self._unavailable("Official XMem runtime bridge is not configured.")
        return TrackerCapabilities(
            tracker_id="xmem",
            display_name="XMem",
            backend="REAL",
            checkpoint=checkpoint,
            model_version="XMem v1.0",
            device=self._device or "auto",
            supports_backward=True,
            supports_multi_object=True,
        )

    def _unavailable(self, reason: str) -> TrackerCapabilities:
        return TrackerCapabilities(
            tracker_id="xmem",
            display_name="XMem",
            backend="UNAVAILABLE",
            checkpoint=self._checkpoint_path,
            model_version="XMem v1.0",
            device=self._device,
            supports_backward=True,
            supports_multi_object=True,
            reason=reason,
        )

    def initialize(
        self,
        video_path: str,
        anchor_frame: int,
        initial_masks: dict[str, np.ndarray],
    ) -> None:
        capability = self.capabilities
        if capability.backend != "REAL":
            raise HeadGazeError(
                ErrorCode.TRACKER_UNAVAILABLE,
                capability.reason or "XMem runtime is unavailable.",
            )
        self._runtime_provider.initialize(video_path, anchor_frame, initial_masks)
        self._is_initialized = True

    def propagate(
        self,
        start_frame: int,
        end_frame: int,
        direction: str = "forward",
        progress: Optional[Callable[[int, int], None]] = None,
        cancellation: Optional[object] = None,
    ) -> Iterator[TrackedFrameResult]:
        if not self._is_initialized:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "XMem is not initialized.")
        yield from self._runtime_provider.propagate(
            start_frame,
            end_frame,
            direction=direction,
            progress=progress,
            cancellation=cancellation,
        )

    def reset(self) -> None:
        self._is_initialized = False
        if self._runtime_provider is not None:
            self._runtime_provider.reset()
