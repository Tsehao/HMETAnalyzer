"""Explicit tracker construction and truthful capability discovery."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
import os
from pathlib import Path
import threading
from typing import Callable, Mapping, Optional

from headgaze_v01.application.asset_paths import asset_path
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_CUTIE_BASE,
    ASSET_KEY_CUTIE_SMALL,
    ASSET_KEY_XMEM,
)
from headgaze_v01.application.aoi.trackers.base import TrackerCapabilities, VideoObjectTracker
from headgaze_v01.application.aoi.trackers.cutie_adapter import CutieAdapter
from headgaze_v01.application.aoi.trackers.xmem_adapter import XMemAdapter
from headgaze_v01.application.aoi.trackers.official_runtime import (
    OfficialCutieRuntimeProvider,
    OfficialXMemRuntimeProvider,
    runtime_import_error,
)


@dataclass(frozen=True)
class TrackingRuntimeConfig:
    cutie_checkpoint: Optional[str] = None
    xmem_checkpoint: Optional[str] = None
    device: Optional[str] = None
    cutie_runtime_provider: Optional[object] = None
    xmem_runtime_provider: Optional[object] = None

    @classmethod
    def from_environment(
        cls,
        overrides: Optional[Mapping[str, str]] = None,
    ) -> "TrackingRuntimeConfig":
        """Resolve opt-in runtime paths without depending on the launch cwd.

        ``overrides`` carries verified settings import links; a linked path is
        used verbatim (no bundled-candidate fallback), so a moved file surfaces
        as the configured checkpoint missing instead of a silent lineage swap.
        """
        links = dict(overrides or {})
        trackers = asset_path("checkpoints", "trackers")
        cutie_candidates = (
            trackers / "cutie" / "cutie-small-mega.pth",
            trackers / "cutie" / "cutie-base-mega.pth",
        )
        xmem_candidates = (trackers / "xmem" / "XMem.pth",)

        def resolve(
            env_name: str,
            candidates: tuple[Path, ...],
            linked_keys: tuple[str, ...] = (),
        ) -> Optional[str]:
            for linked_key in linked_keys:
                linked = str(links.get(linked_key, "") or "").strip()
                if linked:
                    return str(Path(linked).expanduser().resolve())
            configured = os.environ.get(env_name)
            if configured:
                return str(Path(configured).expanduser().resolve())
            for candidate in candidates:
                if candidate.is_file():
                    return str(candidate.resolve())
            return None

        return cls(
            cutie_checkpoint=resolve(
                "HMET_CUTIE_CHECKPOINT",
                cutie_candidates,
                linked_keys=(ASSET_KEY_CUTIE_SMALL, ASSET_KEY_CUTIE_BASE),
            ),
            xmem_checkpoint=resolve(
                "HMET_XMEM_CHECKPOINT",
                xmem_candidates,
                linked_keys=(ASSET_KEY_XMEM,),
            ),
            device=os.environ.get("HMET_TRACKER_DEVICE"),
        )


RuntimeResolution = tuple[Optional[object], Optional[str]]


class _LazyRuntime:
    """Runs one official-runtime resolution on first use and reuses its result.

    The import probe (which pulls torch/Cutie/XMem in) must not run while the
    engine is constructed; it runs when a tracker first reports capabilities
    or is first used.
    """

    def __init__(self, resolve: Callable[[], RuntimeResolution]) -> None:
        self._resolve = resolve
        self._lock = threading.Lock()
        self._result: Optional[RuntimeResolution] = None

    def __call__(self) -> RuntimeResolution:
        with self._lock:
            if self._result is None:
                self._result = self._resolve()
            return self._result


def _resolve_cutie_runtime(checkpoint: str, device: Optional[str]) -> RuntimeResolution:
    runtime_error = runtime_import_error("cutie")
    if runtime_error is not None:
        return None, runtime_error
    return OfficialCutieRuntimeProvider(checkpoint, device), None


def _resolve_xmem_runtime(checkpoint: str, device: Optional[str]) -> RuntimeResolution:
    if runtime_import_error("xmem") is not None:
        return None, None
    return OfficialXMemRuntimeProvider(checkpoint, device), None


class TrackerRegistry:
    def __init__(self, trackers: dict[str, VideoObjectTracker]) -> None:
        self._trackers = dict(trackers)

    @classmethod
    def from_runtime_config(cls, config: TrackingRuntimeConfig) -> "TrackerRegistry":
        cutie_provider = config.cutie_runtime_provider
        cutie_resolver = None
        if cutie_provider is None and config.cutie_checkpoint:
            cutie_resolver = _LazyRuntime(
                partial(_resolve_cutie_runtime, config.cutie_checkpoint, config.device)
            )
        xmem_provider = config.xmem_runtime_provider
        xmem_resolver = None
        if xmem_provider is None and config.xmem_checkpoint:
            xmem_resolver = _LazyRuntime(
                partial(_resolve_xmem_runtime, config.xmem_checkpoint, config.device)
            )
        return cls(
            {
                "cutie": CutieAdapter(
                    checkpoint_path=config.cutie_checkpoint,
                    device=config.device,
                    runtime_provider=cutie_provider,
                    runtime_error=None,
                    runtime_resolver=cutie_resolver,
                ),
                "xmem": XMemAdapter(
                    checkpoint_path=config.xmem_checkpoint,
                    device=config.device,
                    runtime_provider=xmem_provider,
                    runtime_resolver=xmem_resolver,
                ),
            }
        )

    def get(self, tracker_id: str) -> VideoObjectTracker:
        try:
            return self._trackers[tracker_id]
        except KeyError as error:
            raise ValueError(f"Unknown tracker: {tracker_id}") from error

    def list_capabilities(self) -> list[TrackerCapabilities]:
        return [tracker.capabilities for tracker in self._trackers.values()]
