"""Shared timeline lane builders for QML ``Timeline`` / ``TimelineLanes``."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from hmet_analyzer.app.theme.generated_tokens import COLORS
from hmet_analyzer.app.theme.palette import AOI_DEFAULT
from PySide6.QtCore import QCoreApplication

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


def build_event_lanes(events: Iterable[Any]) -> list[dict[str, Any]]:
    """Build the fixed fixation, blink and saccade lanes, keeping point events."""
    blocks: dict[str, list[list[float]]] = {"fixation": [], "blink": [], "saccade": []}
    for event in events:
        raw_kind = _val(event, "event_type") or _val(event, "kind") or ""
        kind = _EVENT_KINDS.get(str(raw_kind).strip().casefold())
        bounds = item_bounds_s(event)
        if kind is not None and bounds is not None and bounds[1] >= bounds[0]:
            blocks[kind].append([bounds[0], bounds[1]])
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
