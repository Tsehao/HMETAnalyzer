"""Background, display-only GPS speed derivatives on the session clock."""

from __future__ import annotations

import math
from collections import OrderedDict

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot

from hmet_analyzer.application.dto.gps import GpsTrackView

AccelerationSegments = tuple[tuple[tuple[int, float], ...], ...]
MAX_DERIVATIVE_GAP_US = 5_000_000


def calculate_acceleration(track: GpsTrackView) -> AccelerationSegments:
    """Return dv/dt at each interval's trailing sample, in m/s².

    Missing/invalid speeds, non-increasing clocks and gaps over five seconds
    break curves. The first point has no derivative; no zero or smoothed
    sample is invented. The source DTO is never modified.
    """
    if not track.aligned:
        return ()
    segments = []
    current = []
    previous = None
    for point in track.points:
        speed = point.speed_mps
        if speed is None or not math.isfinite(speed) or speed < 0:
            if current:
                segments.append(tuple(current))
            current = []
            previous = None
            continue
        timestamp = int(point.t_session_us)
        if previous is not None:
            delta_us = timestamp - previous[0]
            if 0 < delta_us <= MAX_DERIVATIVE_GAP_US:
                current.append((timestamp, (float(speed) - previous[1]) * 1_000_000.0 / delta_us))
            else:
                if current:
                    segments.append(tuple(current))
                current = []
        previous = (timestamp, float(speed))
    if current:
        segments.append(tuple(current))
    return tuple(segments)


class _AccelerationSignals(QObject):
    completed = Signal(int, object, str)


class _AccelerationJob(QRunnable):
    def __init__(self, generation: int, track: GpsTrackView, signals: _AccelerationSignals) -> None:
        super().__init__()
        self._generation = generation
        self._track = track
        self._signals = signals

    def run(self) -> None:
        try:
            values = calculate_acceleration(self._track)
            error = ""
        except (TypeError, ValueError, ArithmeticError) as failure:
            values, error = (), str(failure)
        try:
            self._signals.completed.emit(self._generation, values, error)
        except RuntimeError:
            # A closed page may destroy its parent-owned emitter while a
            # superseded job finishes. No widget/result consumer remains.
            return


class GpsAccelerationLoader(QObject):
    """Compute only on request; reject stale work after a recording switch.

    A bounded two-track cache makes revisiting the same immutable projection
    immediate. The resident signal emitter prevents QRunnable/GC races.
    """

    status_changed = Signal(str)
    series_ready = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._generation = 0
        self._track = None
        self._inflight = False
        self._cache: OrderedDict[int, tuple[GpsTrackView, AccelerationSegments]] = OrderedDict()
        self._signals = _AccelerationSignals(self)
        self._signals.completed.connect(self._completed, Qt.ConnectionType.QueuedConnection)

    def clear(self) -> None:
        self._generation += 1
        self._track = None
        self._inflight = False
        self.series_ready.emit(())
        self.status_changed.emit("")

    def request(self, track: GpsTrackView | None) -> None:
        if track is None or not track.aligned or not track.points:
            self.clear()
            self.status_changed.emit("加速度：无可用 GPS 数据")
            return
        if self._inflight and self._track is track:
            return
        self._generation += 1
        self._track = track
        cached = self._cache.get(id(track))
        if cached is not None and cached[0] is track:
            self._cache.move_to_end(id(track))
            self._inflight = False
            self.series_ready.emit(cached[1])
            self._show_complete(cached[1])
            return
        self._inflight = True
        self.series_ready.emit(())
        self.status_changed.emit("加速度：正在计算…")
        QThreadPool.globalInstance().start(_AccelerationJob(self._generation, track, self._signals))

    @Slot(int, object, str)
    def _completed(self, generation: int, values: AccelerationSegments, error: str) -> None:
        if generation != self._generation:
            return
        self._inflight = False
        if error:
            self.status_changed.emit(f"加速度：计算失败（{error}）")
            return
        track = self._track
        if track is not None:
            self._cache[id(track)] = (track, values)
            while len(self._cache) > 2:
                self._cache.popitem(last=False)
        self.series_ready.emit(values)
        self._show_complete(values)

    def _show_complete(self, values: AccelerationSegments) -> None:
        count = sum(len(segment) for segment in values)
        self.status_changed.emit(
            f"加速度：计算完成（{count} 点）" if count else "加速度：无有效速度区间"
        )
