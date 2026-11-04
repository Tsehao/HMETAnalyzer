"""Pure-Python lookup structures for the AOI page video overlays.

This module must not import Qt so that it can be unit-tested without
PySide6.  ``AOIPage._apply_page6_video_overlays`` runs once per decoded
frame; these structures replace two linear scans on that path:

* ``build_action_frame_gaze_lookup`` replaces the scan over every gaze sample
  for the exact action-video frame (sync sources).
* ``ActiveEventLookup`` replaces the scan over every event for the first
  event active at the current frame/time.

Semantic source of truth: ``AOIPage._page6_event_active`` in ``aoi_page.py``.
The classification in ``_classify_event`` is a copy of that logic and must be
kept in step with it.
"""

from __future__ import annotations

from bisect import bisect_right
from math import isnan
from typing import Any, Iterable


def _action_frame_key(value: Any) -> int | None:
    """Return the frame number that ``value == int(frame)`` matches, or None.

    The original scan compared ``action_frame_index == int(frame_index)``.
    For numeric values that equality holds exactly when the value is integral
    (``5`` and ``5.0`` and ``True`` all match frame 5, 5 and 1 respectively).
    Values such as ``5.5`` never match, and neither do strings such as
    ``"5"``, even though ``int("5")`` succeeds, because ``"5" == 5`` is False.
    """
    if value is None:
        return None
    try:
        key = int(value)
    except (TypeError, ValueError):
        return None
    if value != key:
        return None
    return key


def build_action_frame_gaze_lookup(samples: Iterable[Any]) -> dict[int, Any]:
    """Map each action-video frame to the gaze sample the overlay should show.

    Reproduces, for every frame, the result of::

        exact = [s for s in samples
                 if s.action_frame_index == int(frame)
                 and (valid(s) or candidate_available(s))]
        nearest = next((s for s in exact if not is_synthetic(s)), exact[0])

    where ``valid`` defaults to True, ``candidate_available`` and
    ``is_synthetic`` default to False.  A frame with no entry has no match.
    Samples are considered in the given order, so the first qualifying real
    sample wins and, if a frame has only synthetic qualifying samples, the
    first of those wins.
    """
    first_real: dict[int, Any] = {}
    first_any: dict[int, Any] = {}
    for sample in samples:
        key = _action_frame_key(getattr(sample, "action_frame_index", None))
        if key is None:
            continue
        if not (
            bool(getattr(sample, "valid", True))
            or bool(getattr(sample, "candidate_available", False))
        ):
            continue
        first_any.setdefault(key, sample)
        if not bool(getattr(sample, "is_synthetic", False)):
            first_real.setdefault(key, sample)
    return {key: first_real.get(key, sample) for key, sample in first_any.items()}


def _classify_event(event: Any) -> tuple[str, Any, Any, int | None] | None:
    """Return ``(kind, low, high, gate)``, or None if the event is never active.

    ``kind`` is ``"frame"`` for an inclusive frame interval matched against the
    frame index, or ``"time"`` for an inclusive millisecond interval matched
    against the frame time.  ``gate`` is None except in one case described
    below.  Mirrors ``AOIPage._page6_event_active``:

    * when start and end frames are both present and both convert with
      ``int()``, only the frame interval ``[start, end]`` is used;
    * when start converts but end does not, the original chained comparison
      ``int(start) <= frame_index <= int(end)`` returns False for frames
      before ``start`` without evaluating ``int(end)``, and falls through to
      the time check for frames at or after ``start``.  That is a time
      interval gated by ``frame_index >= start``;
    * otherwise (no frames, or start does not convert) the time interval is
      used ungated.  The time interval comes from ``start_time_ms`` /
      ``start_us`` and ``end_time_ms`` / ``end_us`` / ``duration_ms``.
    """
    start_frame = getattr(event, "start_frame", None)
    end_frame = getattr(event, "end_frame", None)
    gate: int | None = None
    if start_frame is not None and end_frame is not None:
        try:
            low = int(start_frame)
        except (TypeError, ValueError):
            pass
        else:
            try:
                high = int(end_frame)
            except (TypeError, ValueError):
                gate = low
            else:
                if low > high:
                    return None
                return ("frame", low, high, None)

    try:
        start_ms = getattr(event, "start_time_ms", None)
        end_ms = getattr(event, "end_time_ms", None)
        if start_ms is None:
            start_ms = float(getattr(event, "start_us", 0.0) or 0.0) / 1000.0
        if end_ms is None:
            end_us = getattr(event, "end_us", None)
            if end_us is not None:
                end_ms = float(end_us or 0.0) / 1000.0
            else:
                end_ms = float(start_ms or 0.0) + float(
                    getattr(event, "duration_ms", 0.0) or 0.0
                )
        low_f = float(start_ms)
        high_f = float(end_ms)
    except (TypeError, ValueError):
        return None
    # NaN comparisons are always False in the original, so such an event
    # is never active; an inverted interval is never active either.
    if isnan(low_f) or isnan(high_f) or low_f > high_f:
        return None
    return ("time", low_f, high_f, gate)


