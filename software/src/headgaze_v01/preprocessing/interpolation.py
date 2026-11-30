from __future__ import annotations

from typing import Any
import pyarrow as pa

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


def _gap_within_max_mask_numpy(t_valid, t_invalid, max_gap_us):
    """Reference loop: keep ``t`` when a valid neighbour is within ``max_gap_us``."""
    import numpy as np

    mask = np.zeros(len(t_invalid), dtype=bool)
    for k, t in enumerate(t_invalid):
        idx = np.searchsorted(t_valid, t)
        dist_left = float("inf") if idx == 0 else t - t_valid[idx - 1]
        dist_right = float("inf") if idx == len(t_valid) else t_valid[idx] - t
        mask[k] = bool(dist_left <= max_gap_us or dist_right <= max_gap_us)
    return mask


def _gap_within_max_mask(t_valid, t_invalid, max_gap_us):
    """Boolean keep-mask over ``t_invalid``; ``hmet_native`` when ``t_valid`` is sorted."""
    import numpy as np

    from headgaze_v01 import native

    def _numpy():
        return _gap_within_max_mask_numpy(t_valid, t_invalid, max_gap_us)

    if (
        native.kernel("gap_within_max_mask") is None
        or not bool(np.all(t_valid[1:] >= t_valid[:-1]))
        or bool(np.isnan(t_valid).any())
    ):
        return _numpy()
    t_invalid_f = np.ascontiguousarray(t_invalid, dtype=np.float64)
    if bool(np.isnan(t_invalid_f).any()):
        return _numpy()
    args = (
        np.ascontiguousarray(t_valid, dtype=np.float64),
        t_invalid_f,
        float(max_gap_us),
    )
    return native.run("gap_within_max_mask", args, _numpy)


def _match_sorted_exact(t_col, t_query):
    """Left searchsorted index of each ``t_query`` in ``t_col``, or -1 without an exact match."""
    import numpy as np

    from headgaze_v01 import native

    def _numpy():
        out = np.full(len(t_query), -1, dtype=np.int64)
        for k, t in enumerate(t_query):
            idx = int(np.searchsorted(t_col, t))
            if idx < len(t_col) and t_col[idx] == t:
                out[k] = idx
        return out

    if (
        t_col.dtype == np.int64
        and t_query.dtype == np.int64
        and native.kernel("match_sorted_exact") is not None
        and bool(np.all(t_col[1:] >= t_col[:-1]))
    ):
        args = (np.ascontiguousarray(t_col), np.ascontiguousarray(t_query))
        return native.run("match_sorted_exact", args, _numpy)
    return _numpy()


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
    """Shared linear / cubic-spline gap reconstruction (the original code path)."""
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
            t_invalid = t_invalid[_gap_within_max_mask(t_valid, t_invalid, max_gap_us)]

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
        # Existing flags/reasons (e.g. "gaze_invalid" from the validity filter)
        # must survive for samples that are not reconstructed; only the
        # reconstructed samples are rewritten below.
        new_interpolated = (
            np.array(
                [bool(v) if v is not None else False for v in batch.column(interpolated_name).to_pylist()],
                dtype=bool,
            )
            if interpolated_name and interpolated_name in batch.schema.names
            else None
        )
        new_reason: list[str | None] | None = (
            batch.column(reason_name).to_pylist()
            if reason_name and reason_name in batch.schema.names
            else None
        )

        # Target row per reconstructable sample (-1 = no exact timestamp match),
        # then write back in the original order so later duplicates win as before.
        match_idx = _match_sorted_exact(t_col, t_invalid)
        write_k = np.flatnonzero(~(np.isnan(x_new) | np.isnan(y_new)) & (match_idx >= 0))
        write_idx = match_idx[write_k]
        has_sample_id = "sample_id" in batch.schema.names
        sample_ids = (
            batch.column("sample_id").take(pa.array(write_idx, type=pa.int64())).to_pylist()
            if has_sample_id and len(write_k)
            else []
        )

        reconstructed: list[dict[str, Any]] = []
        for j, (k, idx) in enumerate(zip(write_k.tolist(), write_idx.tolist())):
            t = t_invalid[k]
            new_x[idx] = x_new[k]
            new_y[idx] = y_new[k]
            if valid_name == "preprocess_valid":
                new_valid[idx] = 1
            else:
                new_valid[idx] = True
            if new_interpolated is not None:
                new_interpolated[idx] = True
            if new_reason is not None:
                new_reason[idx] = "interpolated"
            if has_sample_id:
                reconstructed.append({
                    "sample_id": sample_ids[j],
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
