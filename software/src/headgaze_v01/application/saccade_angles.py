"""Viewing directions and angular saccade values derived from scene gaze.

Pixels are never scaled to degrees with a guessed factor.  Each gaze sample
becomes a viewing direction, either from the recording's own scene-camera
model or from its 3D gaze directions, and angles are measured between those
directions.  Recordings with neither keep their pixel units.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.csv as pa_csv
import pyarrow.parquet as pq

from headgaze_v01.events.ivt_angular import SCENE_RAY_COLUMNS

logger = logging.getLogger(__name__)

_MOVEMENT_COLUMNS = (
    "saccade_current_x_norm",
    "saccade_current_y_norm",
    "saccade_current_azimuth_deg",
    "saccade_current_elevation_deg",
)
_DIRECTION_COLUMNS = (
    "left_gaze_direction_x",
    "left_gaze_direction_y",
    "left_gaze_direction_z",
)
_MIN_FIT_POINTS = 50
_ENOUGH_FIT_ROWS = 5000
_MIN_FIT_SPREAD = 0.05
_MAX_FIT_ERROR_DEG = 0.01


@dataclass(frozen=True)
class SceneCameraModel:
    """Pinhole model: pixel ``(x, y)`` looks along ``(x*sx + ox, y*sy + oy, 1)``."""

    scale_x: float
    offset_x: float
    scale_y: float
    offset_y: float

    def rays(self, x_px: np.ndarray, y_px: np.ndarray) -> np.ndarray:
        return np.column_stack(
            (
                x_px * self.scale_x + self.offset_x,
                y_px * self.scale_y + self.offset_y,
                np.ones(len(x_px)),
            )
        )


def _fit_line(position: np.ndarray, target: np.ndarray) -> tuple[float, float]:
    design = np.column_stack((position, np.ones(len(position))))
    slope, intercept = np.linalg.lstsq(design, target, rcond=None)[0]
    return float(slope), float(intercept)


def fit_scene_camera(
    x_norm: np.ndarray,
    y_norm: np.ndarray,
    azimuth_deg: np.ndarray,
    elevation_deg: np.ndarray,
    width_px: float,
    height_px: float,
) -> SceneCameraModel | None:
    """Recover the pinhole model behind device positions and angles.

    The device reports ``tan(az) = X/Z`` and ``tan(el) = Y/hypot(X, Z)``, so
    ``tan(az)`` and ``tan(el)/cos(az)`` are linear in the scene position.
    Returns ``None`` when the in-frame data do not follow that model closely.
    """

    if width_px <= 0 or height_px <= 0:
        return None
    usable = (
        np.isfinite(x_norm) & np.isfinite(y_norm)
        & np.isfinite(azimuth_deg) & np.isfinite(elevation_deg)
        & (x_norm >= 0.0) & (x_norm <= 1.0)
        & (y_norm >= 0.0) & (y_norm <= 1.0)
        & (np.abs(azimuth_deg) < 89.0) & (np.abs(elevation_deg) < 89.0)
    )
    if int(usable.sum()) < _MIN_FIT_POINTS:
        return None
    x, y = x_norm[usable], y_norm[usable]
    if min(float(np.ptp(x)), float(np.ptp(y))) < _MIN_FIT_SPREAD:
        return None
    azimuth = np.radians(azimuth_deg[usable])
    elevation = np.radians(elevation_deg[usable])
    slope_x, offset_x = _fit_line(x, np.tan(azimuth))
    slope_y, offset_y = _fit_line(y, np.tan(elevation) / np.cos(azimuth))
    fitted_azimuth = np.arctan(x * slope_x + offset_x)
    fitted_elevation = np.arctan((y * slope_y + offset_y) * np.cos(azimuth))
    error = max(
        float(np.abs(fitted_azimuth - azimuth).max()),
        float(np.abs(fitted_elevation - elevation).max()),
    )
    if not np.isfinite(error) or np.degrees(error) > _MAX_FIT_ERROR_DEG:
        return None
    return SceneCameraModel(slope_x / width_px, offset_x, slope_y / height_px, offset_y)


@lru_cache(maxsize=64)
def _read_scene_camera(
    movement_path: str,
    _signature: tuple[int, int],
    width_px: float,
    height_px: float,
) -> SceneCameraModel | None:
    # Only saccade rows carry positions and angles. The camera never changes
    # within a recording, so stop early instead of reading the whole file.
    batches: list[pa.RecordBatch] = []
    rows = 0
    with pa_csv.open_csv(
        movement_path,
        convert_options=pa_csv.ConvertOptions(
            include_columns=list(_MOVEMENT_COLUMNS),
            column_types={name: pa.float64() for name in _MOVEMENT_COLUMNS},
        ),
    ) as reader:
        for batch in reader:
            batch = batch.filter(batch.column(_MOVEMENT_COLUMNS[0]).is_valid())
            batches.append(batch)
            rows += batch.num_rows
            if rows >= _ENOUGH_FIT_ROWS:
                break
    if not rows:
        return None
    table = pa.Table.from_batches(batches)
    columns = [
        np.asarray(table.column(name).to_numpy(), dtype=np.float64)
        for name in _MOVEMENT_COLUMNS
    ]
    return fit_scene_camera(*columns, width_px, height_px)


def load_scene_camera(recording_dir: Path) -> SceneCameraModel | None:
    """Return the recording's own scene-camera model, if its source defines one."""

    movement_path = Path(recording_dir) / "source" / "eye_movement.csv"
    try:
        stat = movement_path.stat()
        manifest = json.loads(
            (Path(recording_dir) / "manifest.json").read_text(encoding="utf-8")
        )
        import_run = manifest.get("import_run") or {}
        return _read_scene_camera(
            str(movement_path),
            (int(stat.st_size), int(stat.st_mtime_ns)),
            float(import_run.get("scene_width_px") or 0),
            float(import_run.get("scene_height_px") or 0),
        )
    except FileNotFoundError:
        return None
    except (AttributeError, KeyError, OSError, TypeError, ValueError, pa.ArrowException) as error:
        logger.warning("Scene camera model unavailable for %s: %s", Path(recording_dir).name, error)
        return None


