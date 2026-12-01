"""Apply smoothing and gap filling to recorded 3D gaze directions.

Recordings without a scene-camera model are detected from the left-eye
directions.  These follow the same settings as the scene coordinates, but as
unit vectors and in their own columns, so the recorded values stay unchanged.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pyarrow as pa

from headgaze_v01.preprocessing.config import PreprocessingConfig
from headgaze_v01.preprocessing.interpolation import fill_short_gaps
from headgaze_v01.preprocessing.smoothing import smooth_values

RAW_DIRECTION_COLUMNS = (
    "left_gaze_direction_x",
    "left_gaze_direction_y",
    "left_gaze_direction_z",
)
PROCESSED_DIRECTION_COLUMNS = tuple(f"{name}_processed" for name in RAW_DIRECTION_COLUMNS)
PROCESSED_DIRECTION_VALID = "left_gaze_direction_valid_processed"

# Filters see degrees-sized numbers, so speeds are close to deg/s.
_DEGREES = 180.0 / np.pi


def _unit(vectors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return unit vectors and a mask of the rows that have a direction."""

    with np.errstate(invalid="ignore", divide="ignore"):
        norm = np.linalg.norm(vectors, axis=1)
        usable = np.isfinite(norm) & (norm > 0.0)
        return vectors / np.where(usable, norm, 1.0)[:, None], usable


def process_directions(
    batch: pa.RecordBatch,
    sample_valid: np.ndarray,
    config: PreprocessingConfig,
) -> tuple[pa.RecordBatch, dict[str, Any] | None]:
    """Add processed directions; return the batch and what was done.

    ``sample_valid`` marks the samples kept by the validity stage, before gap
    filling.  Nothing is added without recorded directions, or when both
    smoothing and gap filling are off.
    """

    smoothing, interpolation = config.smoothing, config.interpolation
    smooth = smoothing.enabled and smoothing.method != "none"
    fill = interpolation.enabled and interpolation.method != "none"
    names = set(batch.schema.names)
    if not (smooth or fill) or not {"t_session_us", *RAW_DIRECTION_COLUMNS} <= names:
        return batch, None
    columns = [batch.column(name) for name in RAW_DIRECTION_COLUMNS]
    if batch.num_rows == 0 or any(column.null_count == len(column) for column in columns):
        return batch, None

    times = np.asarray(
        batch.column("t_session_us").cast(pa.float64()).to_numpy(zero_copy_only=False)
    )
    vectors, has_direction = _unit(
        np.column_stack(
            [column.cast(pa.float64()).to_numpy(zero_copy_only=False) for column in columns]
        )
    )
    valid = sample_valid & has_direction & np.isfinite(times)
    if "left_gaze_direction_valid" in names:
        flags = batch.column("left_gaze_direction_valid").cast(pa.bool_()).fill_null(False)
        valid &= np.asarray(flags.to_numpy(zero_copy_only=False), dtype=bool)
    vectors[~valid] = np.nan

    smoothed = filled = 0
    smoothing_supported = interpolation_supported = True
    if smooth:
        result = smooth_values(times, vectors * _DEGREES, valid, smoothing)
        smoothing_supported = result is not None
        if result is not None:
            result, usable = _unit(result)
            changed = valid & usable & ~np.isclose(result, vectors, rtol=0.0, atol=1e-12).all(axis=1)
            vectors[changed] = result[changed]
            smoothed = int(changed.sum())
    if fill:
        outcome = fill_short_gaps(times, vectors, valid, interpolation)
        interpolation_supported = outcome is not None
        if outcome is not None:
            result, usable = _unit(outcome.values)
            new = outcome.filled & usable
            vectors[new] = result[new]
            valid = valid | new
            filled = int(new.sum())

    for index, name in enumerate(PROCESSED_DIRECTION_COLUMNS):
        batch = batch.append_column(name, pa.array(vectors[:, index], from_pandas=True))
    batch = batch.append_column(PROCESSED_DIRECTION_VALID, pa.array(valid))
    return batch, {
        "smoothed_rows": smoothed,
        "reconstructed_rows": filled,
        # False when a plugin method only supports scene coordinates.
        "smoothing_supported": smoothing_supported,
        "interpolation_supported": interpolation_supported,
    }
