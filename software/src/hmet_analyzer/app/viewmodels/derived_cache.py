"""Lookups derived from one gaze or event tuple, built once and shared.

Switching the data source handed the same ~150k gaze samples to both AOI pages,
several times per switch (source loaded, context loaded, gaze loaded), and each
call sorted and indexed them again on the GUI thread: 0.5-1.5 s each
(gui_stalls.log, 2026-12-03 19:44). The loaders now build the index in their
worker thread and every page reuses it.

Entries are keyed by the identity of an immutable tuple and hold a reference to
it, so an id cannot be reused while its entry is cached. Lists and other
iterables are not cached because they can change.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any, Callable, NamedTuple, TypeVar

T = TypeVar("T")

_LOCK = threading.Lock()


class IdentityCache:
    """A small LRU cache keyed by the identity of a tuple."""

    def __init__(self, size: int) -> None:
        self._size = max(1, int(size))
        self._items: OrderedDict[int, tuple[Any, Any]] = OrderedDict()

    def get_or_build(self, obj: Any, build: Callable[[Any], T]) -> T:
        if not isinstance(obj, tuple):
            return build(obj)
        key = id(obj)
        with _LOCK:
            hit = self._items.get(key)
            if hit is not None and hit[0] is obj:
                self._items.move_to_end(key)
                return hit[1]
        value = build(obj)  # outside the lock: a worker may build a large one
        with _LOCK:
            self._items[key] = (obj, value)
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)
        return value

    def clear(self) -> None:
        with _LOCK:
            self._items.clear()


def _field(item: Any, key: str) -> Any:
    if isinstance(item, Mapping):
        return item.get(key)
    return getattr(item, key, None)


class GazeIndex(NamedTuple):
    """Gaze samples with a timestamp, in time order, and their lookups."""

    timestamps: list[float]
    samples: tuple[Any, ...]
    by_action_frame: dict[int, Any]


EMPTY_GAZE_INDEX = GazeIndex([], (), {})


def _build_gaze_index(samples: Any) -> GazeIndex:
    timed: list[tuple[float, int, Any]] = []
    for index, sample in enumerate(samples or ()):
        timestamp = _field(sample, "timestamp_ms")
        if timestamp is not None:
            timed.append((float(timestamp), index, sample))
    if not timed:
        return EMPTY_GAZE_INDEX
    # (timestamp, index) is unique, so the sample itself is never compared;
    # the same order as sorting by (timestamp, index).
    timed.sort()
    ordered = tuple(item[2] for item in timed)
    by_frame: dict[int, Any] = {}
    for sample in ordered:
        frame = _field(sample, "action_frame_index")
        if frame is not None:
            by_frame[int(frame)] = sample
    return GazeIndex([item[0] for item in timed], ordered, by_frame)


# A few sources per recording are switched between; each entry holds references
# to samples that the loader caches anyway, plus one float list and one dict.
_GAZE_INDEXES = IdentityCache(8)


def gaze_index(samples: Any) -> GazeIndex:
    """The time-ordered lookup for ``samples``; built once per tuple."""
    if not samples:
        return EMPTY_GAZE_INDEX
    return _GAZE_INDEXES.get_or_build(samples, _build_gaze_index)