class _IntervalIndex:
    """Stabbing queries over closed intervals, returning the lowest ordinal.

    Intervals are sorted by start.  ``prefix_max_end[i]`` is the largest end
    among intervals ``0..i``.  For a query key, only intervals whose start is
    at or before the key can match, which is a prefix of the sorted list.
    Scanning that prefix downward stops as soon as ``prefix_max_end`` falls
    below the key, because then no interval at or before that index can
    contain the key.  Long spans are handled because ``prefix_max_end`` tracks
    the maximum end, not the end of the nearest start.

    Worst case is linear when one long span sits early in the list, since the
    prefix maximum then stays high; typical event data stays short.
    """

    __slots__ = ("_starts", "_ends", "_prefix_max_end", "_ordinals", "_events", "_gates")

    def __init__(self, items: list[tuple[Any, Any, int, Any, int | None]]) -> None:
        # Each item is (low, high, original_ordinal, event, gate).
        items.sort(key=lambda item: item[0])
        self._starts = [item[0] for item in items]
        self._ends = [item[1] for item in items]
        self._ordinals = [item[2] for item in items]
        self._events = [item[3] for item in items]
        self._gates = [item[4] for item in items]
        prefix: list[Any] = []
        running: Any = None
        for end in self._ends:
            if running is None or end > running:
                running = end
            prefix.append(running)
        self._prefix_max_end = prefix

    def stab(self, key: Any, frame_index: int = 0) -> tuple[int, Any] | None:
        """Return ``(ordinal, event)`` of the matching interval with lowest ordinal.

        ``frame_index`` is only consulted for gated intervals (see
        ``_classify_event``).
        """
        best: tuple[int, Any] | None = None
        prefix = self._prefix_max_end
        ends = self._ends
        gates = self._gates
        i = bisect_right(self._starts, key) - 1
        while i >= 0 and prefix[i] >= key:
            gate = gates[i]
            if ends[i] >= key and (gate is None or frame_index >= gate):
                ordinal = self._ordinals[i]
                if best is None or ordinal < best[0]:
                    best = (ordinal, self._events[i])
            i -= 1
        return best


class ActiveEventLookup:
    """Find the first event, in original order, that is active at a frame.

    ``find(frame_index, frame_time_ms)`` returns the same object as::

        next((e for e in events
              if AOIPage._page6_event_active(e, frame_index, frame_time_ms)),
             None)
    """

    def __init__(self, events: Iterable[Any]) -> None:
        frame_items: list[tuple[Any, Any, int, Any, int | None]] = []
        time_items: list[tuple[Any, Any, int, Any, int | None]] = []
        for ordinal, event in enumerate(events):
            classified = _classify_event(event)
            if classified is None:
                continue
            kind, low, high, gate = classified
            item = (low, high, ordinal, event, gate)
            if kind == "frame":
                frame_items.append(item)
            else:
                time_items.append(item)
        self._frame_index = _IntervalIndex(frame_items) if frame_items else None
        self._time_index = _IntervalIndex(time_items) if time_items else None

    def find(self, frame_index: int, frame_time_ms: float) -> Any | None:
        best: tuple[int, Any] | None = None
        if self._frame_index is not None:
            best = self._frame_index.stab(frame_index)
        if self._time_index is not None and not isnan(frame_time_ms):
            hit = self._time_index.stab(frame_time_ms, frame_index)
            if hit is not None and (best is None or hit[0] < best[0]):
                best = hit
        return None if best is None else best[1]
