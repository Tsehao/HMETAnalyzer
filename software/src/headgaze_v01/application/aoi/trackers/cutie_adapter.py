"""Truthful capability boundary for the official Cutie runtime."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Callable, Iterator, Optional
import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.trackers.base import (
    TrackerCapabilities,
    TrackedFrameResult,
    VideoObjectTracker,
)
from headgaze_v01.application.aoi.trackers.cutie_runtime_options import CutieRuntimeOptions


class CutieAdapter(VideoObjectTracker):
    """Adapter shell that never substitutes simulated masks for real Cutie output.

    A real bridge is only created from an explicit runtime provider. Keeping this
    boundary strict prevents an installed checkpoint without its official runtime
    from being presented to researchers as a completed model run.
    """

    def __init__(
        self,
        checkpoint_path: Optional[str] = None,
        device: Optional[str] = None,
        runtime_provider: Optional[object] = None,
        runtime_error: Optional[str] = None,
        *,
        runtime_resolver: Optional[Callable[[], tuple[Optional[object], Optional[str]]]] = None,
    ) -> None:
        self._checkpoint_path = checkpoint_path
        self._device = device
        self._bound_provider = runtime_provider
        self._bound_error = runtime_error
        # Called once, on first access to the runtime, to probe the official
        # runtime and build its provider. Cleared after it has run.
        self._runtime_resolver = runtime_resolver
        self._runtime_lock = threading.Lock()
        self._video_path: Optional[str] = None
        self._anchor_frame: int = 0
        self._initial_masks: dict[str, np.ndarray] = {}
        self._is_initialized: bool = False
        self._model = None
        self._processor = None

    def _resolve_runtime(self) -> None:
        with self._runtime_lock:
            resolver = self._runtime_resolver
            if resolver is None:
                return
            self._bound_provider, self._bound_error = resolver()
            self._runtime_resolver = None

    @property
    def _runtime_provider(self) -> Optional[object]:
        self._resolve_runtime()
        return self._bound_provider

    @property
    def _runtime_error(self) -> Optional[str]:
        self._resolve_runtime()
        return self._bound_error

    @property
    def capabilities(self) -> TrackerCapabilities:
        checkpoint = self._checkpoint_path
        if not checkpoint:
            return self._unavailable("Cutie checkpoint is not configured.")
        if not Path(checkpoint).is_file():
            return self._unavailable(f"Cutie checkpoint does not exist: {checkpoint}")
        runtime_provider = self._runtime_provider
        if runtime_provider is None:
            reason = "Official Cutie runtime bridge is not configured."
            runtime_error = self._runtime_error
            if runtime_error:
                reason = f"Official Cutie runtime import failed: {runtime_error}"
            return self._unavailable(reason)
        return TrackerCapabilities(
            tracker_id="cutie",
            display_name="Cutie",
            backend="REAL",
            checkpoint=checkpoint,
            model_version="Cutie v1.0",
            device=self._device or "auto",
            supports_backward=True,
            supports_multi_object=True,
        )

    def _unavailable(self, reason: str) -> TrackerCapabilities:
        return TrackerCapabilities(
            tracker_id="cutie",
            display_name="Cutie",
            backend="UNAVAILABLE",
            checkpoint=self._checkpoint_path,
            model_version="Cutie v1.0",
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
                capability.reason or "Cutie runtime is unavailable.",
            )
        self.reset()
        try:
            self._runtime_provider.initialize(video_path, anchor_frame, initial_masks)
        except Exception:
            self.reset()
            raise
        self._video_path = video_path
        self._anchor_frame = anchor_frame
        self._initial_masks = {k: v.copy() for k, v in initial_masks.items()}
        self._is_initialized = True

    def configure_runtime(self, options: CutieRuntimeOptions) -> None:
        """Configure the official Cutie provider before the next run."""
        if not isinstance(options, CutieRuntimeOptions):
            raise TypeError("Cutie runtime options must be CutieRuntimeOptions")
        if self._runtime_provider is not None:
            configure = getattr(self._runtime_provider, "configure_runtime", None)
            if callable(configure):
                configure(options)

    def discard_untrusted_memory(self) -> None:
        """Forward quality-triggered memory rollback to the official provider."""
        if self._runtime_provider is None:
            return
        discard = getattr(self._runtime_provider, "discard_untrusted_memory", None)
        if callable(discard):
            discard()

    def set_memory_update_allowed(self, allowed: bool) -> None:
        """Forward the automatic memory-write policy to the official provider."""
        if self._runtime_provider is None:
            return
        set_allowed = getattr(self._runtime_provider, "set_memory_update_allowed", None)
        if callable(set_allowed):
            set_allowed(allowed)

    def reanchor(self, frame_idx: int, anchor_masks: dict[str, np.ndarray]) -> None:
        """Forward an independently validated AOI reanchor to Cutie."""
        if self._runtime_provider is None:
            raise HeadGazeError(ErrorCode.TRACKER_INIT_FAILED, "Cutie provider is not configured.")
        reanchor = getattr(self._runtime_provider, "reanchor", None)
        if callable(reanchor):
            reanchor(frame_idx, anchor_masks)
            return
        self.set_memory_update_allowed(True)

    def propagate(
        self,
        start_frame: int,
        end_frame: int,
        direction: str = "forward",
        progress: Optional[Callable[[int, int], None]] = None,
        cancellation: Optional[object] = None,
    ) -> Iterator[TrackedFrameResult]:
        if not self._is_initialized:
            raise RuntimeError("CutieAdapter has not been initialized with anchor masks.")

        yield from self._runtime_provider.propagate(
            start_frame,
            end_frame,
            direction=direction,
            progress=progress,
            cancellation=cancellation,
        )

    def reset(self) -> None:
        self._video_path = None
        self._anchor_frame = 0
        self._initial_masks = {}
        self._is_initialized = False
        if self._runtime_provider is not None:
            self._runtime_provider.reset()
