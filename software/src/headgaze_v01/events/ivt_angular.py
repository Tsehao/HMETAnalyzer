from __future__ import annotations

from collections.abc import Iterable
from typing import Optional
import numpy as np
import pyarrow as pa

from headgaze_v01.api.contracts import InputValidationReport, InspectionIssueDTO
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.domain.enums import Severity
from headgaze_v01.events.ivt_runs import (
    SAMPLE_FIXATION,
    SAMPLE_NONE,
    SAMPLE_SACCADE,
    VELOCITY_CHUNK_SIZE,
    collapse_runs,
    null_mask,
    raise_if_cancelled,
    valid_mask,
)
from headgaze_v01.preprocessing.directions import (
    PROCESSED_DIRECTION_COLUMNS,
    PROCESSED_DIRECTION_VALID,
    RAW_DIRECTION_COLUMNS,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP
from headgaze_v01.events.protocol import (
    EventDetectionRequest,
    EventDetectionResult,
    EventDetector,
    EventDetectorDescriptor,
)


# Optional input: unit viewing directions from the scene camera. They follow
# preprocessing and take priority when all three exist.
SCENE_RAY_COLUMNS = ("scene_ray_x", "scene_ray_y", "scene_ray_z")


def direction_columns(names: Iterable[str]) -> tuple[str, ...]:
    """Return the direction columns used for angular speed, best source first."""
    available = set(names)
    if set(SCENE_RAY_COLUMNS) <= available:
        return SCENE_RAY_COLUMNS
    if {*PROCESSED_DIRECTION_COLUMNS, PROCESSED_DIRECTION_VALID} <= available:
        return PROCESSED_DIRECTION_COLUMNS
    return RAW_DIRECTION_COLUMNS


def direction_valid_column(columns: tuple[str, ...]) -> str | None:
    """Return the validity column of ``columns``; scene rays use gaze validity alone."""
    return {
        RAW_DIRECTION_COLUMNS: "left_gaze_direction_valid",
        PROCESSED_DIRECTION_COLUMNS: PROCESSED_DIRECTION_VALID,
    }.get(columns)


def _classify_angular_chunk(
    components: list[np.ndarray],
    times_us: np.ndarray,
    usable: np.ndarray,
    vel_thresh: float,
    start: int,
    stop: int,
) -> np.ndarray:
    """Classify the sample pairs (i-1, i) by angular speed."""
    cur = slice(start, stop)
    prev = slice(start - 1, stop - 1)
    out = np.full(stop - start, SAMPLE_NONE, dtype=np.int8)
    with np.errstate(divide="ignore", invalid="ignore"):
        keep = usable[cur] & usable[prev]
        dt_s = (times_us[cur] - times_us[prev]) / 1_000_000.0
        keep &= dt_s > 0

        x1, y1, z1 = (c[prev] for c in components)
        x2, y2, z2 = (c[cur] for c in components)
        norm1 = np.sqrt(x1 * x1 + y1 * y1 + z1 * z1)
        norm2 = np.sqrt(x2 * x2 + y2 * y2 + z2 * z2)
        # NaN norms are not skipped (NaN <= 0.0 is False), matching the scalar path.
        keep &= ~(norm1 <= 0.0) & ~(norm2 <= 0.0)

        ux1, uy1, uz1 = x1 / norm1, y1 / norm1, z1 / norm1
        ux2, uy2, uz2 = x2 / norm2, y2 / norm2, z2 / norm2
        dot = ux1 * ux2 + uy1 * uy2 + uz1 * uz2
        # Python max(-1.0, min(1.0, dot)) maps NaN to 1.0.
        dot = np.where(np.isnan(dot), 1.0, np.clip(dot, -1.0, 1.0))
        vel = np.degrees(np.arccos(dot)) / dt_s
        cls = np.where(vel < vel_thresh, SAMPLE_FIXATION, SAMPLE_SACCADE)
    out[keep] = cls[keep].astype(np.int8)
    return out


class IVTAngularDetector(EventDetector):
    def __init__(self) -> None:
        self._descriptor = EventDetectorDescriptor(
            algorithm_id="ivt_angular",
            display_name=QT_TRANSLATE_NOOP("HeadGazeCore", "3D Angular Velocity I-VT Detector"),
            version="1.0.0",
            supported_event_types=("fixation", "saccade"),
            detector_kind="algorithm",
            requires_columns=(
                "left_gaze_direction_x",
                "left_gaze_direction_y",
                "left_gaze_direction_z",
                "left_gaze_direction_valid",
            ),
            parameter_schema={
                "velocity_threshold_deg_per_sec": {
                    "type": "float",
                    "display_name": "Angular velocity threshold",
                    "default": 30.0,
                    "minimum": 0.0,
                    "maximum": 1000.0,
                    "step": 1.0,
                    "unit": "deg/s",
                    "required": True,
                    "description": "Angular velocity threshold separating fixation and saccade",
                },
                "min_fixation_duration_ms": {
                    "type": "float",
                    "display_name": "Minimum fixation duration",
                    "default": 60.0,
                    "minimum": 1.0,
                    "maximum": 10000.0,
                    "step": 1.0,
                    "unit": "ms",
                    "required": True,
                    "description": "Minimum duration to accept a fixation event",
                },
                "eye_selection": {
                    "type": "string",
                    "display_name": "Eye selection",
                    "default": "left",
                    "enum": ["left"],
                    "required": True,
                    "description": "Which eye's 3D direction vector to use. V01 uses left eye only; right/combined support planned for future minor version.",
                },
            },
        )

    @property
    def descriptor(self) -> EventDetectorDescriptor:
        return self._descriptor

    def validate_input(
        self,
        request: EventDetectionRequest,
        gaze_table_schema: pa.Schema,
    ) -> InputValidationReport:
        directions = direction_columns(gaze_table_schema.names)
        req_cols = ["t_session_us", "gaze_valid", *directions]
        if (valid_column := direction_valid_column(directions)) is not None:
            req_cols.append(valid_column)
        missing = [c for c in req_cols if c not in gaze_table_schema.names]
        issues: list[InspectionIssueDTO] = []
        if missing:
            issues.append(
                InspectionIssueDTO(
                    code="MISSING_3D_DIRECTION_COLUMNS",
                    severity=Severity.ERROR,
                    message=f"gaze_samples missing required columns for 3D I-VT: {missing}",
                )
            )
        return InputValidationReport(valid=len(missing) == 0, adapter_id="ivt_angular", issues=issues)

    def detect(
        self,
        gaze_table: pa.Table,
        request: EventDetectionRequest,
        event_run_id: str,
        progress: Optional[ProgressSink] = None,
        cancellation: Optional[CancellationToken] = None,
    ) -> EventDetectionResult:
        param_hash = request.calculate_parameters_sha256()
        vel_thresh = float(request.parameters.get("velocity_threshold_deg_per_sec", 30.0))
        min_fix_dur_us = int(float(request.parameters.get("min_fixation_duration_ms", 60.0)) * 1000)

        n = gaze_table.num_rows
        sample_ids = gaze_table.column("sample_id").to_numpy()
        times_us = gaze_table.column("t_session_us").to_numpy()
        valid_name = "preprocess_valid" if "preprocess_valid" in gaze_table.schema.names else "gaze_valid"
        gaze_valid = valid_mask(gaze_table.column(valid_name))
        dir_names = direction_columns(gaze_table.schema.names)
        dir_valid_name = direction_valid_column(dir_names)
        dir_valid = (
            valid_mask(gaze_table.column(dir_valid_name))
            if dir_valid_name in gaze_table.schema.names
            else gaze_valid
        )

        types = np.full(n, SAMPLE_NONE, dtype=np.int8)
        # A missing direction component makes every component NULL, so nothing is classified.
        if all(name in gaze_table.schema.names for name in dir_names):
            usable = gaze_valid & dir_valid
            components: list[np.ndarray] = []
            for name in dir_names:
                column = gaze_table.column(name)
                usable &= ~null_mask(column)
                components.append(np.ascontiguousarray(column.cast(pa.float64()).to_numpy()))
            usable = np.ascontiguousarray(usable)

            for start in range(1, n, VELOCITY_CHUNK_SIZE):
                raise_if_cancelled(cancellation, "I-VT angular event detection job cancelled by user")
                stop = min(n, start + VELOCITY_CHUNK_SIZE)
                types[start:stop] = _classify_angular_chunk(
                    components, times_us, usable, vel_thresh, start, stop
                )

            if n > 1 and types[1] != SAMPLE_NONE:
                types[0] = types[1]

        if n > 1:
            raise_if_cancelled(cancellation, "I-VT angular event detection job cancelled by user")

        return collapse_runs(
            types,
            times_us.astype(np.int64, copy=False),
            sample_ids.astype(np.int64, copy=False),
            id_prefix="evt_ivt_",
            algorithm_id="ivt_angular",
            event_run_id=event_run_id,
            param_hash=param_hash,
            min_fix_dur_us=min_fix_dur_us,
        )
