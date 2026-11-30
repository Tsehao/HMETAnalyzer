from __future__ import annotations

import pyarrow as pa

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
    """Mean (or median) per query window; ``hmet_native`` when possible.

    The native kernel ``windowed_statistics`` is used only for a sorted,
    NaN-free ``all_t`` and a NaN-free ``query_t``. Every other case, and any
    kernel failure, runs :func:`_windowed_statistics_numpy`. Both paths give
    bit-identical results.
    """
    import numpy as np

    from headgaze_v01 import native

    def _numpy():
        return _windowed_statistics_numpy(
            all_t, all_x, all_y, query_t, half_window_us, use_mean=use_mean
        )

    if (
        native.kernel("windowed_statistics") is None
        or not bool(np.all(all_t[1:] >= all_t[:-1]))
        or bool(np.isnan(all_t).any())
        or bool(np.isnan(query_t).any())
    ):
        return _numpy()

    args = (
        np.ascontiguousarray(all_t, dtype=np.float64),
        np.ascontiguousarray(all_x, dtype=np.float64),
        np.ascontiguousarray(all_y, dtype=np.float64),
        np.ascontiguousarray(query_t, dtype=np.float64),
        float(half_window_us),
        bool(use_mean),
    )
    return native.run("windowed_statistics", args, _numpy)


def _windowed_statistics_numpy(
    all_t,
    all_x,
    all_y,
    query_t,
    half_window_us: float,
    *,
    use_mean: bool,
):
    """NumPy reference for :func:`_windowed_statistics`.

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
    return _apply_recursive(batch, config, carry)


def handle_one_euro(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Registry handler for ``one_euro`` (One Euro filter per axis)."""
    return _apply_recursive(batch, config, carry)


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


def _apply_recursive(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Sample-by-sample heuristic and One Euro filters with per-stream state in ``carry``."""
    import numpy as np

    x_name, y_name, valid_name = _data_column_names(batch.schema)
    x_col = batch.column(x_name).to_numpy(zero_copy_only=False)
    y_col = batch.column(y_name).to_numpy(zero_copy_only=False)
    t_col = batch.column("t_session_us").to_numpy(zero_copy_only=False)
    valid_col = batch.column(valid_name).to_numpy(zero_copy_only=False)
    # Smoothable samples: validity flag == 1 AND a present timestamp. Samples
    # with a NULL/NaN timestamp are left untouched and never enter windows or carry.
    smoothable = _valid_flags(valid_col) & _timestamp_present(batch, t_col)

    from headgaze_v01.preprocessing.filters import HeuristicFilter, OneEuroFilter

    # Initialize filter in carry state if not present
    if "filter_obj" not in carry.filter_objs:
        if config.method == "heuristic":
            carry.filter_objs["filter_obj"] = HeuristicFilter(look_ahead=config.look_ahead)
        else:
            carry.filter_objs["filter_obj_x"] = OneEuroFilter(
                freq=60.0,
                min_cutoff=config.min_cutoff,
                beta_=config.beta_,
                d_cutoff=config.d_cutoff,
            )
            carry.filter_objs["filter_obj_y"] = OneEuroFilter(
                freq=60.0,
                min_cutoff=config.min_cutoff,
                beta_=config.beta_,
                d_cutoff=config.d_cutoff,
            )
            carry.filter_objs["filter_obj"] = True

    smoothed_x = np.copy(x_col).astype(np.float64)
    smoothed_y = np.copy(y_col).astype(np.float64)

    for i in range(len(x_col)):
        if smoothable[i]:
            if config.method == "heuristic":
                filter_obj = carry.filter_objs["filter_obj"]
                res = filter_obj.filter_values([x_col[i], y_col[i]], t_col[i])
                smoothed_x[i] = res[0]
                smoothed_y[i] = res[1]
            else:
                fx = carry.filter_objs["filter_obj_x"]
                fy = carry.filter_objs["filter_obj_y"]
                smoothed_x[i] = fx.filter(x_col[i], t_col[i])
                smoothed_y[i] = fy.filter(y_col[i], t_col[i])

    return _replace_columns(batch, x_name, y_name, smoothed_x, smoothed_y), carry