def with_scene_rays(table: pa.Table, recording_dir: Path) -> pa.Table:
    """Add unit viewing directions from the scene camera, if it has an exact model.

    Processed coordinates are preferred, so smoothing and gap filling reach the
    angular detector.  The table is returned unchanged without a camera model.
    """

    names = set(table.column_names)
    x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in names else "gaze_x_px"
    y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in names else "gaze_y_px"
    if not {x_name, y_name} <= names:
        return table
    camera = load_scene_camera(recording_dir)
    if camera is None:
        return table
    rays = camera.rays(_floats(table, x_name), _floats(table, y_name))
    rays = rays / np.linalg.norm(rays, axis=1, keepdims=True)
    for index, name in enumerate(SCENE_RAY_COLUMNS):
        # NaN coordinates become null, so the detector leaves them unclassified.
        table = table.append_column(name, pa.array(rays[:, index], from_pandas=True))
    return table


def _floats(table: pa.Table, name: str) -> np.ndarray:
    return np.asarray(table.column(name).cast(pa.float64()).to_numpy(), dtype=np.float64)


def _recorded_directions(recording_dir: Path, sample_ids: np.ndarray) -> np.ndarray | None:
    """Return the recorded left-eye direction of each sample (NaN when missing)."""

    path = Path(recording_dir) / "gaze_samples.parquet"
    if not path.is_file():
        return None
    names = set(pq.read_schema(path).names)
    if not {"sample_id", *_DIRECTION_COLUMNS} <= names:
        return None
    columns = ["sample_id", *_DIRECTION_COLUMNS]
    if "left_gaze_direction_valid" in names:
        columns.append("left_gaze_direction_valid")
    table = pq.read_table(path, columns=columns)
    if any(table.column(name).null_count == table.num_rows for name in _DIRECTION_COLUMNS):
        return None
    ids = np.asarray(table.column("sample_id").to_numpy())
    directions = np.column_stack([_floats(table, name) for name in _DIRECTION_COLUMNS])
    if "left_gaze_direction_valid" in names:
        valid = table.column("left_gaze_direction_valid").fill_null(False).to_numpy()
        directions[~np.asarray(valid, dtype=bool)] = np.nan
    order = np.argsort(ids, kind="stable")
    position = np.searchsorted(ids, sample_ids, sorter=order)
    found = position < len(ids)
    rows = order[np.minimum(position, len(ids) - 1)]
    found &= ids[rows] == sample_ids
    result = np.full((len(sample_ids), 3), np.nan)
    result[found] = directions[rows[found]]
    return result


