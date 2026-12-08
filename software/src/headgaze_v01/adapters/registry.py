from __future__ import annotations

from pathlib import Path
from typing import Optional
from headgaze_v01.adapters.base import DeviceAdapter, AdapterMatch, AdapterError

# Built-in device adapters are never replaced or removed at runtime.
BUILTIN_ADAPTER_IDS: frozenset[str] = frozenset({"sol_glasses", "ais_class4", "mindlink"})


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, DeviceAdapter] = {}

    def register(self, adapter: DeviceAdapter) -> None:
        adapter_id = adapter.descriptor.adapter_id
        if adapter_id in self._adapters:
            raise AdapterError(
                "ADAPTER_ALREADY_REGISTERED",
                f"Adapter '{adapter_id}' is already registered",
            )
        self._adapters[adapter_id] = adapter

    def replace(self, adapter: DeviceAdapter) -> None:
        """Register an adapter, overwriting a previous non-built-in one with the same id."""
        adapter_id = adapter.descriptor.adapter_id
        if adapter_id in BUILTIN_ADAPTER_IDS:
            raise AdapterError(
                "ADAPTER_PROTECTED",
                f"Built-in adapter '{adapter_id}' cannot be replaced",
            )
        self._adapters[adapter_id] = adapter

    def unregister(self, adapter_id: str) -> bool:
        """Remove a non-built-in adapter; return False when it was not registered."""
        if adapter_id in BUILTIN_ADAPTER_IDS:
            raise AdapterError(
                "ADAPTER_PROTECTED",
                f"Built-in adapter '{adapter_id}' cannot be removed",
            )
        return self._adapters.pop(adapter_id, None) is not None

    def adapter_ids(self) -> list[str]:
        return list(self._adapters)

    def get(self, adapter_id: str) -> DeviceAdapter:
        if adapter_id not in self._adapters:
            raise AdapterError(
                "ADAPTER_NOT_RECOGNIZED",
                f"Adapter '{adapter_id}' is not registered",
            )
        return self._adapters[adapter_id]

    def detect(self, source_dir: Path) -> tuple[DeviceAdapter, AdapterMatch]:
        best_adapter: Optional[DeviceAdapter] = None
        best_match: Optional[AdapterMatch] = None

        for adapter in self._adapters.values():
            match = adapter.detect(source_dir)
            if match.matched:
                if best_match is None or match.confidence > best_match.confidence:
                    best_adapter = adapter
                    best_match = match

        if best_adapter is None or best_match is None:
            raise AdapterError(
                "ADAPTER_NOT_RECOGNIZED",
                f"No suitable device adapter found for source directory: {source_dir}",
                suggested_action="Ensure source directory contains valid raw eye-tracker export files.",
            )
        return best_adapter, best_match

    def list_descriptors(self) -> list[dict[str, str]]:
        return [
            {
                "adapter_id": a.descriptor.adapter_id,
                "adapter_version": a.descriptor.adapter_version,
                "display_name": a.descriptor.display_name,
                "vendor_name": a.descriptor.vendor_name,
            }
            for a in self._adapters.values()
        ]

_GLOBAL_REGISTRY = AdapterRegistry()

def _ensure_builtin_registered() -> None:
    if "sol_glasses" not in _GLOBAL_REGISTRY._adapters:
        from headgaze_v01.adapters.sol_glasses import SolGlassesAdapter
        adapter = SolGlassesAdapter()
        try:
            _GLOBAL_REGISTRY.register(adapter)
        except AdapterError:
            pass
    if "ais_class4" not in _GLOBAL_REGISTRY._adapters:
        from headgaze_v01.adapters.ais_class4 import AisClass4Adapter
        adapter = AisClass4Adapter()
        try:
            _GLOBAL_REGISTRY.register(adapter)
        except AdapterError:
            pass
    if "mindlink" not in _GLOBAL_REGISTRY._adapters:
        from headgaze_v01.adapters.mindlink import MindLinkAdapter
        adapter = MindLinkAdapter()
        try:
            _GLOBAL_REGISTRY.register(adapter)
        except AdapterError:
            pass

def get_global_registry() -> AdapterRegistry:
    _ensure_builtin_registered()
    return _GLOBAL_REGISTRY
