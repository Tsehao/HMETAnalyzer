from __future__ import annotations

from typing import Any
import pyarrow as pa

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.preprocessing.config import ValidityFilterConfig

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
    """
    col_names = batch.schema.names
    num_rows = batch.num_rows

    # Extract or initialize base coordinates
    if "gaze_x_processed_px" in col_names:
        x_processed = batch.column("gaze_x_processed_px").to_pylist()
    elif "gaze_x_px" in col_names:
        x_processed = batch.column("gaze_x_px").to_pylist()
    else:
        x_processed = [None] * num_rows

    if "gaze_y_processed_px" in col_names:
        y_processed = batch.column("gaze_y_processed_px").to_pylist()
    elif "gaze_y_px" in col_names:
        y_processed = batch.column("gaze_y_px").to_pylist()
    else:
        y_processed = [None] * num_rows

    sample_ids = batch.column("sample_id").to_pylist() if "sample_id" in col_names else list(range(num_rows))
    t_session_us = batch.column("t_session_us").to_pylist() if "t_session_us" in col_names else [0] * num_rows
    raw_valid = batch.column("gaze_valid").to_pylist() if "gaze_valid" in col_names else [1] * num_rows

    preprocess_valid: list[int] = []
    preprocess_reason: list[str | None] = []
    interpolated: list[bool] = [False] * num_rows
    exclusions: list[dict[str, Any]] = []

    if not config.enabled or config.method == "none":
        # Identity / pass-through
        for i in range(num_rows):
            v = 1 if (raw_valid[i] is None or raw_valid[i] == 1) else 0
            preprocess_valid.append(v)
            preprocess_reason.append(None if v == 1 else "gaze_invalid_raw")
    elif config.method == "gaze_valid":
        for i in range(num_rows):
            rv = raw_valid[i]
            if rv == 1:
                preprocess_valid.append(1)
                preprocess_reason.append(None)
            else:
                preprocess_valid.append(0)
                reason = "gaze_invalid"
                preprocess_reason.append(reason)
                exclusions.append({
                    "sample_id": sample_ids[i],
                    "t_session_us": t_session_us[i],
                    "reason": reason,
                    "original_gaze_valid": 0 if rv == 0 else -1,
                })
    else:
        raise HeadGazeError(
            ErrorCode.NOT_IMPLEMENTED,
            f"Validity filter method '{config.method}' is not implemented",
        )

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
        pa.array(x_processed, type=pa.float64()),
        pa.array(y_processed, type=pa.float64()),
        pa.array(preprocess_valid, type=pa.int8()),
        pa.array(preprocess_reason, type=pa.string()),
        pa.array(interpolated, type=pa.bool_()),
    ])

    new_schema = pa.schema(new_fields, metadata=batch.schema.metadata)
    new_batch = pa.RecordBatch.from_arrays(new_arrays, schema=new_schema)
    return new_batch, exclusions
