"""Registry of event detectors, with optional plugin discovery.

Built-in detectors are registered first, in a fixed order. Detectors shipped as
separate Python distributions (including compiled/closed-source packages) are
discovered through the ``hmet_analyzer.event_detectors`` entry point group.
Plugin failures are logged and recorded in ``EventDetectorRegistry.load_errors``
and never abort startup. Plugins cannot replace an algorithm id that is already
registered, so built-in ids are always owned by the built-in detectors.
"""

from __future__ import annotations

from importlib import metadata
import logging
import os
import types
from typing import Any, Iterator, Optional

from headgaze_v01.events.ivt_angular import IVTAngularDetector
from headgaze_v01.events.ivt_spatial import IVTSpatialDetector
from headgaze_v01.events.protocol import EventDetector
from headgaze_v01.events.vendor import VendorEventDetector

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "hmet_analyzer.event_detectors"
DISABLE_PLUGINS_ENV = "HMET_DISABLE_DETECTOR_PLUGINS"
BUILTIN_SOURCE = "builtin"
_PLUGIN_SOURCE_PREFIX = "plugin:"
_DETECTOR_MEMBERS = ("descriptor", "validate_input", "detect")


class EventDetectorRegistrationError(ValueError):
    """Raised when a detector cannot be registered."""


class DuplicateEventDetectorError(EventDetectorRegistrationError):
    """Raised when an algorithm id is already registered."""


def _conforms_to_detector(obj: Any) -> bool:
    # ``EventDetector`` is a plain (non runtime-checkable) Protocol, so
    # ``isinstance`` against it raises TypeError. Check its members instead.
    return all(hasattr(obj, name) for name in _DETECTOR_MEMBERS) and callable(
        getattr(obj, "validate_input", None)
    ) and callable(getattr(obj, "detect", None))


class EventDetectorRegistry:
    def __init__(self) -> None:
        self._detectors: dict[str, EventDetector] = {}
        self._sources: dict[str, str] = {}
        # (entry_point_name, message) for plugins that could not be loaded.
        self.load_errors: list[tuple[str, str]] = []

    def register(self, detector: Any, *, source: str = BUILTIN_SOURCE) -> None:
        if not _conforms_to_detector(detector):
            raise EventDetectorRegistrationError(
                f"Object of type {type(detector).__name__} does not implement EventDetector"
            )
        try:
            descriptor = detector.descriptor
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            raise EventDetectorRegistrationError(
                f"Detector descriptor could not be read: {type(exc).__name__}: {exc}"
            ) from exc
        algorithm_id = getattr(descriptor, "algorithm_id", None)
        if not isinstance(algorithm_id, str) or not algorithm_id.strip():
            raise EventDetectorRegistrationError(
                "Detector descriptor must provide a non-empty algorithm_id"
            )
        if algorithm_id in self._detectors:
            raise DuplicateEventDetectorError(
                f"Event detector '{algorithm_id}' is already registered "
                f"(source: {self._sources[algorithm_id]})"
            )
        self._detectors[algorithm_id] = detector
        self._sources[algorithm_id] = source

    def get(self, algorithm_id: str) -> Optional[EventDetector]:
        return self._detectors.get(algorithm_id)

    def __contains__(self, algorithm_id: object) -> bool:
        return algorithm_id in self._detectors

    def __getitem__(self, algorithm_id: str) -> EventDetector:
        return self._detectors[algorithm_id]

    def __iter__(self) -> Iterator[str]:
        return iter(self._detectors)

    def __len__(self) -> int:
        return len(self._detectors)

    def ids(self) -> list[str]:
        return list(self._detectors)

    def detectors(self) -> list[EventDetector]:
        return list(self._detectors.values())

    def as_mapping(self) -> types.MappingProxyType[str, EventDetector]:
        """Read-only live view of ``algorithm_id -> detector``."""
        return types.MappingProxyType(self._detectors)

    def source_of(self, algorithm_id: str) -> str:
        """Return ``"builtin"`` or ``"plugin:<distribution or entry point name>"``."""
        return self._sources[algorithm_id]

    def _record_load_error(self, name: str, message: str) -> None:
        self.load_errors.append((name, message))
        logger.warning(
            "Event detector plugin skipped entry_point=%s reason=%s", name, message
        )


