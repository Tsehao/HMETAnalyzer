"""Display models for the Events fixation-duration and main-sequence charts.

Chart values are cleaned with a 3 SD rule before bins, statistics and the fit are
computed. Stored event results are never changed.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from typing import Any
from PySide6.QtCore import QCoreApplication

FIXATION_BIN_WIDTH_MS = 50
OUTLIER_SD = 3.0
MAX_PLOTTED_POINTS = 900
_MAX_FIT_POINTS = 400
_FIT_SCALE_STEPS = 80
_CURVE_STEPS = 64


def percentile(values: Iterable[float], percent: float) -> float:
    """Return a linearly interpolated percentile."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * percent / 100.0
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _evenly_sampled(items: list[Any], limit: int) -> list[Any]:
    if len(items) <= limit:
        return items
    step = (len(items) - 1) / (limit - 1)
    return [items[round(index * step)] for index in range(limit)]


def three_sd_bounds(values: list[float]) -> tuple[float, float]:
    """Return ``mean +/- 3 SD`` for one population."""
    mean = statistics.fmean(values)
    deviation = statistics.pstdev(values, mean)
    return mean - OUTLIER_SD * deviation, mean + OUTLIER_SD * deviation


def fixation_histogram(durations: Iterable[Any]) -> dict[str, Any]:
    """Remove durations beyond mean +/- 3 SD, then build 50 ms bins and statistics."""
    values: list[float] = []
    for raw in durations:
        value = float(raw)
        if math.isfinite(value) and value >= 0:
            values.append(value)
    if not values:
        return {"edges": [], "counts": [], "mean": 0.0, "median": 0.0, "total": 0, "shown": 0}

    low, high = three_sd_bounds(values)
    cleaned = [value for value in values if low <= value <= high]
    display_max = max(float(FIXATION_BIN_WIDTH_MS), max(cleaned))
    bin_count = max(1, math.ceil(display_max / FIXATION_BIN_WIDTH_MS))
    if bin_count * FIXATION_BIN_WIDTH_MS <= display_max:
        bin_count += 1
    counts = [0] * bin_count
    for value in cleaned:
        counts[min(bin_count - 1, int(value // FIXATION_BIN_WIDTH_MS))] += 1
    return {
        "edges": [float(index * FIXATION_BIN_WIDTH_MS) for index in range(bin_count + 1)],
        "counts": [float(count) for count in counts],
        "mean": statistics.fmean(cleaned),
        "median": percentile(cleaned, 50.0),
        "total": len(values),
        "shown": len(cleaned),
    }


def _log_axis_bound(value: float, *, upper: bool) -> float:
    """Round a positive bound outward to 1, 2 or 5 times a power of ten."""
    magnitude = 10.0 ** math.floor(math.log10(value))
    steps = (1.0, 2.0, 5.0, 10.0)
    if upper:
        return next(step * magnitude for step in steps if value <= step * magnitude * (1.0 + 1e-9))
    return next(step * magnitude for step in reversed(steps) if value >= step * magnitude * (1.0 - 1e-9))


def _fit_main_sequence(points: list[tuple[float, float]]) -> tuple[float, float] | None:
    """Fit ``Vmax * (1 - exp(-A / C))`` by least squares in log velocity.

    Log residuals weight small and large saccades evenly, matching the log-log
    display and keeping high-velocity artifacts from dominating the curve.
    """
    if len(points) < 3:
        return None
    sample = _evenly_sampled(points, _MAX_FIT_POINTS)
    log_velocities = [math.log(velocity) for _amplitude, velocity in sample]
    max_amplitude = max(amplitude for amplitude, _velocity in sample)
    log_min = math.log(max(max_amplitude * 0.01, 1e-6))
    log_max = math.log(max_amplitude * 4.0)
    best: tuple[float, float, float] | None = None
    for index in range(_FIT_SCALE_STEPS):
        scale = math.exp(log_min + (log_max - log_min) * index / (_FIT_SCALE_STEPS - 1))
        log_factors = [math.log(-math.expm1(-amplitude / scale)) for amplitude, _v in sample]
        log_vmax = sum(v - f for v, f in zip(log_velocities, log_factors)) / len(sample)
        error = sum((v - log_vmax - f) ** 2 for v, f in zip(log_velocities, log_factors))
        if best is None or error < best[0]:
            best = (error, math.exp(log_vmax), scale)
    return (best[1], best[2]) if best is not None else None


def main_sequence(
    pairs: Iterable[Any],
    amplitude_unit: str | None,
    velocity_unit: str | None,
) -> dict[str, Any]:
    """Build a log-log amplitude/peak-velocity plot with its fitted curve."""
    amplitude_label = "raw" if amplitude_unit == "vendor_raw" else (amplitude_unit or "unit")
    velocity_label = "raw" if velocity_unit == "vendor_raw" else (velocity_unit or "unit/s")
    result: dict[str, Any] = {
        "points": [],
        "curve": [],
        "xMin": 0.1,
        "xMax": 100.0,
        "yMin": 1.0,
        "yMax": 1000.0,
        "xLabel": QCoreApplication.translate("EventChartModel", "Amplitude ({amplitude_label})").format(amplitude_label=amplitude_label),
        "yLabel": QCoreApplication.translate("EventChartModel", "Peak velocity ({velocity_label})").format(velocity_label=velocity_label),
        "total": 0,
        "shown": 0,
    }
    valid: list[tuple[float, float]] = []
    for pair in pairs:
        amplitude, velocity = float(pair[0]), float(pair[1])
        if (
            math.isfinite(amplitude)
            and math.isfinite(velocity)
            and amplitude > 0
            and velocity > 0
        ):
            valid.append((amplitude, velocity))
    if not valid:
        return result

    # Amplitude and velocity are strongly right-skewed: raw-unit SD is inflated
    # by the artifacts it should remove, so 3 SD is measured on the log axes.
    log_x_low, log_x_high = three_sd_bounds([math.log10(point[0]) for point in valid])
    log_y_low, log_y_high = three_sd_bounds([math.log10(point[1]) for point in valid])
    shown = [
        point
        for point in valid
        if log_x_low <= math.log10(point[0]) <= log_x_high
        and log_y_low <= math.log10(point[1]) <= log_y_high
    ]
    if not shown:
        return result
    x_low = min(point[0] for point in shown)
    x_high = max(point[0] for point in shown)
    y_low = min(point[1] for point in shown)
    y_high = max(point[1] for point in shown)
    x_min = _log_axis_bound(x_low, upper=False)
    x_max = _log_axis_bound(x_high, upper=True)
    y_min = _log_axis_bound(y_low, upper=False)
    y_max = _log_axis_bound(y_high, upper=True)
    if x_max <= x_min:
        x_max = x_min * 10.0
    if y_max <= y_min:
        y_max = y_min * 10.0
    curve: list[list[float]] = []
    fit = _fit_main_sequence(shown)
    if fit is not None and x_high > x_low:
        vmax, scale = fit
        ratio = x_high / x_low
        for index in range(_CURVE_STEPS):
            amplitude = x_low * ratio ** (index / (_CURVE_STEPS - 1))
            curve.append([amplitude, vmax * -math.expm1(-amplitude / scale)])
    result.update(
        points=[[x, y] for x, y in _evenly_sampled(shown, MAX_PLOTTED_POINTS)],
        curve=curve,
        xMin=x_min,
        xMax=x_max,
        yMin=y_min,
        yMax=y_max,
        total=len(valid),
        shown=len(shown),
    )
    return result
