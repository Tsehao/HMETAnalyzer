"""Opt-in, bounded telemetry for AOI Review playback.

The normal Review path must remain quiet: collecting a timestamp or writing a
log record for every decoded frame is itself enough to make a video stutter.
Set ``HMET_REVIEW_PERF=1`` when diagnosing a real playback session.  The
recorder then emits one compact structured summary after a bounded number of
observations (or after a short time window).  No frame bytes, masks, or gaze
rows are ever included in the summary.
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import math
import os
import threading
import uuid
from time import monotonic, perf_counter
from typing import Any, Iterator

from hmet_analyzer.infrastructure.logging.logger import log_event


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float) -> float:
    try:
        return max(minimum, float(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


_LOAD_SCOPE_FIELDS = frozenset(
    {
        "project_id",
        "recording_id",
        "source_id",
        "source_revision",
        "generation",
        "page",
        "cache_hit",
        "backend",
    }
)
_LOAD_STAGES = frozenset(
    {
        "catalog",
        "source_resolve",
        "hash",
        "probe",
        "decoder_start",
        "first_decoded_frame",
        "first_presented_frame",
        "playable",
        "overlay_ready",
    }
)
_FIRST_ONLY_STAGES = frozenset(
    {"first_decoded_frame", "first_presented_frame", "playable", "overlay_ready"}
)
_LOAD_COUNTERS = frozenset(
    {"cache_hit", "cache_miss", "probe", "hash", "frame_count", "process_start"}
)
_MAX_ACTIVE_LOADS = 64
_MAX_SCOPE_TEXT = 120
_MAX_DURATION_MS = 86_400_000.0
_MAX_STAGE_OBSERVATIONS = 1024
_MAX_METRIC_KEY = 80
_MAX_DETAIL_FIELDS = 32
_MAX_GLOBAL_BUCKETS = 64
_MAX_GLOBAL_COUNTERS = 128
_MAX_GLOBAL_LABEL_FIELDS = 64


@dataclass
class _LoadRecord:
    load_id: str
    scope: dict[str, Any]
    started_at: float
    stages: dict[str, dict[str, float | int]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def add_stage(self, stage: str, duration_ms: float) -> None:
        current = self.stages.get(stage)
        if current is not None and int(current["count"]) >= _MAX_STAGE_OBSERVATIONS:
            return
        if stage in _FIRST_ONLY_STAGES and stage in self.stages:
            return
        current = self.stages.setdefault(
            stage, {"count": 0, "total_ms": 0.0, "max_ms": 0.0}
        )
        current["count"] = int(current["count"]) + 1
        current["total_ms"] = float(current["total_ms"]) + duration_ms
        current["max_ms"] = max(float(current["max_ms"]), duration_ms)

    def summary(self, outcome: str, finished_at: float) -> dict[str, Any]:
        stages = {
            name: {
                "count": int(values["count"]),
                "total_ms": round(float(values["total_ms"]), 3),
                "max_ms": round(float(values["max_ms"]), 3),
            }
            for name, values in sorted(self.stages.items())
        }
        return {
            "event_type": "recording_load",
            "load_id": self.load_id,
            **self.scope,
            "outcome": outcome,
            "total_ms": round(max(0.0, finished_at - self.started_at) * 1000.0, 3),
            "stages": stages,
            "load_counters": dict(sorted(self.counters.items())),
        }


def _bounded_text(value: object, limit: int = _MAX_SCOPE_TEXT) -> str | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    result = " ".join(str(value).split())[:limit]
    return result or None


def _normalize_scope_updates(values: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in values.items():
        if key not in _LOAD_SCOPE_FIELDS:
            continue
        if key == "generation":
            if isinstance(value, int) and not isinstance(value, bool):
                result[key] = max(0, value)
        elif key == "cache_hit":
            if isinstance(value, bool) or value is None:
                result[key] = value
        else:
            normalized = _bounded_text(value)
            if normalized is not None:
                result[key] = normalized
    return result


def _normalize_outcome(outcome: object) -> str:
    value = outcome.strip().lower() if isinstance(outcome, str) else ""
    return value if value in {"success", "failed", "cancelled", "superseded"} else "unknown"


def _known_load_stage(stage: object) -> bool:
    return isinstance(stage, str) and stage in _LOAD_STAGES


def _metric_key(value: object) -> str:
    return " ".join(str(value).split())[:_MAX_METRIC_KEY] or "other"


@dataclass
class _Bucket:
    count: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0
    samples_ms: deque[float] = field(default_factory=lambda: deque(maxlen=512))

    def add(self, duration_ms: float) -> None:
        value = max(0.0, float(duration_ms))
        self.count += 1
        self.total_ms += value
        self.max_ms = max(self.max_ms, value)
        self.samples_ms.append(value)

    def summary(self) -> dict[str, float | int]:
        sorted_samples = sorted(self.samples_ms)
        p95_index = max(0, math.ceil(len(sorted_samples) * 0.95) - 1)
        return {
            "count": self.count,
            "total_ms": round(self.total_ms, 3),
            "mean_ms": round(self.total_ms / self.count, 3) if self.count else 0.0,
            "max_ms": round(self.max_ms, 3),
            "p95_ms": round(sorted_samples[p95_index], 3) if sorted_samples else 0.0,
        }


class ReviewPlaybackMetrics:
    """A tiny opt-in recorder shared by the Review playback hot paths."""

    def __init__(self, component: str) -> None:
        self.component = str(component or "review_playback")
        self.enabled = _env_bool("HMET_REVIEW_PERF")
        self._flush_every = _env_int("HMET_REVIEW_PERF_SAMPLE_EVERY", 60, 1)
        self._flush_seconds = _env_float("HMET_REVIEW_PERF_FLUSH_SECONDS", 3.0, 0.25)
        self._buckets: dict[str, _Bucket] = defaultdict(_Bucket)
        self._counters: dict[str, int] = defaultdict(int)
        self._labels: dict[str, dict[str, int]] = defaultdict(dict)
        self._loads: OrderedDict[str, _LoadRecord] = OrderedDict()
        self._lock = threading.RLock()
        self._observations = 0
        self._started_at = monotonic()
        self._last_flush_at = self._started_at

    def begin(self) -> float | None:
        """Return a timer only when telemetry is enabled."""
        return perf_counter() if self.enabled else None

    def end(
        self,
        bucket: str,
        started_at: float | None,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        if started_at is None or not self.enabled:
            return
        self.observe(bucket, (perf_counter() - started_at) * 1000.0, details=details)

    def observe(
        self,
        bucket: str,
        duration_ms: float,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        if not self.enabled:
            return
        with self._lock:
            bucket_name = _metric_key(bucket)
            if bucket_name not in self._buckets and len(self._buckets) >= _MAX_GLOBAL_BUCKETS - 1:
                bucket_name = "other"
            self._buckets[bucket_name].add(duration_ms)
            self._observations += 1
            for index, (key, value) in enumerate((details or {}).items()):
                if index >= _MAX_DETAIL_FIELDS:
                    break
                field_name = _metric_key(key)
                if isinstance(value, bool):
                    counter = self._bounded_map_key(
                        self._counters,
                        f"{bucket_name}.{field_name}.{str(value).lower()}",
                        _MAX_GLOBAL_COUNTERS,
                    )
                    self._counters[counter] += 1
                elif isinstance(value, int) and not isinstance(value, bool):
                    counter = self._bounded_map_key(
                        self._counters,
                        f"{bucket_name}.{field_name}",
                        _MAX_GLOBAL_COUNTERS,
                    )
                    self._counters[counter] += value
                elif isinstance(value, str):
                    label = " ".join(value.split())[:120]
                    if not label:
                        continue
                    label_field = self._bounded_map_key(
                        self._labels,
                        f"{bucket_name}.{field_name}",
                        _MAX_GLOBAL_LABEL_FIELDS,
                    )
                    values = self._labels[label_field]
                    if label not in values and len(values) >= 12:
                        label = "other"
                    values[label] = values.get(label, 0) + 1
            now = monotonic()
            should_flush = (
                self._observations >= self._flush_every
                or now - self._last_flush_at >= self._flush_seconds
            )
        if should_flush:
            self.flush()

    def increment(self, counter: str, amount: int = 1) -> None:
        if not self.enabled:
            return
        with self._lock:
            counter_name = self._bounded_map_key(
                self._counters, _metric_key(counter), _MAX_GLOBAL_COUNTERS
            )
            self._counters[counter_name] += max(0, int(amount))
            self._observations += 1
            should_flush = self._observations >= self._flush_every
        if should_flush:
            self.flush()

    @staticmethod
    def _bounded_map_key(values: dict[str, Any], key: str, maximum: int) -> str:
        if key in values or len(values) < maximum - 1:
            return key
        return "other"

    def begin_recording_load(self, scope: dict[str, Any] | None = None) -> str | None:
        """Start one bounded, correlated recording-load measurement.

        A generated ID is returned to propagate through asynchronous work. The
        helper intentionally allocates no ID or timing state while disabled.
        """
        if not self.enabled:
            return None
        load_id = uuid.uuid4().hex
        normalized_scope = _normalize_scope_updates(scope or {})
        for field_name in _LOAD_SCOPE_FIELDS:
            normalized_scope.setdefault(field_name, None)
        with self._lock:
            if len(self._loads) >= _MAX_ACTIVE_LOADS:
                return None
            self._loads[load_id] = _LoadRecord(
                load_id=load_id,
                scope=normalized_scope,
                started_at=monotonic(),
            )
        return load_id

    def update_load_context(self, load_id: str | None, **fields: Any) -> None:
        """Update bounded correlation fields as source/cache data becomes known."""
        if not self.enabled or not isinstance(load_id, str):
            return
        updates = _normalize_scope_updates(fields)
        if not updates:
            return
        with self._lock:
            record = self._loads.get(load_id)
            if record is not None:
                record.scope.update(updates)

    def begin_load_stage(self, load_id: str | None, stage: str) -> float | None:
        """Return a stage timer only for an active load and known stage."""
        if not self.enabled or not isinstance(load_id, str) or not _known_load_stage(stage):
            return None
        with self._lock:
            if load_id not in self._loads:
                return None
        return perf_counter()

    def end_load_stage(
        self,
        load_id: str | None,
        stage: str,
        started_at: float | None,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record a timed stage and any bounded scope fields learned there."""
        if started_at is None or not self.enabled:
            return
        try:
            duration_ms = (perf_counter() - float(started_at)) * 1000.0
        except (TypeError, ValueError):
            return
        self.record_load_stage(load_id, stage, duration_ms, details=details)

    def record_load_stage(
        self,
        load_id: str | None,
        stage: str,
        duration_ms: float,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Store one named load stage; first-frame milestones are one-shot."""
        if not self.enabled or not isinstance(load_id, str) or not _known_load_stage(stage):
            return
        try:
            duration = float(duration_ms)
        except (TypeError, ValueError):
            return
        if not math.isfinite(duration):
            return
        duration = min(_MAX_DURATION_MS, max(0.0, duration))
        updates = _normalize_scope_updates(details or {})
        with self._lock:
            record = self._loads.get(load_id)
            if record is None:
                return
            record.scope.update(updates)
            record.add_stage(stage, duration)

    def record_load_milestone(
        self,
        load_id: str | None,
        stage: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record elapsed time from load selection for a one-shot milestone."""
        if (
            not self.enabled
            or not isinstance(load_id, str)
            or not isinstance(stage, str)
            or stage not in _FIRST_ONLY_STAGES
        ):
            return
        updates = _normalize_scope_updates(details or {})
        with self._lock:
            record = self._loads.get(load_id)
            if record is None or stage in record.stages:
                return
            elapsed_ms = min(
                _MAX_DURATION_MS,
                max(0.0, (monotonic() - record.started_at) * 1000.0),
            )
            record.scope.update(updates)
            record.add_stage(stage, elapsed_ms)

    def record_load_counter(
        self, load_id: str | None, counter: str, amount: int = 1
    ) -> None:
        """Increment one allow-listed per-load count without retaining samples."""
        if (
            not self.enabled
            or not isinstance(load_id, str)
            or not isinstance(counter, str)
            or counter not in _LOAD_COUNTERS
        ):
            return
        if isinstance(amount, bool):
            return
        try:
            delta = max(0, int(amount))
        except (TypeError, ValueError):
            return
        with self._lock:
            record = self._loads.get(load_id)
            if record is not None:
                record.counters[counter] = min(
                    2**31 - 1, record.counters.get(counter, 0) + delta
                )

    def finish_recording_load(
        self,
        load_id: str | None,
        outcome: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Emit one compact summary and release the active load record."""
        if not self.enabled or not isinstance(load_id, str):
            return
        with self._lock:
            record = self._loads.pop(load_id, None)
            if record is None:
                return
            record.scope.update(_normalize_scope_updates(details or {}))
            summary = record.summary(_normalize_outcome(outcome), monotonic())
        log_event(
            "aoi.review_playback_perf",
            "Recording playback load performance",
            level="DEBUG",
            component=self.component,
            **summary,
        )

    def flush(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if not self._buckets and not self._counters:
                return
            now = monotonic()
            details = {
                "component": self.component,
                "window_ms": round((now - self._started_at) * 1000.0, 3),
                "buckets": {
                    name: bucket.summary()
                    for name, bucket in sorted(self._buckets.items())
                },
                "counters": dict(sorted(self._counters.items())),
                "labels": {
                    name: dict(sorted(values.items()))
                    for name, values in sorted(self._labels.items())
                },
            }
            self._buckets.clear()
            self._counters.clear()
            self._labels.clear()
            self._observations = 0
            self._started_at = now
            self._last_flush_at = now
        log_event(
            "aoi.review_playback_perf",
            "AOI Review playback performance sample",
            level="DEBUG",
            **details,
        )

    @contextmanager
    def measure(
        self,
        bucket: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> Iterator[None]:
        started_at = self.begin()
        try:
            yield
        finally:
            self.end(bucket, started_at, details=details)
