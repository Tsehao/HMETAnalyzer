"""Dependency-free interval and time-window indexes for Statistics hot loops.

Several Statistics passes asked, for every gaze sample, "which events contain
this timestamp?" with a full scan of the event list.  That is O(samples x
events) and takes minutes on a 20-minute recording.  The helpers here are
built once and answer the same questions in O(log n + k), where k is the
number of hits.

Results are defined to match the brute-force comprehensions they replace:
closed intervals (``start <= t <= end``), intervals with ``end < start``
never match, and hits are returned in the original input order.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Any, Iterable, Sequence

_NEG_INF = float("-inf")


class IntervalIndex:
    """Stabbing-query index over closed intervals ``[start, end]``.

    Built once from ``(start, end, payload)`` triples.  ``query(t)`` returns
    the payloads of every interval with ``start <= t <= end``, in the order the
    intervals were given to the constructor.  ``covered(t)`` answers whether at
    least one interval contains ``t``.

    Implementation: intervals are sorted by start, so the candidates for ``t``
    form a prefix found with ``bisect``.  A max-segment tree over the end
    values prunes every subtree whose largest end is below ``t``, so only
    subtrees that contain a real hit are descended.

    Endpoints are compared with ``<=`` and must be mutually comparable.
    ``None`` endpoints are not accepted; callers filter them out first.
    """

    __slots__ = ("_starts", "_ends", "_orders", "_payloads", "_size", "_tree")

    def __init__(self, intervals: Iterable[tuple[Any, Any, Any]]) -> None:
        kept: list[tuple[Any, Any, int, Any]] = []
        for order, (start, end, payload) in enumerate(intervals):
            if end < start:
                # Such an interval can never satisfy start <= t <= end.
                continue
            kept.append((start, end, order, payload))
        kept.sort(key=lambda item: (item[0], item[2]))

        count = len(kept)
        self._starts = [item[0] for item in kept]
        self._ends = [item[1] for item in kept]
        self._orders = [item[2] for item in kept]
        self._payloads = [item[3] for item in kept]

        size = 1
        while size < count:
            size *= 2
        tree = [_NEG_INF] * (2 * size)
        tree[size:size + count] = self._ends
        for node in range(size - 1, 0, -1):
            tree[node] = max(tree[2 * node], tree[2 * node + 1])
        self._size = size
        self._tree = tree

    def __len__(self) -> int:
        return len(self._starts)

    def _hit_slots(self, timestamp: Any, limit: int | None = None) -> list[int]:
        """Return slots (positions in start order) of intervals containing ``timestamp``."""

        upper = bisect_right(self._starts, timestamp)
        if upper == 0:
            return []
        tree = self._tree
        found: list[int] = []
        stack = [(1, 0, self._size)]
        while stack:
            node, low, width = stack.pop()
            if low >= upper or tree[node] < timestamp:
                continue
            if width == 1:
                found.append(low)
                if limit is not None and len(found) >= limit:
                    break
                continue
            half = width // 2
            stack.append((2 * node + 1, low + half, half))
            stack.append((2 * node, low, half))
        return found

    def query(self, timestamp: Any) -> list[Any]:
        """Return payloads of all intervals containing ``timestamp``, in input order."""

        slots = self._hit_slots(timestamp)
        slots.sort(key=self._orders.__getitem__)
        return [self._payloads[slot] for slot in slots]

    def covered(self, timestamp: Any) -> bool:
        """Return True when at least one interval contains ``timestamp``."""

        return bool(self._hit_slots(timestamp, limit=1))


class TimeOrderedIndex:
    """Positions of a sequence of timestamps, sorted by time for window slicing.

    ``window_positions(start, end)`` returns the positions ``p`` with
    ``start <= times[p] <= end`` in ascending position order, which is the
    order a plain ``for``-scan over the original sequence would produce.
    Duplicate timestamps are all returned.
    """

    __slots__ = ("_times", "_positions")

    def __init__(self, times: Iterable[Any]) -> None:
        pairs = sorted((time, position) for position, time in enumerate(times))
        self._times = [time for time, _position in pairs]
        self._positions = [position for _time, position in pairs]

    def window_positions(self, start: Any, end: Any) -> list[int]:
        lower = bisect_left(self._times, start)
        upper = bisect_right(self._times, end)
        if upper <= lower:
            return []
        return sorted(self._positions[lower:upper])


def build_sample_time_index(samples: Sequence[Any]) -> TimeOrderedIndex:
    """Build a TimeOrderedIndex over ``sample["timestamp_us"]`` for dict samples."""

    return TimeOrderedIndex(sample["timestamp_us"] for sample in samples)
