from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.preprocessing.config import InterpolationConfig
from headgaze_v01.preprocessing.method_registry import resolve_handler
from headgaze_v01.preprocessing.protocol import GapCarryState


def _column_names(schema: pa.Schema) -> tuple[str, str, str, str, str]:
    """Resolve processed/raw coordinate and validity column names."""
    x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in schema.names else "gaze_x_px"
    y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in schema.names else "gaze_y_px"
    valid_name = "preprocess_valid" if "preprocess_valid" in schema.names else "gaze_valid"
    interpolated_name = "interpolated" if "interpolated" in schema.names else ""
    reason_name = "preprocess_reason" if "preprocess_reason" in schema.names else ""
    return x_name, y_name, valid_name, interpolated_name, reason_name


# Valid samples used on each side of a gap by the cubic spline.
_SPLINE_SIDE = 5
# How far a spline may leave the range of those samples, as a share of the range.
# Noise beside a long gap can otherwise swing the curve thousands of pixels away.
_SPLINE_MARGIN = 0.5


@dataclass(frozen=True)
class GapFill:
    """Result of :func:`fill_short_gaps`."""

    values: np.ndarray
    filled: np.ndarray
    # Filled rows where a line replaced the cubic spline: too few neighbours, or
    # the curve left the range of the surrounding samples.
    linear_fallback: np.ndarray


def _side(anchors: np.ndarray, t_us: np.ndarray, start: int, step: int, max_gap_us: float) -> list[int]:
    """Walk away from a gap over up to ``_SPLINE_SIDE`` anchors, never across a long gap."""

    rows = [int(anchors[start])]
    position = start + step
    while len(rows) < _SPLINE_SIDE and 0 <= position < len(anchors):
        row = int(anchors[position])
        if not 0 < (t_us[row] - t_us[rows[-1]]) * step <= max_gap_us:
            break
        rows.append(row)
        position += step
    return rows


def fill_short_gaps(
    t_us: np.ndarray,
    values: np.ndarray,
    valid: np.ndarray,
    config: InterpolationConfig,
) -> GapFill | None:
    """Fill whole gaps whose surrounding valid samples are close enough in time.

    The gap length is the time between the valid samples on either side.  A
    longer gap is left untouched from end to end, and so are gaps at the start
    or end of a recording.  Returns ``None`` for a plugin method.
    """

    if config.method not in ("linear", "cubic_spline"):
        return None
    times = np.asarray(t_us, dtype=np.float64)
    out = np.array(values, dtype=np.float64)
    filled = np.zeros(len(times), dtype=bool)
    fallback = np.zeros(len(times), dtype=bool)
    usable = valid & np.isfinite(times) & np.isfinite(out).all(axis=1)
    anchors = np.flatnonzero(usable)
    missing = np.flatnonzero(~usable)
    max_gap_us = np.inf if config.max_gap_ms is None else config.max_gap_ms * 1000.0
    if len(anchors) < 2 or len(missing) == 0:
        return GapFill(out, filled, fallback)

    after = np.searchsorted(anchors, missing)
    inside = (after > 0) & (after < len(anchors))
    missing, after = missing[inside], after[inside]
    left, right = anchors[after - 1], anchors[after]
    span = times[right] - times[left]
    keep = (
        (span > 0)
        & (span <= max_gap_us)
        & (times[missing] > times[left])
        & (times[missing] < times[right])
    )
    missing, after, left, right, span = (
        item[keep] for item in (missing, after, left, right, span)
    )
    weight = ((times[missing] - times[left]) / span)[:, None]
    out[missing] = out[left] * (1.0 - weight) + out[right] * weight
    filled[missing] = True

    if config.method == "cubic_spline":
        from scipy.interpolate import CubicSpline

        source = np.asarray(values, dtype=np.float64)
        for gap in np.unique(after):
            first, last = np.searchsorted(after, (gap, gap + 1))
            rows = missing[first:last]
            before_gap = _side(anchors, times, int(gap) - 1, -1, max_gap_us)
            after_gap = _side(anchors, times, int(gap), 1, max_gap_us)
            if len(before_gap) < 2 or len(after_gap) < 2:
                fallback[rows] = True
                continue
            knots = np.array(before_gap[::-1] + after_gap)
            origin = times[knots[0]]
            spline = CubicSpline((times[knots] - origin) / 1e6, source[knots])
            curve = spline((times[rows] - origin) / 1e6)
            low, high = source[knots].min(axis=0), source[knots].max(axis=0)
            # The tiny allowance keeps constant data from failing on rounding.
            margin = (high - low) * _SPLINE_MARGIN + 1e-9 * (1.0 + np.abs(high))
            if ((curve < low - margin) | (curve > high + margin)).any():
                fallback[rows] = True
                continue
            out[rows] = curve
    return GapFill(out, filled, fallback)


