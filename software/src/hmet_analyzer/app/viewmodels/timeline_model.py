"""Shared timeline lane builders for QML ``Timeline`` / ``TimelineLanes``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import AOI_DEFAULT
from hmet_analyzer.app.viewmodels.derived_cache import IdentityCache
from PySide6.QtCore import QCoreApplication, QObject, Signal

_LIGHT = COLORS["light"]
_EVENT_KINDS = {
    "fixation": "fixation",
    "fixations": "fixation",
    "fixation_event": "fixation",
    "注视": "fixation",
    "blink": "blink",
    "blinks": "blink",
    "blink_event": "blink",
    "眨眼": "blink",
    "saccade": "saccade",
    "saccades": "saccade",
    "saccade_event": "saccade",
    "扫视": "saccade",
}


class LaneSet(QObject):
    """Timeline lanes handed to ``TimelineLanes`` as a Python object.

    A QML ``lanes: vm.timelineLanes`` binding converts every block dict to a
    JavaScript value and back to Python on each rebuild; with thousands of
    fixations that cost the GUI thread up to a second or more per rebuild (seen in
    gui_stalls.log). The page binds ``laneSet: vm.timelineLaneSet`` instead and
    the item reads :meth:`lanes` directly. ``set_lanes`` with the same list object
    is a no-op, so re-emitted ``timelineChanged`` signals cost nothing.
    """

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lanes: list[dict[str, Any]] = []

    def lanes(self) -> list[dict[str, Any]]:
        return self._lanes

    def set_lanes(self, lanes: list[dict[str, Any]] | None) -> None:
        lanes = lanes if lanes is not None else []
        if lanes is self._lanes:
            return
        self._lanes = lanes
        self.changed.emit()


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _blocks_from_items(items: Iterable[Any], *, time_scale: float = 1.0) -> list[list[float]]:
    blocks: list[list[float]] = []
    for item in items:
        bounds = item_bounds_s(item, time_scale=time_scale)
        if bounds is not None and bounds[1] > bounds[0]:
            blocks.append([bounds[0], bounds[1]])
    return blocks


def item_bounds_s(item: Any, *, time_scale: float = 1.0) -> tuple[float, float] | None:
    """Read one timed DTO in seconds from the field pair it actually carries."""
    for start_key, end_key, scale in (
        ("start_s", "end_s", 1.0),
        ("start_time_ms", "end_time_ms", 0.001),
        ("start_ms", "end_ms", 0.001),
        ("start_time_us", "end_time_us", 0.000001),
        ("onset_us", "offset_us", 0.000001),
        ("start", "end", time_scale),
    ):
        start, end = _val(item, start_key), _val(item, end_key)
        if start is not None and end is not None:
            return float(start) * scale, float(end) * scale
    return None


def _build_event_blocks(events: Iterable[Any]) -> dict[str, list[list[float]]]:
    blocks: dict[str, list[list[float]]] = {"fixation": [], "blink": [], "saccade": []}
    for event in events:
        raw_kind = _val(event, "event_type") or _val(event, "kind") or ""
        kind = _EVENT_KINDS.get(str(raw_kind).strip().casefold())
        bounds = item_bounds_s(event)
        if kind is not None and bounds is not None and bounds[1] >= bounds[0]:
            blocks[kind].append([bounds[0], bounds[1]])
    return blocks


# Every page with a timeline rebuilt the same event tuple's blocks on the GUI
# thread, several times per source switch. Callers replace a lane's ``blocks``
# but never change the lists in place, so the lists can be shared.
_EVENT_BLOCKS = IdentityCache(8)


def event_blocks(events: Iterable[Any]) -> dict[str, list[list[float]]]:
    """Fixation, blink and saccade blocks in seconds; built once per event tuple.

    Safe to call from a worker thread to have them ready for the pages.
    """
    return _EVENT_BLOCKS.get_or_build(events, _build_event_blocks)


def build_event_lanes(events: Iterable[Any]) -> list[dict[str, Any]]:
    """Build the fixed fixation, blink and saccade lanes, keeping point events."""
    blocks = event_blocks(events)
    return [
        {"name": QCoreApplication.translate("TimelineModel", "Fixation"), "color": _LIGHT["data-fixation"], "blocks": blocks["fixation"]},
        {"name": QCoreApplication.translate("TimelineModel", "Blink"), "color": _LIGHT["data-blink"], "blocks": blocks["blink"]},
        {"name": QCoreApplication.translate("TimelineModel", "Saccade"), "color": _LIGHT["data-saccade"], "blocks": blocks["saccade"]},
    ]


def build_timeline_lanes(
    *,
    events: Iterable[Any] = (),
    fixations: Iterable[Any] = (),
    aois: Iterable[Any] = (),
    epochs: Iterable[Any] = (),
    labels: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build ``TimelineLanes`` lane dicts in seconds."""
    names = labels or {}
    lanes: list[dict[str, Any]] = []

    if events_blocks := _blocks_from_items(events):
        lanes.append(
            {
                "name": names.get("events", "Events"),
                "color": _LIGHT["data-saccade"],
                "blocks": events_blocks,
            }
        )
    if fix_blocks := _blocks_from_items(fixations):
        lanes.append(
            {
                "name": names.get("fixations", "Fixations"),
                "color": _LIGHT["data-fixation"],
                "blocks": fix_blocks,
            }
        )
    if aoi_blocks := _blocks_from_items(aois):
        lanes.append(
            {
                "name": names.get("aois", "AOIs"),
                "color": AOI_DEFAULT,
                "blocks": aoi_blocks,
            }
        )
    if epoch_blocks := _blocks_from_items(epochs):
        lanes.append(
            {
                "name": names.get("epochs", "Epochs"),
                "color": _LIGHT["primary"],
                "blocks": epoch_blocks,
            }
        )
    return lanes
