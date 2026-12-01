from __future__ import annotations

import numpy as np
import pyarrow as pa

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.preprocessing import filters
from headgaze_v01.preprocessing.config import SmoothingConfig
from headgaze_v01.preprocessing.method_registry import resolve_handler
from headgaze_v01.preprocessing.protocol import SmoothingCarryState


def _data_column_names(schema: pa.Schema) -> tuple[str, str, str]:
    """Return the canonical processed-coordinate / validity column names."""
    x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in schema.names else "gaze_x_px"
    y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in schema.names else "gaze_y_px"
    valid_name = "preprocess_valid" if "preprocess_valid" in schema.names else "gaze_valid"
    return x_name, y_name, valid_name


def _valid_flags(valid_col):
    """Samples whose validity flag equals 1.

    Same rule as ``interpolation.py`` and ``validity.py``: NULL (NaN) and codes
    such as 0, 2 or -1 are not valid. Python truthiness would wrongly count
    NULL and codes other than 0 as valid.
    """
    import numpy as np

    return np.asarray(valid_col == 1, dtype=bool)


def _timestamp_present(batch: pa.RecordBatch, t_col):
    """True where ``t_session_us`` is neither NULL nor NaN."""
    import numpy as np

    present = np.asarray(batch.column("t_session_us").is_valid().to_numpy(zero_copy_only=False), dtype=bool)
    if t_col.dtype.kind == "f":
        present &= ~np.isnan(t_col)
    return present


def _replace_columns(
    batch: pa.RecordBatch,
    x_name: str,
    y_name: str,
    smoothed_x,
    smoothed_y,
) -> pa.RecordBatch:
    arrays = []
    for name, col in zip(batch.schema.names, batch.columns):
        if name == x_name:
            arrays.append(pa.array(smoothed_x))
        elif name == y_name:
            arrays.append(pa.array(smoothed_y))
        else:
            arrays.append(col)
    return pa.RecordBatch.from_arrays(arrays, schema=batch.schema)

DEFAULT_POLY_ORDER = 2

# Upper bound on gathered elements per 2-D reduction chunk (bounds peak memory).
_GATHER_CHUNK_ELEMENTS = 1 << 20