def reconstruct_short_gaps(
    batch: pa.RecordBatch,
    config: InterpolationConfig,
    carry: GapCarryState,
) -> tuple[pa.RecordBatch, GapCarryState, list[dict[str, Any]]]:
    """Reconstructs short invalid gaze gaps according to interpolation configuration.

    The function writes only canonical processed columns
    (``gaze_x_processed_px`` / ``gaze_y_processed_px``), never the raw canonical
    columns. Pass a whole recording: a gap cut off by the end of the batch cannot
    be measured and is not filled. Reconstructed samples are marked valid through ``preprocess_valid``
    and ``interpolated`` so quality metrics and downstream detectors agree.

    The method is looked up in the preprocessing method registry
    (:mod:`headgaze_v01.preprocessing.method_registry`) and its handler runs.
    """
    if not config.enabled or config.method == "none":
        return batch, carry, []

    handler = resolve_handler("interpolation", config.method)
    return handler(batch, config, carry)


def handle_linear(
    batch: pa.RecordBatch,
    config: InterpolationConfig,
    carry: GapCarryState,
) -> tuple[pa.RecordBatch, GapCarryState, list[dict[str, Any]]]:
    """Registry handler for ``linear`` interpolation."""
    return _reconstruct_short_gaps_impl(batch, config, carry)


def handle_cubic_spline(
    batch: pa.RecordBatch,
    config: InterpolationConfig,
    carry: GapCarryState,
) -> tuple[pa.RecordBatch, GapCarryState, list[dict[str, Any]]]:
    """Registry handler for ``cubic_spline`` interpolation."""
    return _reconstruct_short_gaps_impl(batch, config, carry)


def _reconstruct_short_gaps_impl(
    batch: pa.RecordBatch,
    config: InterpolationConfig,
    carry: GapCarryState,
) -> tuple[pa.RecordBatch, GapCarryState, list[dict[str, Any]]]:
    """Fill short gaps in the scene coordinates of one whole recording."""

    x_name, y_name, valid_name, interpolated_name, reason_name = _column_names(batch.schema)
    if not {x_name, y_name, valid_name, "t_session_us"} <= set(batch.schema.names):
        return batch, carry, []

    values = np.column_stack(
        [
            batch.column(name).cast(pa.float64()).to_numpy(zero_copy_only=False)
            for name in (x_name, y_name)
        ]
    )
    times = batch.column("t_session_us").cast(pa.float64()).to_numpy(zero_copy_only=False)
    valid = np.asarray(
        batch.column(valid_name).cast(pa.int64()).fill_null(0).to_numpy(zero_copy_only=False) == 1
    )
    result = fill_short_gaps(times, values, valid, config)
    if result is None:
        raise HeadGazeError(
            ErrorCode.NOT_IMPLEMENTED,
            f"Unsupported interpolation method: '{config.method}'",
        )
    rows = np.flatnonzero(result.filled)
    if len(rows) == 0:
        return batch, carry, []

    # Only filled rows change. Flags and reasons of all other rows are kept.
    filled = pa.array(result.filled)
    columns = {name: batch.column(name) for name in batch.schema.names}
    for index, name in enumerate((x_name, y_name)):
        columns[name] = pa.array(result.values[:, index], from_pandas=True)
    valid_type = batch.schema.field(valid_name).type
    columns[valid_name] = pc.if_else(
        filled, pa.scalar(1).cast(valid_type), columns[valid_name]
    )
    if interpolated_name:
        columns[interpolated_name] = pc.or_(columns[interpolated_name].fill_null(False), filled)
    if reason_name:
        columns[reason_name] = pc.if_else(
            filled, pa.scalar("interpolated", pa.string()), columns[reason_name]
        )
    output = pa.RecordBatch.from_arrays(
        [
            columns[field.name].cast(field.type)
            if columns[field.name].type != field.type
            else columns[field.name]
            for field in batch.schema
        ],
        schema=batch.schema,
    )

    reconstructed: list[dict[str, Any]] = []
    if "sample_id" in batch.schema.names:
        taken = pa.array(rows, type=pa.int64())
        reconstructed = [
            {
                "sample_id": sample_id,
                "t_session_us": int(time_us),
                "method": "linear" if linear else config.method,
            }
            for sample_id, time_us, linear in zip(
                batch.column("sample_id").take(taken).to_pylist(),
                batch.column("t_session_us").take(taken).to_pylist(),
                result.linear_fallback[rows].tolist(),
            )
        ]
    return output, carry, reconstructed