def _angles_deg(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    # atan2 stays accurate for the very small angles where acos loses precision.
    cross = np.linalg.norm(np.cross(first, second), axis=1)
    return np.degrees(np.arctan2(cross, np.einsum("ij,ij->i", first, second)))


def pixel_run_saccade_angles(
    run_dir: Path, recording_dir: Path
) -> tuple[list[float], list[float]] | None:
    """Return paired saccade amplitudes (deg) and peak velocities (deg/s).

    Uses the same samples and rules as the stored pixel values: amplitude
    runs from the first to the last valid sample, and peak velocity is the
    fastest step between neighbouring samples.  ``None`` means the recording
    has no data that can give true angles.
    """

    path = Path(run_dir) / "gaze_samples_labeled.parquet"
    try:
        names = set(pq.read_schema(path).names)
        x_name, y_name = (
            processed if processed in names else raw
            for processed, raw in (
                ("gaze_x_processed_px", "gaze_x_px"),
                ("gaze_y_processed_px", "gaze_y_px"),
            )
        )
        valid_name = "preprocess_valid" if "preprocess_valid" in names else "gaze_valid"
        columns = ["sample_id", "t_session_us", "event_type", "event_index"]
        columns += [x_name, y_name, valid_name]
        if not set(columns) <= names:
            return None
        table = pq.read_table(path, columns=columns, filters=[("event_type", "=", "saccade")])
        table = table.filter(table.column("event_index").is_valid())
        x_px, y_px = _floats(table, x_name), _floats(table, y_name)
        valid = table.column(valid_name).cast(pa.int64()).fill_null(0).to_numpy() == 1
        sample_ids = np.asarray(table.column("sample_id").to_numpy())
        keep = valid & np.isfinite(x_px) & np.isfinite(y_px)
        camera = load_scene_camera(recording_dir)
        if camera is not None:
            rays = camera.rays(x_px, y_px)
        else:
            recorded = _recorded_directions(recording_dir, sample_ids)
            if recorded is None:
                return None
            rays = recorded
        keep &= np.isfinite(rays).all(axis=1) & (np.linalg.norm(rays, axis=1) > 0.0)
        times = np.asarray(table.column("t_session_us").to_numpy(), dtype=np.int64)
        events = np.asarray(table.column("event_index").to_numpy(), dtype=np.int64)
    except (KeyError, OSError, TypeError, ValueError, pa.ArrowException) as error:
        logger.warning("Angular saccade values unavailable for %s: %s", Path(run_dir).name, error)
        return None

    rays, times, events, sample_ids = rays[keep], times[keep], events[keep], sample_ids[keep]
    if len(events) < 2:
        return None
    order = np.lexsort((times, events))
    rays, times, events, sample_ids = rays[order], times[order], events[order], sample_ids[order]

    elapsed_s = np.diff(times) / 1_000_000.0
    step = (np.diff(events) == 0) & (np.diff(sample_ids) == 1) & (elapsed_s > 0.0)
    velocity = np.full(len(step), -np.inf)
    velocity[step] = _angles_deg(rays[:-1][step], rays[1:][step]) / elapsed_s[step]

    starts = np.flatnonzero(np.r_[True, np.diff(events) != 0])
    ends = np.r_[starts[1:], len(events)] - 1
    amplitudes = _angles_deg(rays[starts], rays[ends])
    # A step into the next saccade is already -inf, so it can never be a peak.
    peaks = np.maximum.reduceat(np.r_[velocity, -np.inf], starts)
    complete = (ends > starts) & np.isfinite(peaks) & np.isfinite(amplitudes)
    if not complete.any():
        return None
    return amplitudes[complete].tolist(), peaks[complete].tolist()
