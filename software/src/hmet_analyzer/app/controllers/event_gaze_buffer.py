"""Bounded time-window cache and request coalescer for Page5 gaze playback."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import time
from typing import Callable, Iterable
from PySide6.QtCore import QCoreApplication


@dataclass(frozen=True)
class EventGazePlaybackContext:
    project_id: str
    recording_id: str
    source_id: str
    event_run_id: str


@dataclass(frozen=True)
class EventGazeWindowRequest:
    context: EventGazePlaybackContext
    generation: int
    start_us: int
    end_us: int
    target_time_ms: float
    prefetch: bool = False

    @property
    def key(self) -> tuple[EventGazePlaybackContext, int, int]:
        return (self.context, self.start_us, self.end_us)


@dataclass(frozen=True)
class _CachedWindow:
    context: EventGazePlaybackContext
    start_us: int
    end_us: int
    samples: tuple[object, ...]


class EventGazeWindowBuffer:
    """Bounded LRU for exact gaze windows with one active, prioritized read.

    A demand range is replaced by the latest seek while a read is active.
    Forward prefetch stays queued behind current demand. Call ``finish`` or
    ``fail`` from the TaskRunner's GUI-thread completion callback, then ask
    ``take_next_request`` for the next prioritized read.
    """

    WINDOW_MS = 2_000
    TRAIL_MS = 500
    LOOKAHEAD_MS = 100
    MAX_CACHED_SAMPLES = 20_000
    MAX_CACHED_WINDOWS = 24
    MAX_WINDOW_SAMPLES = 20_000
    MAX_FAILURE_KEYS = 64
    FAILURE_BACKOFF_SECONDS = (0.5, 2.0, 5.0)

    def __init__(
        self,
        *,
        max_cached_samples: int = MAX_CACHED_SAMPLES,
        max_window_samples: int = MAX_WINDOW_SAMPLES,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_cached_samples = max(1, int(max_cached_samples))
        self.max_window_samples = max(1, int(max_window_samples))
        self._monotonic = monotonic
        self._context: EventGazePlaybackContext | None = None
        self._generation = 0
        self._cache: OrderedDict[
            tuple[EventGazePlaybackContext, str, int, int], _CachedWindow
        ] = OrderedDict()
        self._cached_sample_count = 0
        self._active_request: EventGazeWindowRequest | None = None
        self._pending_demand: EventGazeWindowRequest | None = None
        self._pending_prefetch: EventGazeWindowRequest | None = None
        self._failure_counts: OrderedDict[
            tuple[EventGazePlaybackContext, int, int], int
        ] = OrderedDict()
        self._retry_after: OrderedDict[
            tuple[EventGazePlaybackContext, int, int], float
        ] = OrderedDict()

    @property
    def context(self) -> EventGazePlaybackContext | None:
        return self._context

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def cached_sample_count(self) -> int:
        return self._cached_sample_count

    @property
    def active_request(self) -> EventGazeWindowRequest | None:
        return self._active_request

    def activate(self, context: EventGazePlaybackContext) -> int:
        if context != self._context:
            self._context = context
            self._generation += 1
            self._pending_demand = None
            self._pending_prefetch = None
            self._failure_counts = OrderedDict(
                (key, value)
                for key, value in self._failure_counts.items()
                if key[0] == context
            )
            self._retry_after = OrderedDict(
                (key, value)
                for key, value in self._retry_after.items()
                if key[0] == context
            )
        return self._generation

    def clear(self) -> None:
        self._context = None
        self._generation += 1
        self._pending_demand = None
        self._pending_prefetch = None
        self._cache.clear()
        self._cached_sample_count = 0
        self._failure_counts.clear()
        self._retry_after.clear()

    def add_seed(self, context: EventGazePlaybackContext, samples: Iterable[object]) -> bool:
        """Insert the preserved first-page quick load as a bounded cache entry."""
        if context != self._context:
            return False
        materialized = tuple(samples)
        timed = [self._sample_time_us(sample) for sample in materialized]
        timed = [value for value in timed if value is not None]
        if not timed:
            return True
        start_us = min(timed) - self.TRAIL_MS * 1000
        end_us = max(timed)
        self._store_window(
            context,
            "seed",
            start_us,
            end_us,
            materialized,
        )
        return True

    def request_for_time(self, timestamp_ms: float) -> EventGazeWindowRequest | None:
        """Queue the current 2s window and its one-window forward prefetch."""
        context = self._context
        if context is None or not math.isfinite(float(timestamp_ms)):
            return None
        target_time_ms = float(timestamp_ms)
        bucket_ms = math.floor(target_time_ms / self.WINDOW_MS) * self.WINDOW_MS
        demand = self._request_for_bucket(context, bucket_ms, target_time_ms, False)
        prefetch_target = bucket_ms + self.WINDOW_MS
        prefetch = self._request_for_bucket(
            context,
            prefetch_target,
            float(prefetch_target),
            True,
        )

        if self._range_is_covered(context, demand.start_us, demand.end_us) or self._same_window(
            self._active_request, demand
        ):
            # A covered latest seek supersedes any older queued demand.
            self._pending_demand = None
        elif not self._same_window(self._active_request, demand):
            # Keep only the newest seek while a slower read is in progress.
            self._pending_demand = demand

        if self._range_is_covered(context, prefetch.start_us, prefetch.end_us) or self._same_window(
            self._active_request, prefetch
        ):
            # Keep prefetch aligned to the newest playback location too; an
            # older queued prefetch is no longer useful after a backward seek.
            self._pending_prefetch = None
        elif not self._same_window(self._active_request, prefetch):
            self._pending_prefetch = prefetch
        return self.take_next_request()

    def take_next_request(self) -> EventGazeWindowRequest | None:
        """Start demand before prefetch; only one read may be active."""
        if self._active_request is not None or self._context is None:
            return None
        for field_name in ("_pending_demand", "_pending_prefetch"):
            candidate = getattr(self, field_name)
            if candidate is None:
                continue
            if candidate.context != self._context or candidate.generation != self._generation:
                setattr(self, field_name, None)
                continue
            if self._range_is_covered(
                candidate.context,
                candidate.start_us,
                candidate.end_us,
            ):
                setattr(self, field_name, None)
                continue
            if self._retry_after.get(candidate.key, 0.0) > self._monotonic():
                # A failed demand remains ahead of prefetch until its backoff
                # expires, so repeated frames cannot create retry storms.
                if field_name == "_pending_demand":
                    return None
                continue
            setattr(self, field_name, None)
            self._active_request = candidate
            return candidate
        return None

    def finish(
        self,
        request: EventGazeWindowRequest,
        samples: Iterable[object],
    ) -> bool:
        """Accept a completed range only if its full context is still active."""
        if self._active_request != request:
            return False
        if (
            request.context != self._context
            or request.generation != self._generation
        ):
            self._active_request = None
            return False
        materialized = tuple(samples)
        if len(materialized) > self.max_window_samples:
            self.fail(request)
            raise ValueError(
                QCoreApplication.translate("EventGazePlaybackContext", "gaze window returned {materialized:,} samples; the playback window limit is {max_window_samples:,}").format(materialized=len(materialized), max_window_samples=self.max_window_samples)
            )
        self._active_request = None
        self._store_window(
            request.context,
            "window",
            request.start_us,
            request.end_us,
            materialized,
        )
        self._failure_counts.pop(request.key, None)
        self._retry_after.pop(request.key, None)
        return True

    def fail(self, request: EventGazeWindowRequest) -> bool:
        """Release a failed read and apply a per-window retry backoff."""
        if self._active_request != request:
            return False
        self._active_request = None
        if (
            request.context != self._context
            or request.generation != self._generation
        ):
            return False
        failure_count = self._failure_counts.get(request.key, 0)
        self._failure_counts[request.key] = failure_count + 1
        self._failure_counts.move_to_end(request.key)
        backoff_index = min(failure_count, len(self.FAILURE_BACKOFF_SECONDS) - 1)
        self._retry_after[request.key] = (
            self._monotonic() + self.FAILURE_BACKOFF_SECONDS[backoff_index]
        )
        self._retry_after.move_to_end(request.key)
        while len(self._failure_counts) > self.MAX_FAILURE_KEYS:
            oldest_key, _count = self._failure_counts.popitem(last=False)
            self._retry_after.pop(oldest_key, None)
        return True

    def samples_for_time(self, timestamp_ms: float) -> tuple[object, ...]:
        """Return cached samples in the current playback range, deduplicated."""
        context = self._context
        if context is None or not math.isfinite(float(timestamp_ms)):
            return ()
        bucket_ms = math.floor(float(timestamp_ms) / self.WINDOW_MS) * self.WINDOW_MS
        start_us = int((bucket_ms - self.TRAIL_MS) * 1000)
        end_us = int((bucket_ms + self.WINDOW_MS + self.LOOKAHEAD_MS) * 1000)
        sample_by_id: dict[int, object] = {}
        unkeyed: list[object] = []
        matching_keys = [
            key
            for key, entry in self._cache.items()
            if entry.context == context
            and entry.start_us <= end_us
            and entry.end_us >= start_us
        ]
        for key in matching_keys:
            entry = self._cache[key]
            self._cache.move_to_end(key)
            for sample in entry.samples:
                sample_time_us = self._sample_time_us(sample)
                if sample_time_us is None or not start_us <= sample_time_us <= end_us:
                    continue
                sample_id = getattr(sample, "sample_id", None)
                try:
                    normalized_id = int(sample_id)
                except (TypeError, ValueError):
                    unkeyed.append(sample)
                    continue
                sample_by_id[normalized_id] = sample
        merged = [*sample_by_id.values(), *unkeyed]
        return tuple(
            sorted(
                merged,
                key=lambda sample: (
                    self._sample_time_us(sample)
                    if self._sample_time_us(sample) is not None
                    else 0,
                    int(getattr(sample, "sample_id", 0) or 0),
                ),
            )
        )

    def has_gaze_samples(self) -> bool:
        context = self._context
        return bool(
            context is not None
            and any(
                entry.context == context and entry.samples
                for entry in self._cache.values()
            )
        )

    def _request_for_bucket(
        self,
        context: EventGazePlaybackContext,
        bucket_ms: int,
        target_time_ms: float,
        prefetch: bool,
    ) -> EventGazeWindowRequest:
        return EventGazeWindowRequest(
            context=context,
            generation=self._generation,
            start_us=int((bucket_ms - self.TRAIL_MS) * 1000),
            end_us=int((bucket_ms + self.WINDOW_MS + self.LOOKAHEAD_MS) * 1000),
            target_time_ms=target_time_ms,
            prefetch=prefetch,
        )

    def _range_is_covered(
        self,
        context: EventGazePlaybackContext,
        start_us: int,
        end_us: int,
    ) -> bool:
        intervals = sorted(
            (entry.start_us, entry.end_us)
            for entry in self._cache.values()
            if entry.context == context
        )
        cursor = start_us
        for interval_start, interval_end in intervals:
            if interval_end < cursor:
                continue
            if interval_start > cursor:
                return False
            cursor = max(cursor, interval_end)
            if cursor >= end_us:
                return True
        return cursor >= end_us

    @staticmethod
    def _same_window(
        left: EventGazeWindowRequest | None,
        right: EventGazeWindowRequest,
    ) -> bool:
        return bool(
            left is not None
            and left.context == right.context
            and left.generation == right.generation
            and left.start_us == right.start_us
            and left.end_us == right.end_us
        )

    def _store_window(
        self,
        context: EventGazePlaybackContext,
        kind: str,
        start_us: int,
        end_us: int,
        samples: tuple[object, ...],
    ) -> None:
        key = (context, kind, int(start_us), int(end_us))
        previous = self._cache.pop(key, None)
        if previous is not None:
            self._cached_sample_count -= len(previous.samples)
        entry = _CachedWindow(context, int(start_us), int(end_us), samples)
        self._cache[key] = entry
        self._cached_sample_count += len(samples)
        while self._cached_sample_count > self.max_cached_samples and self._cache:
            _old_key, old_entry = self._cache.popitem(last=False)
            self._cached_sample_count -= len(old_entry.samples)
        while len(self._cache) > self.MAX_CACHED_WINDOWS:
            _old_key, old_entry = self._cache.popitem(last=False)
            self._cached_sample_count -= len(old_entry.samples)

    @staticmethod
    def _sample_time_us(sample: object) -> int | None:
        try:
            return int(round(float(getattr(sample, "timestamp_ms")) * 1000.0))
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None
