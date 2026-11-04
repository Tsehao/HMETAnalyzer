from __future__ import annotations

from typing import Any
import pyarrow as pa

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.preprocessing.config import InterpolationConfig
from headgaze_v01.preprocessing.protocol import GapCarryState


def _column_names(schema: pa.Schema) -> tuple[str, str, str, str, str]:
    """Resolve processed/raw coordinate and validity column names."""
    x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in schema.names else "gaze_x_px"
    y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in schema.names else "gaze_y_px"
    valid_name = "preprocess_valid" if "preprocess_valid" in schema.names else "gaze_valid"
    interpolated_name = "interpolated" if "interpolated" in schema.names else ""
    reason_name = "preprocess_reason" if "preprocess_reason" in schema.names else ""
    return x_name, y_name, valid_name, interpolated_name, reason_name


def reconstruct_short_gaps(
    batch: pa.RecordBatch,
    config: InterpolationConfig,
    carry: GapCarryState,
) -> tuple[pa.RecordBatch, GapCarryState, list[dict[str, Any]]]:
    """Reconstructs short invalid gaze gaps according to interpolation configuration.

    The function writes only canonical processed columns
    (``gaze_x_processed_px`` / ``gaze_y_processed_px``), never the raw canonical
    columns. Reconstructed samples are marked valid through ``preprocess_valid``
    and ``interpolated`` so quality metrics and downstream detectors agree.
    """
    if not config.enabled or config.method == "none":
        return batch, carry, []

    if config.method in ("linear", "cubic_spline"):
        import numpy as np
        from scipy.interpolate import interp1d, CubicSpline

        x_name, y_name, valid_name, interpolated_name, reason_name = _column_names(batch.schema)
        if x_name not in batch.schema.names or y_name not in batch.schema.names:
            return batch, carry, []
        if valid_name not in batch.schema.names:
            return batch, carry, []

        x_col = batch.column(x_name).to_numpy(zero_copy_only=False)
        y_col = batch.column(y_name).to_numpy(zero_copy_only=False)
        t_col = batch.column("t_session_us").to_numpy(zero_copy_only=False)
        valid_col = batch.column(valid_name).to_numpy(zero_copy_only=False)

        if valid_name == "preprocess_valid":
            valid_mask = valid_col == 1
        else:
            valid_mask = valid_col.astype(bool)
        valid_indices = np.where(valid_mask)[0]
        invalid_indices = np.where(~valid_mask)[0]

        if len(invalid_indices) == 0 or len(valid_indices) < 2:
            return batch, carry, []

        t_valid = t_col[valid_indices].astype(np.float64)
        x_valid = x_col[valid_indices].astype(np.float64)
        y_valid = y_col[valid_indices].astype(np.float64)

        # Include last valid sample from previous batch for cross-batch gap reconstruction
        carry_valid = getattr(carry, "last_valid_sample", None)
        if carry_valid is not None and isinstance(carry_valid, dict):
            t_valid = np.concatenate([[float(carry_valid["t"])], t_valid])
            x_valid = np.concatenate([[float(carry_valid["x"])], x_valid])
            y_valid = np.concatenate([[float(carry_valid["y"])], y_valid])

        if len(invalid_indices) == 0 or len(t_valid) < 2:
            if len(valid_indices) > 0:
                last_vi = valid_indices[-1]
                carry.last_valid_sample = {
                    "t": int(t_col[last_vi]),
                    "x": float(x_col[last_vi]),
                    "y": float(y_col[last_vi]),
                }
            return batch, carry, []

        t_invalid = t_col[invalid_indices]

        if config.max_gap_ms is not None:
            max_gap_us = config.max_gap_ms * 1000
            filtered_invalid = []
            for t in t_invalid:
                idx = np.searchsorted(t_valid, t)
                dist_left = float("inf") if idx == 0 else t - t_valid[idx - 1]
                dist_right = float("inf") if idx == len(t_valid) else t_valid[idx] - t
                if dist_left <= max_gap_us or dist_right <= max_gap_us:
                    filtered_invalid.append(t)
            t_invalid = np.array(filtered_invalid, dtype=t_col.dtype)

        if len(t_invalid) == 0:
            if len(valid_indices) > 0:
                last_vi = valid_indices[-1]
                carry.last_valid_sample = {
                    "t": int(t_col[last_vi]),
                    "x": float(x_col[last_vi]),
                    "y": float(y_col[last_vi]),
                }
            return batch, carry, []

        if config.method == "linear":
            x_interp = interp1d(t_valid, x_valid, kind="linear", bounds_error=False, fill_value=np.nan)
            y_interp = interp1d(t_valid, y_valid, kind="linear", bounds_error=False, fill_value=np.nan)
            x_new = x_interp(t_invalid)
            y_new = y_interp(t_invalid)
        else:
            if len(t_valid) < 4:
                x_interp = interp1d(t_valid, x_valid, kind="linear", bounds_error=False, fill_value=np.nan)
                y_interp = interp1d(t_valid, y_valid, kind="linear", bounds_error=False, fill_value=np.nan)
                x_new = x_interp(t_invalid)
                y_new = y_interp(t_invalid)
            else:
                cs_x = CubicSpline(t_valid, x_valid, extrapolate=False)
                cs_y = CubicSpline(t_valid, y_valid, extrapolate=False)
                x_new = cs_x(t_invalid)
                y_new = cs_y(t_invalid)

        new_x = np.copy(x_col)
        new_y = np.copy(y_col)
        new_valid = np.copy(valid_col).astype(np.int8) if valid_name == "preprocess_valid" else np.copy(valid_col)
        new_interpolated = (
            np.zeros(len(new_valid), dtype=bool)
            if interpolated_name and interpolated_name in batch.schema.names
            else None
        )
        new_reason: list[str | None] | None = (
            [None] * len(new_valid)
            if reason_name and reason_name in batch.schema.names
            else None
        )

        reconstructed: list[dict[str, Any]] = []
        for t, nx, ny in zip(t_invalid, x_new, y_new):
            if np.isnan(nx) or np.isnan(ny):
                continue
            idx = int(np.searchsorted(t_col, t))
            if idx < len(t_col) and t_col[idx] == t:
                new_x[idx] = nx
                new_y[idx] = ny
                if valid_name == "preprocess_valid":
                    new_valid[idx] = 1
                else:
                    new_valid[idx] = True
                if new_interpolated is not None:
                    new_interpolated[idx] = True
                if new_reason is not None:
                    new_reason[idx] = "interpolated"
                if "sample_id" in batch.schema.names:
                    s_id = batch.column("sample_id")[idx].as_py()
                    reconstructed.append({
                        "sample_id": s_id,
                        "t_session_us": int(t),
                        "method": config.method,
                    })

        # Update carry with latest valid sample
        final_valid_mask = (new_valid == 1) if valid_name == "preprocess_valid" else new_valid.astype(bool)
        final_valid_indices = np.where(final_valid_mask)[0]
        if len(final_valid_indices) > 0:
            last_vi = final_valid_indices[-1]
            carry.last_valid_sample = {
                "t": int(t_col[last_vi]),
                "x": float(new_x[last_vi]),
                "y": float(new_y[last_vi]),
            }

        arrays = []
        for name, col in zip(batch.schema.names, batch.columns):
            if name == x_name:
                arrays.append(pa.array(new_x))
            elif name == y_name:
                arrays.append(pa.array(new_y))
            elif name == valid_name and valid_name == "preprocess_valid":
                arrays.append(pa.array(new_valid, type=pa.int8()))
            elif name == valid_name:
                arrays.append(pa.array(new_valid))
            elif interpolated_name and name == interpolated_name:
                arrays.append(pa.array(
                    new_interpolated if new_interpolated is not None else np.zeros(len(new_valid), dtype=bool),
                    type=pa.bool_(),
                ))
            elif reason_name and name == reason_name:
                arrays.append(pa.array(
                    new_reason if new_reason is not None else [None] * len(new_valid),
                    type=pa.string(),
                ))
            else:
                arrays.append(col)

        return pa.RecordBatch.from_arrays(arrays, schema=batch.schema), carry, reconstructed

    raise HeadGazeError(
        ErrorCode.NOT_IMPLEMENTED,
        f"Unsupported interpolation method: '{config.method}'",
    )
