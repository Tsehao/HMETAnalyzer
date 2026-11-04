"""Indexed, display-only signal segments and peak-preserving pixel envelopes."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass

MAX_SIGNAL_GAP_US = 5_000_000


@dataclass(frozen=True)
class SignalSegment:
    points: tuple[tuple[int, float], ...]
    times: tuple[int, ...]

    def visible_points(self, start_us: int, end_us: int) -> tuple[tuple[int, float], ...]:
        # Retain a neighbour on either side: clipping a tile must not break a line.
        first = max(0, bisect_left(self.times, start_us) - 1)
        last = min(len(self.points), bisect_right(self.times, end_us) + 1)
        return self.points[first:last]

    def nearest(self, timestamp_us: int) -> tuple[int, float] | None:
        if not self.times or not self.times[0] <= timestamp_us <= self.times[-1]:
            return None
        right = bisect_left(self.times, timestamp_us)
        left = max(0, right - 1)
        right = min(right, len(self.points) - 1)
        index = min((left, right), key=lambda i: abs(self.times[i] - timestamp_us))
        return self.points[index]


def signal_segments(
    points: Iterable[tuple[int, float | None]], *, nonnegative: bool = False
) -> tuple[SignalSegment, ...]:
    segments = []
    current = []
    last_timestamp = None
    for timestamp, value in points:
        timestamp = int(timestamp)
        # Discard out-of-order/duplicate samples and break the visible line.
        # All returned segment indices stay strictly chronological for bisect.
        if last_timestamp is not None and timestamp <= last_timestamp:
            if current:
                segments.append(tuple(current))
            current = []
            continue
        last_timestamp = timestamp
        if value is None or not math.isfinite(value) or (nonnegative and value < 0):
            if current:
                segments.append(tuple(current))
            current = []
            continue
        if current and not 0 < timestamp - current[-1][0] <= MAX_SIGNAL_GAP_US:
            segments.append(tuple(current))
            current = []
        current.append((timestamp, float(value)))
    if current:
        segments.append(tuple(current))
    return tuple(SignalSegment(segment, tuple(t for t, _ in segment)) for segment in segments)


def visible_segments(
    segments: tuple[SignalSegment, ...], starts: tuple[int, ...], start_us: int, end_us: int
) -> tuple[SignalSegment, ...]:
    first = max(0, bisect_right(starts, start_us) - 1)
    last = bisect_right(starts, end_us)
    return segments[first:last]


def nearest_sample(
    segments: tuple[SignalSegment, ...], starts: tuple[int, ...], timestamp_us: int
) -> tuple[int, float] | None:
    index = bisect_right(starts, timestamp_us) - 1
    return segments[index].nearest(timestamp_us) if index >= 0 else None


def pixel_envelope(
    points: tuple[tuple[int, float], ...], x_for_time: Callable[[int], float]
) -> tuple[tuple[int, float], ...]:
    """Keep first, last, minimum and maximum per pixel in original time order."""
    result = []
    bucket = []
    column = None

    def flush() -> None:
        if bucket:
            extrema = (0, len(bucket) - 1,
                       min(range(len(bucket)), key=lambda i: bucket[i][1]),
                       max(range(len(bucket)), key=lambda i: bucket[i][1]))
            result.extend(bucket[index] for index in sorted(set(extrema)))

    for point in points:
        next_column = math.floor(x_for_time(point[0]))
        if column is not None and next_column != column:
            flush()
            bucket = []
        column = next_column
        bucket.append(point)
    flush()
    return tuple(result)