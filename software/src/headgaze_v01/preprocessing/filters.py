"""Filter kernels over plain arrays.

``t_us`` holds sample times in microseconds and ``values`` has one row per
sample and one column per coordinate.  The kernels work for scene pixels
(two columns) and for 3D directions (three columns).
"""

from __future__ import annotations

import math

import numpy as np

# A longer pause starts a new movement: no filter state or window crosses it.
RESET_GAP_US = 100_000
_FIT_CHUNK_ROWS = 20_000


def contiguous_segments(
    t_us: np.ndarray, usable: np.ndarray, max_step_us: float
) -> list[tuple[int, int]]:
    """Return ``[start, stop)`` runs of neighbouring usable rows.

    A run ends at an unusable row, at a step longer than ``max_step_us``, or
    where time does not move forward.
    """

    rows = np.flatnonzero(usable)
    if len(rows) == 0:
        return []
    steps = np.diff(t_us[rows])
    breaks = np.flatnonzero((np.diff(rows) != 1) | ~((steps > 0) & (steps <= max_step_us)))
    starts = np.r_[0, breaks + 1]
    stops = np.r_[breaks, len(rows) - 1]
    return [(int(rows[a]), int(rows[b]) + 1) for a, b in zip(starts, stops)]


def one_euro(
    t_us: np.ndarray,
    values: np.ndarray,
    *,
    min_cutoff: float,
    beta: float,
    d_cutoff: float,
) -> np.ndarray:
    """One Euro filter that uses the real time between samples.

    It restarts after a pause longer than :data:`RESET_GAP_US`, or when time
    does not move forward.
    """

    out = np.array(values, dtype=np.float64)
    elapsed_s = (np.diff(t_us) / 1_000_000.0).tolist()
    reset_s = RESET_GAP_US / 1_000_000.0
    turn = 2.0 * math.pi
    for column in range(out.shape[1]):
        raw = out[:, column].tolist()
        smoothed = list(raw)
        speed = 0.0
        for i in range(1, len(raw)):
            dt = elapsed_s[i - 1]
            if not 0.0 < dt <= reset_s:
                speed = 0.0
                continue
            ratio = turn * d_cutoff * dt
            weight = ratio / (1.0 + ratio)
            speed = weight * (raw[i] - raw[i - 1]) / dt + (1.0 - weight) * speed
            ratio = turn * (min_cutoff + beta * abs(speed)) * dt
            weight = ratio / (1.0 + ratio)
            smoothed[i] = weight * raw[i] + (1.0 - weight) * smoothed[i - 1]
        out[:, column] = smoothed
    return out


def heuristic(values: np.ndarray, look_ahead: int) -> np.ndarray:
    """Replace one-sample peaks with the closer neighbour, without any delay.

    Each result belongs to the centre of its window.  The first and last
    ``look_ahead`` samples have no full window and keep their values.
    """

    out = np.array(values, dtype=np.float64)
    for column in range(out.shape[1]):
        series = out[:, column].tolist()
        for centre in range(look_ahead, len(series) - look_ahead):
            value = series[centre]
            for offset in range(1, look_ahead + 1):
                before, after = series[centre - offset], series[centre + offset]
                if before < value > after or before > value < after:
                    value = before if abs(before - value) < abs(after - value) else after
            series[centre] = value
        out[:, column] = series
    return out


def savitzky_golay(
    t_us: np.ndarray, values: np.ndarray, window: int, order: int
) -> np.ndarray:
    """Savitzky-Golay smoothing of one segment, fitted at the real sample times.

    A polynomial is fitted to ``window`` neighbouring samples and evaluated at
    each sample.  Near the ends the first or last full window is used.  On
    evenly spaced data this equals ``scipy.signal.savgol_filter`` with
    ``mode="interp"``; uneven spacing needs no resampling.
    """

    count = len(t_us)
    times = np.asarray(t_us, dtype=np.float64)
    first = np.clip(np.arange(count) - window // 2, 0, count - window)
    out = np.empty((count, values.shape[1]), dtype=np.float64)
    offsets = np.arange(window)
    constant = np.zeros((order + 1, 1))
    constant[0, 0] = 1.0
    for start in range(0, count, _FIT_CHUNK_ROWS):
        rows = np.arange(start, min(count, start + _FIT_CHUNK_ROWS))
        index = first[rows][:, None] + offsets
        position = times[index] - times[rows][:, None]
        # Scaled positions keep the small normal equations well conditioned.
        position /= np.abs(position).max(axis=1, keepdims=True)
        powers = position[:, :, None] ** np.arange(order + 1)
        normal = np.einsum("nwi,nwj->nij", powers, powers)
        solved = np.linalg.solve(normal, np.broadcast_to(constant, (len(rows), order + 1, 1)))
        weights = np.einsum("nwi,ni->nw", powers, solved[:, :, 0])
        out[rows] = np.einsum("nw,nwd->nd", weights, values[index])
    return out
