from __future__ import annotations

from typing import Any
import pyarrow as pa
import pyarrow.compute as pc

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.preprocessing.config import ValidityFilterConfig
from headgaze_v01.preprocessing.method_registry import resolve_handler


def _processed_coordinate(
    batch: pa.RecordBatch,
    primary: str,
    fallback: str,
    num_rows: int,
) -> pa.Array:
    """Return the float64 coordinate column (nulls preserved), or all-null when absent."""
    col_names = batch.schema.names
    if primary in col_names:
        source = batch.column(primary)
    elif fallback in col_names:
        source = batch.column(fallback)
    else:
        return pa.nulls(num_rows, pa.float64())
    return pc.cast(source, pa.float64(), safe=False)


def _raw_valid_flags(batch: pa.RecordBatch) -> tuple[Any, Any, Any]:
    """Return ``(is_null, equals_1, equals_0)`` numpy masks for the ``gaze_valid`` column.

    Mirrors Python ``value == 1`` / ``value == 0`` on the ``to_pylist()`` values:
    ``True == 1`` and ``1.0 == 1`` hold, NULL and NaN compare unequal to both.
    A missing column behaves as an all-valid ``1`` column, as before.
    """
    import numpy as np

    num_rows = batch.num_rows
    if "gaze_valid" not in batch.schema.names:
        return (
            np.zeros(num_rows, dtype=bool),
            np.ones(num_rows, dtype=bool),
            np.zeros(num_rows, dtype=bool),
        )

    col = batch.column("gaze_valid")
    is_null = np.asarray(col.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    if pa.types.is_boolean(col.type) or pa.types.is_integer(col.type) or pa.types.is_floating(col.type):
        values = np.asarray(pc.cast(col, pa.float64(), safe=False).to_numpy(zero_copy_only=False), dtype=np.float64)
        return is_null, values == 1.0, values == 0.0

    # Other types: fall back to the exact Python comparisons.
    py_values = col.to_pylist()
    equals_1 = np.fromiter((v == 1 for v in py_values), dtype=bool, count=num_rows)
    equals_0 = np.fromiter((v == 0 for v in py_values), dtype=bool, count=num_rows)
    return is_null, equals_1, equals_0


def apply_validity_filter(
    batch: pa.RecordBatch,
    config: ValidityFilterConfig,
) -> tuple[pa.RecordBatch, list[dict[str, Any]]]:
    """Applies validity filtering to a RecordBatch.

    Does not modify original raw columns (sample_id, t_session_us, gaze_x_px, etc.).
    Appends or initializes standard processed columns:
      - gaze_x_processed_px (float64)
      - gaze_y_processed_px (float64)
      - preprocess_valid (int8: 1=valid, 0=invalid)
      - preprocess_reason (string, nullable)
      - interpolated (bool)

    The method is looked up in the preprocessing method registry
    (:mod:`headgaze_v01.preprocessing.method_registry`) and its handler runs.
    """
    if not config.enabled or config.method == "none":
        # Identity / pass-through: NULL or 1 is valid, everything else is not.
        raw_is_null, raw_equals_1, _ = _raw_valid_flags(batch)
        valid_mask = raw_is_null | raw_equals_1
        result: pa.RecordBatch = _assemble_validity_batch(batch, valid_mask, "gaze_invalid_raw")
        exclusions: list[dict[str, Any]] = []
    else:
        handler = resolve_handler("validity", config.method)
        result, exclusions = handler(batch, config)
    if config.exclude_blinks or config.exclude_out_of_frame:
        return _exclude_samples(result, config, exclusions)
    return result, exclusions


def _near_blink(batch: pa.RecordBatch, padding_ms: int) -> Any:
    """Mark device-labelled blink samples and samples within the padding."""
    import numpy as np

    labels = batch.column("vendor_event_type").cast(pa.string())
    blink = np.asarray(
        pc.equal(pc.utf8_lower(pc.utf8_trim_whitespace(labels)), "blink")
        .fill_null(False)
        .to_numpy(zero_copy_only=False),
        dtype=bool,
    )
    if padding_ms <= 0 or not blink.any() or "t_session_us" not in batch.schema.names:
        return blink
    times = batch.column("t_session_us").cast(pa.float64()).to_numpy(zero_copy_only=False)
    blink_times = np.sort(times[blink & np.isfinite(times)])
    if len(blink_times) == 0:
        return blink
    after = np.searchsorted(blink_times, times)
    previous = blink_times[np.clip(after - 1, 0, len(blink_times) - 1)]
    following = blink_times[np.clip(after, 0, len(blink_times) - 1)]
    distance = np.minimum(np.abs(times - previous), np.abs(times - following))
    return blink | (distance <= padding_ms * 1000.0)


def _exclude_samples(
    batch: pa.RecordBatch,
    config: ValidityFilterConfig,
    exclusions: list[dict[str, Any]],
) -> tuple[pa.RecordBatch, list[dict[str, Any]]]:
    """Exclude blink and out-of-frame samples, recording a reason for each one."""
    import numpy as np

    names = batch.schema.names

    def has_data(name: str) -> bool:
        return name in names and (
            batch.num_rows == 0 or batch.column(name).null_count < batch.num_rows
        )

    valid = np.array(batch.column("preprocess_valid").to_numpy(zero_copy_only=False)) == 1
    reasons = np.array(batch.column("preprocess_reason").to_pylist(), dtype=object)
    removed: list[tuple[int, str]] = []

    def exclude(mask: Any, reason: str) -> None:
        rows = np.flatnonzero(valid & mask)
        valid[rows] = False
        reasons[rows] = reason
        removed.extend((int(row), reason) for row in rows)

    if config.exclude_blinks:
        if not has_data("vendor_event_type"):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording has no device blink labels. Turn off blink removal and try again.")),
                recoverable=True,
            )
        exclude(_near_blink(batch, config.blink_padding_ms), "device_blink")
    if config.exclude_out_of_frame:
        if not has_data("gaze_in_bounds"):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording does not show which gaze points are outside the frame. Turn off their removal and try again.")),
                recoverable=True,
            )
        in_frame = batch.column("gaze_in_bounds").cast(pa.bool_()).fill_null(True)
        exclude(~np.asarray(in_frame.to_numpy(zero_copy_only=False), dtype=bool), "out_of_frame")
    if not removed:
        return batch, exclusions

    rows = pa.array([row for row, _reason in removed], type=pa.int64())
    ids = batch.column("sample_id").take(rows).to_pylist() if "sample_id" in names else rows.to_pylist()
    times = (
        batch.column("t_session_us").take(rows).to_pylist()
        if "t_session_us" in names
        else [0] * len(removed)
    )
    records = [
        {"sample_id": sample_id, "t_session_us": t_us, "reason": reason, "original_gaze_valid": 1}
        for sample_id, t_us, (_row, reason) in zip(ids, times, removed)
    ]
    replaced = {
        "preprocess_valid": pa.array(valid.astype(np.int8), type=pa.int8()),
        "preprocess_reason": pa.array(reasons.tolist(), type=pa.string()),
    }
    arrays = [replaced.get(name, batch.column(name)) for name in names]
    return (
        pa.RecordBatch.from_arrays(arrays, schema=batch.schema),
        [*exclusions, *records],
    )


