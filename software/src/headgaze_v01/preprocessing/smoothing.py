from __future__ import annotations

import pyarrow as pa

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.preprocessing.config import SmoothingConfig
from headgaze_v01.preprocessing.protocol import SmoothingCarryState


def _data_column_names(schema: pa.Schema) -> tuple[str, str, str]:
    """Return the canonical processed-coordinate / validity column names."""
    x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in schema.names else "gaze_x_px"
    y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in schema.names else "gaze_y_px"
    valid_name = "preprocess_valid" if "preprocess_valid" in schema.names else "gaze_valid"
    return x_name, y_name, valid_name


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


def apply_gaze_smoothing(
    batch: pa.RecordBatch,
    config: SmoothingConfig,
    carry: SmoothingCarryState,
) -> tuple[pa.RecordBatch, SmoothingCarryState]:
    """Applies smoothing algorithm across continuous valid gaze samples.

    The function prefers processed columns (``gaze_x_processed_px``,
    ``gaze_y_processed_px`` and ``preprocess_valid``) when they are present so
    raw canonical columns remain untouched.
    """
    if not config.enabled or config.method == "none":
        return batch, carry

    import numpy as np

    x_name, y_name, valid_name = _data_column_names(batch.schema)
    if x_name not in batch.schema.names or y_name not in batch.schema.names:
        return batch, carry
    if "t_session_us" not in batch.schema.names:
        return batch, carry

    x_col = batch.column(x_name).to_numpy(zero_copy_only=False)
    y_col = batch.column(y_name).to_numpy(zero_copy_only=False)
    t_col = batch.column("t_session_us").to_numpy(zero_copy_only=False)
    valid_col = batch.column(valid_name).to_numpy(zero_copy_only=False)

    # Time-windowed moving average and median are implemented using real sample
    # timestamps with binary search; the window is centred on each valid sample.
    if config.method in ("moving_average", "median"):
        window_us = max(1, (config.window_ms or 0) * 1000)
        half_window_us = window_us / 2.0
        smoothed_x = np.copy(x_col).astype(np.float64)
        smoothed_y = np.copy(y_col).astype(np.float64)

        valid_in_batch = np.where(valid_col)[0]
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

        for k, i in enumerate(valid_in_batch):
            t_i = curr_t[k]
            left_idx = int(np.searchsorted(all_t, t_i - half_window_us, side="left"))
            right_idx = int(np.searchsorted(all_t, t_i + half_window_us, side="right"))
            win_x = all_x[left_idx:right_idx]
            win_y = all_y[left_idx:right_idx]
            if len(win_x) > 0:
                if config.method == "moving_average":
                    smoothed_x[i] = float(np.mean(win_x))
                    smoothed_y[i] = float(np.mean(win_y))
                else:
                    smoothed_x[i] = float(np.median(win_x))
                    smoothed_y[i] = float(np.median(win_y))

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

    if config.method == "savitzky_golay":
        raise HeadGazeError(
            ErrorCode.NOT_IMPLEMENTED,
            "Smoothing method 'savitzky_golay' is not implemented in this version",
        )

    if config.method in ("heuristic", "one_euro"):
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
            if valid_col[i]:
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

    raise HeadGazeError(
        ErrorCode.NOT_IMPLEMENTED,
        f"Unsupported smoothing method: '{config.method}'",
    )