def builtin_detectors() -> list[EventDetector]:
    """Return fresh instances of the built-in detectors in their fixed order."""
    return [IVTSpatialDetector(), IVTAngularDetector(), VendorEventDetector()]


def _distribution_name(entry_point: Any, fallback: str) -> str:
    dist = getattr(entry_point, "dist", None)
    name = None
    if dist is not None:
        try:
            name = dist.metadata["Name"]
        except Exception:  # noqa: BLE001 - metadata is best effort
            name = getattr(dist, "name", None)
    return name or fallback


def _instantiate(target: Any) -> Any:
    if isinstance(target, type):
        return target()
    if _conforms_to_detector(target):
        return target
    if callable(target):
        return target()
    return target


def load_entry_point_detectors(
    registry: EventDetectorRegistry,
    *,
    group: str = ENTRY_POINT_GROUP,
) -> list[str]:
    """Register detectors exposed through ``group``; return the ids added.

    Never raises for plugin problems; each failure is logged and appended to
    ``registry.load_errors``.
    """
    try:
        entry_points = list(metadata.entry_points(group=group))
    except Exception as exc:  # noqa: BLE001 - discovery must not break startup
        registry._record_load_error(
            group, f"entry point discovery failed: {type(exc).__name__}: {exc}"
        )
        return []

    added: list[str] = []
    for entry_point in entry_points:
        name = str(getattr(entry_point, "name", "<unnamed>"))
        source = _PLUGIN_SOURCE_PREFIX + _distribution_name(entry_point, name)
        try:
            target = entry_point.load()
        except Exception as exc:  # noqa: BLE001
            registry._record_load_error(
                name, f"import failed: {type(exc).__name__}: {exc}"
            )
            continue
        try:
            detector = _instantiate(target)
        except Exception as exc:  # noqa: BLE001
            registry._record_load_error(
                name, f"constructor failed: {type(exc).__name__}: {exc}"
            )
            continue
        if not _conforms_to_detector(detector):
            registry._record_load_error(
                name,
                f"object of type {type(detector).__name__} does not implement EventDetector",
            )
            continue
        try:
            algorithm_id = detector.descriptor.algorithm_id
            registry.register(detector, source=source)
        except Exception as exc:  # noqa: BLE001
            registry._record_load_error(name, f"registration failed: {exc}")
            continue
        added.append(algorithm_id)
        logger.info(
            "Event detector plugin loaded entry_point=%s algorithm_id=%s source=%s",
            name,
            algorithm_id,
            source,
        )
    return added


def _plugins_disabled_by_env() -> bool:
    value = os.environ.get(DISABLE_PLUGINS_ENV, "").strip().lower()
    return value in {"1", "true"}


def create_default_registry(*, load_plugins: Optional[bool] = None) -> EventDetectorRegistry:
    """Built-in detectors first, then plugins.

    ``load_plugins=None`` loads plugins unless ``HMET_DISABLE_DETECTOR_PLUGINS``
    is set to ``1`` or ``true``.
    """
    registry = EventDetectorRegistry()
    for detector in builtin_detectors():
        registry.register(detector, source=BUILTIN_SOURCE)
    if load_plugins is None:
        load_plugins = not _plugins_disabled_by_env()
    if load_plugins:
        load_entry_point_detectors(registry)
    return registry


__all__ = [
    "BUILTIN_SOURCE",
    "DISABLE_PLUGINS_ENV",
    "DuplicateEventDetectorError",
    "ENTRY_POINT_GROUP",
    "EventDetectorRegistrationError",
    "EventDetectorRegistry",
    "builtin_detectors",
    "create_default_registry",
    "load_entry_point_detectors",
]