def _windowed_statistics(
    all_t,
    all_x,
    all_y,
    query_t,
    half_window_us: float,
    *,
    use_mean: bool,
):
    """Mean (or median) of the samples around each query time.

    Window membership is ``searchsorted(all_t, t - half, 'left') <= j <
    searchsorted(all_t, t + half, 'right')``. Returns ``(stat_x, stat_y,
    has_window)`` aligned with ``query_t``; entries where ``has_window`` is
    False are left at zero and must not be used. Queries are grouped by window
    length and each group is reduced as one 2-D array. NumPy reduces every row
    of a C-contiguous array with the same summation as the 1-D call, so the
    results are bit-identical to the per-sample loop.
    """
    import numpy as np

    n_query = len(query_t)
    if bool(np.all(all_t[1:] >= all_t[:-1])):
        # Sorted haystack (NaN fails the comparison): batched binary search gives
        # the same unique insertion points as scalar calls.
        left = np.searchsorted(all_t, query_t - half_window_us, side="left")
        right = np.searchsorted(all_t, query_t + half_window_us, side="right")
    else:
        left = np.empty(n_query, dtype=np.intp)
        right = np.empty(n_query, dtype=np.intp)
        for k in range(n_query):
            t_i = query_t[k]
            left[k] = np.searchsorted(all_t, t_i - half_window_us, side="left")
            right[k] = np.searchsorted(all_t, t_i + half_window_us, side="right")

    counts = right - left
    has_window = counts > 0
    stat_x = np.zeros(n_query, dtype=np.float64)
    stat_y = np.zeros(n_query, dtype=np.float64)
    reduce = np.mean if use_mean else np.median

    for length in np.unique(counts[has_window]):
        length = int(length)
        rows = np.flatnonzero(counts == length)
        span = np.arange(length, dtype=np.intp)
        step = max(1, _GATHER_CHUNK_ELEMENTS // length)
        for start in range(0, len(rows), step):
            chunk = rows[start:start + step]
            index = left[chunk][:, None] + span[None, :]
            stat_x[chunk] = reduce(all_x[index], axis=1)
            stat_y[chunk] = reduce(all_y[index], axis=1)

    return stat_x, stat_y, has_window


def apply_gaze_smoothing(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Applies smoothing algorithm across continuous valid gaze samples.

    The function prefers processed columns (``gaze_x_processed_px``,
    ``gaze_y_processed_px`` and ``preprocess_valid``) when they are present so
    raw canonical columns remain untouched.

    The method is looked up in the preprocessing method registry
    (:mod:`headgaze_v01.preprocessing.method_registry`) and its handler runs.
    """
    if not config.enabled or config.method == "none":
        return batch, carry

    x_name, y_name, _ = _data_column_names(batch.schema)
    if x_name not in batch.schema.names or y_name not in batch.schema.names:
        return batch, carry
    if "t_session_us" not in batch.schema.names:
        return batch, carry

    handler = resolve_handler("smoothing", config.method)
    return handler(batch, config, carry)


def handle_moving_average(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``moving_average`` (time-windowed mean)."""
    return _apply_windowed(batch, config, carry, use_mean=True)


def handle_median(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``median`` (time-windowed median)."""
    return _apply_windowed(batch, config, carry, use_mean=False)


def handle_heuristic(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``heuristic`` (look-ahead peak filter)."""
    return _apply_values(batch, config, carry)


def handle_one_euro(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``one_euro`` (One Euro filter per axis)."""
    return _apply_values(batch, config, carry)


def handle_savitzky_golay(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``savitzky_golay`` (local polynomial fit)."""
    return _apply_values(batch, config, carry)


def _apply_windowed(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
    *,
    use_mean: bool,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Time-windowed moving average (``use_mean``) or median over valid samples."""
    import numpy as np

    x_name, y_name, valid_name = _data_column_names(batch.schema)
    x_col = batch.column(x_name).to_numpy(zero_copy_only=False)
    y_col = batch.column(y_name).to_numpy(zero_copy_only=False)
    t_col = batch.column("t_session_us").to_numpy(zero_copy_only=False)
    valid_col = batch.column(valid_name).to_numpy(zero_copy_only=False)
    # Smoothable samples: validity flag == 1 AND a present timestamp. Samples
    # with a NULL/NaN timestamp are left untouched and never enter windows or carry.
    smoothable = _valid_flags(valid_col) & _timestamp_present(batch, t_col)

    # Time-windowed moving average and median are implemented using real sample
    # timestamps with binary search; the window is centred on each valid sample.
    window_us = max(1, (config.window_ms or 0) * 1000)
    half_window_us = window_us / 2.0
    smoothed_x = np.copy(x_col).astype(np.float64)
    smoothed_y = np.copy(y_col).astype(np.float64)

    valid_in_batch = np.flatnonzero(smoothable)
    if len(valid_in_batch) == 0:
        return batch, carry

    # Extract trailing valid samples from carry
    trailing_t = [float(s["t"]) for s in getattr(carry, "trailing_samples", ())]
    trailing_x = [float(s["x"]) for s in getattr(carry, "trailing_samples", ())]
    trailing_y = [float(s["y"]) for s in getattr(carry, "trailing_samples", ())]

    curr_t = t_col[valid_in_batch].astype(np.float64)
    curr_x = x_col[valid_in_batch].astype(np.float64)
    curr_y = y_col[valid_in_batch].astype(np.float64)

    all_t = np.concatenate([trailing_t, curr_t]) if trailing_t else curr_t
    all_x = np.concatenate([trailing_x, curr_x]) if trailing_x else curr_x
    all_y = np.concatenate([trailing_y, curr_y]) if trailing_y else curr_y

    stat_x, stat_y, has_window = _windowed_statistics(
        all_t,
        all_x,
        all_y,
        curr_t,
        half_window_us,
        use_mean=use_mean,
    )
    smoothed_x[valid_in_batch[has_window]] = stat_x[has_window]
    smoothed_y[valid_in_batch[has_window]] = stat_y[has_window]

    # Carry trailing samples forward for consecutive batches
    last_t = all_t[-1]
    cutoff_t = last_t - half_window_us
    tail_start = int(np.searchsorted(all_t, cutoff_t, side="left"))
    carry.trailing_samples = [
        {"t": int(all_t[j]), "x": float(all_x[j]), "y": float(all_y[j])}
        for j in range(tail_start, len(all_t))
    ]
    carry.last_t_session_us = int(last_t)

    return _replace_columns(batch, x_name, y_name, smoothed_x, smoothed_y), carry


def _apply_values(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Smooth the scene coordinates of one whole recording."""

    x_name, y_name, valid_name = _data_column_names(batch.schema)
    values = np.column_stack(
        [
            batch.column(name).cast(pa.float64()).to_numpy(zero_copy_only=False)
            for name in (x_name, y_name)
        ]
    )
    t_col = batch.column("t_session_us").to_numpy(zero_copy_only=False)
    valid_col = batch.column(valid_name).to_numpy(zero_copy_only=False)
    usable = (
        _valid_flags(valid_col)
        & _timestamp_present(batch, t_col)
        & np.isfinite(values).all(axis=1)
    )
    result = smooth_values(t_col, values, usable, config)
    if result is None or not usable.any():
        return batch, carry
    return _replace_columns(batch, x_name, y_name, result[:, 0], result[:, 1]), carry


def _savitzky_golay_window(
    t_us: np.ndarray, segments: list[tuple[int, int]], window_us: float, order: int
) -> int:
    """Return the odd window length in samples, or explain why it is too short."""

    steps = [np.diff(t_us[start:stop]) for start, stop in segments if stop - start > 1]
    if not steps:
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Savitzky-Golay has no continuous data within this window. Use a longer window.")),
            recoverable=True,
        )
    window = max(1, round(window_us / float(np.median(np.concatenate(steps)))))
    window += 1 - window % 2
    if window < order + 2:
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(
                QT_TRANSLATE_NOOP("HeadGazeCore", "The Savitzky-Golay window covers only {window} samples here, but polynomial order {order} needs at least {needed}. Use a longer window or a lower order."),
                window=window,
                order=order,
                needed=order + 2,
            ),
            recoverable=True,
        )
    if not any(stop - start >= window for start, stop in segments):
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(
                QT_TRANSLATE_NOOP("HeadGazeCore", "No continuous part of this recording has the {window} samples that Savitzky-Golay needs. Use a shorter window."),
                window=window,
            ),
            recoverable=True,
        )
    return window


def smooth_values(
    t_us: np.ndarray,
    values: np.ndarray,
    usable: np.ndarray,
    config: SmoothingConfig,
) -> np.ndarray | None:
    """Smooth the ``usable`` rows of ``values`` with a built-in method.

    Other rows keep their values.  Returns ``None`` for a plugin method, which
    only knows the scene-coordinate table.
    """

    out = np.array(values, dtype=np.float64)
    rows = np.flatnonzero(usable)
    if config.method not in (
        "moving_average", "median", "one_euro", "heuristic", "savitzky_golay"
    ):
        return None
    if len(rows) == 0:
        return out
    times = np.asarray(t_us, dtype=np.float64)

    if config.method in ("moving_average", "median"):
        window_us = max(1, (config.window_ms or 0) * 1000)
        for column in range(out.shape[1]):
            series = values[rows, column].astype(np.float64)
            result, _, has_window = _windowed_statistics(
                times[rows],
                series,
                series,
                times[rows],
                window_us / 2.0,
                use_mean=config.method == "moving_average",
            )
            out[rows[has_window], column] = result[has_window]
        return out

    if config.method == "one_euro":
        out[rows] = filters.one_euro(
            times[rows],
            out[rows],
            min_cutoff=config.min_cutoff,
            beta=config.beta_,
            d_cutoff=config.d_cutoff,
        )
        return out

    if config.method == "heuristic":
        for start, stop in filters.contiguous_segments(times, usable, filters.RESET_GAP_US):
            out[start:stop] = filters.heuristic(out[start:stop], config.look_ahead)
        return out

    window_us = float(config.window_ms * 1000)
    order = config.poly_order if config.poly_order is not None else DEFAULT_POLY_ORDER
    # A step longer than the window would make the fit bridge a pause.
    segments = filters.contiguous_segments(times, usable, window_us)
    window = _savitzky_golay_window(times, segments, window_us, order)
    for start, stop in segments:
        if stop - start >= window:
            out[start:stop] = filters.savitzky_golay(
                times[start:stop], out[start:stop], window, order
            )
    return out