def handle_gaze_valid(
    batch: pa.RecordBatch,
    config: ValidityFilterConfig,
) -> tuple[pa.RecordBatch, list[dict[str, Any]]]:
    """Registry handler for ``gaze_valid``: keep samples whose flag equals 1."""
    import numpy as np

    col_names = batch.schema.names
    _, raw_equals_1, raw_equals_0 = _raw_valid_flags(batch)
    valid_mask = raw_equals_1
    reason_if_invalid = "gaze_invalid"

    exclusions: list[dict[str, Any]] = []
    invalid_idx = np.flatnonzero(~valid_mask)
    if invalid_idx.size:
        take_idx = pa.array(invalid_idx, type=pa.int64())
        if "sample_id" in col_names:
            sample_ids = batch.column("sample_id").take(take_idx).to_pylist()
        else:
            sample_ids = invalid_idx.tolist()
        if "t_session_us" in col_names:
            t_session_us = batch.column("t_session_us").take(take_idx).to_pylist()
        else:
            t_session_us = [0] * int(invalid_idx.size)
        original_gaze_valid = np.where(raw_equals_0[invalid_idx], 0, -1).tolist()
        exclusions = [
            {
                "sample_id": sample_id,
                "t_session_us": t_us,
                "reason": reason_if_invalid,
                "original_gaze_valid": original,
            }
            for sample_id, t_us, original in zip(sample_ids, t_session_us, original_gaze_valid)
        ]

    return _assemble_validity_batch(batch, valid_mask, reason_if_invalid), exclusions


def _assemble_validity_batch(
    batch: pa.RecordBatch,
    valid_mask,
    reason_if_invalid: str,
) -> pa.RecordBatch:
    """Append the canonical processed columns for ``valid_mask`` (shared by all methods)."""
    import numpy as np

    num_rows = batch.num_rows

    # Extract or initialize base coordinates
    x_processed = _processed_coordinate(batch, "gaze_x_processed_px", "gaze_x_px", num_rows)
    y_processed = _processed_coordinate(batch, "gaze_y_processed_px", "gaze_y_px", num_rows)

    preprocess_valid = pa.array(valid_mask.astype(np.int8), type=pa.int8())
    preprocess_reason = pc.if_else(
        pa.array(valid_mask, type=pa.bool_()),
        pa.scalar(None, type=pa.string()),
        pa.scalar(reason_if_invalid, type=pa.string()),
    )
    interpolated = pa.array(np.zeros(num_rows, dtype=bool), type=pa.bool_())

    # Build new arrays
    new_arrays: list[pa.Array] = []
    new_fields: list[pa.Field] = []

    # Retain existing columns that aren't our new processed columns
    preserved_names = {
        "gaze_x_processed_px",
        "gaze_y_processed_px",
        "preprocess_valid",
        "preprocess_reason",
        "interpolated",
    }
    for field, arr in zip(batch.schema, batch.columns):
        if field.name not in preserved_names:
            new_fields.append(field)
            new_arrays.append(arr)

    # Add processed columns
    new_fields.extend([
        pa.field("gaze_x_processed_px", pa.float64()),
        pa.field("gaze_y_processed_px", pa.float64()),
        pa.field("preprocess_valid", pa.int8()),
        pa.field("preprocess_reason", pa.string()),
        pa.field("interpolated", pa.bool_()),
    ])
    new_arrays.extend([
        x_processed,
        y_processed,
        preprocess_valid,
        preprocess_reason,
        interpolated,
    ])

    new_schema = pa.schema(new_fields, metadata=batch.schema.metadata)
    return pa.RecordBatch.from_arrays(new_arrays, schema=new_schema)
