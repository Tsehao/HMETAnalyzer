from __future__ import annotations

from typing import Optional
import numpy as np
import pyarrow as pa

from headgaze_v01.api.contracts import InputValidationReport, InspectionIssueDTO
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01 import native
from headgaze_v01.domain.enums import Severity
from headgaze_v01.events.ivt_runs import (
    SAMPLE_FIXATION,
    SAMPLE_NONE,
    SAMPLE_SACCADE,
    VELOCITY_CHUNK_SIZE,
    collapse_runs,
    numpy_truthy_mask,
    raise_if_cancelled,
)
from headgaze_v01.events.protocol import (
    EventDetectionRequest,
    EventDetectionResult,
    EventDetector,
    EventDetectorDescriptor,
)


def _classify_spatial_chunk(
    x: np.ndarray,
    y: np.ndarray,
    times_f: np.ndarray,
    gaze_valid: np.ndarray,
    v_threshold: float,
    start: int,
    stop: int,
) -> np.ndarray:
    """NumPy reference for ``hmet_native.ivt_spatial_classify`` (pairs i, i+1)."""
    cur = slice(start, stop)
    nxt = slice(start + 1, stop + 1)
    out = np.full(stop - start, SAMPLE_NONE, dtype=np.int8)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        keep = gaze_valid[cur] & gaze_valid[nxt]
        dx = x[nxt] - x[cur]
        dy = y[nxt] - y[cur]
        dt_s = (times_f[nxt] - times_f[cur]) / 1_000_000.0
        keep &= dt_s > 0

        velocity = np.sqrt(dx**2 + dy**2) / dt_s
        cls = np.where(velocity < v_threshold, SAMPLE_FIXATION, SAMPLE_SACCADE)
    out[keep] = cls[keep].astype(np.int8)
    return out


class IVTSpatialDetector(EventDetector):
    def __init__(self) -> None:
        self._descriptor = EventDetectorDescriptor(
            algorithm_id="ivt_spatial",
            display_name="2D Spatial Velocity I-VT Detector",
            version="1.0.0",
            supported_event_types=("fixation", "saccade"),
            detector_kind="algorithm",
            requires_columns=("gaze_x_px", "gaze_y_px"),
            parameter_schema={
                "velocity_threshold_pix_per_sec": {
                    "type": "float",
                    "display_name": "Velocity threshold",
                    "default": 3000.0,
                    "minimum": 0.0,
                    "maximum": 1000000.0,
                    "step": 100.0,
                    "unit": "px/s",
                    "required": True,
                    "description": "Spatial velocity threshold separating fixation and saccade",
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
                }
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
        req_cols = ["t_session_us", "gaze_valid"]
        if "gaze_x_processed_px" not in gaze_table_schema.names:
            req_cols.append("gaze_x_px")
        if "gaze_y_processed_px" not in gaze_table_schema.names:
            req_cols.append("gaze_y_px")
        missing = [c for c in req_cols if c not in gaze_table_schema.names]
        issues: list[InspectionIssueDTO] = []
        if missing:
            issues.append(
                InspectionIssueDTO(
                    code="MISSING_2D_DIRECTION_COLUMNS",
                    severity=Severity.ERROR,
                    message=f"gaze_samples missing required columns for 2D I-VT: {missing}",
                )
            )
        return InputValidationReport(valid=len(missing) == 0, adapter_id="ivt_spatial", issues=issues)

    def detect(
        self,
        gaze_table: pa.Table,
        request: EventDetectionRequest,
        event_run_id: str,
        progress: Optional[ProgressSink] = None,
        cancellation: Optional[CancellationToken] = None,
    ) -> EventDetectionResult:
        param_hash = request.calculate_parameters_sha256()
        v_threshold = float(request.parameters.get("velocity_threshold_pix_per_sec", 3000.0))
        min_fix_dur_us = int(float(request.parameters.get("min_fixation_duration_ms", 60.0)) * 1000)

        sample_ids = gaze_table.column("sample_id").to_numpy()
        times_us = gaze_table.column("t_session_us").to_numpy()
        valid_name = "preprocess_valid" if "preprocess_valid" in gaze_table.schema.names else "gaze_valid"
        x_name = "gaze_x_processed_px" if "gaze_x_processed_px" in gaze_table.schema.names else "gaze_x_px"
        y_name = "gaze_y_processed_px" if "gaze_y_processed_px" in gaze_table.schema.names else "gaze_y_px"
        gaze_valid = np.ascontiguousarray(numpy_truthy_mask(gaze_table.column(valid_name)))
        x = np.ascontiguousarray(gaze_table.column(x_name).cast(pa.float64()).to_numpy())
        y = np.ascontiguousarray(gaze_table.column(y_name).cast(pa.float64()).to_numpy())
        times_f = np.ascontiguousarray(times_us.astype(np.float64))

        n = gaze_table.num_rows
        types = np.full(n, SAMPLE_NONE, dtype=np.int8)

        # Pair (i, i+1) classifies sample i; NaN coordinates yield NaN velocity -> saccade.
        for start in range(0, n - 1, VELOCITY_CHUNK_SIZE):
            raise_if_cancelled(cancellation, "I-VT spatial event detection job cancelled by user")
            stop = min(n - 1, start + VELOCITY_CHUNK_SIZE)
            types[start:stop] = native.run(
                "ivt_spatial_classify",
                (x, y, times_f, gaze_valid, v_threshold, start, stop),
                lambda: _classify_spatial_chunk(x, y, times_f, gaze_valid, v_threshold, start, stop),
            )

        # Last sample inherits the type of its predecessor.
        if n > 1 and types[n - 2] != SAMPLE_NONE:
            types[n - 1] = types[n - 2]

        if n > 1:
            raise_if_cancelled(cancellation, "I-VT spatial event detection job cancelled by user")

        return collapse_runs(
            types,
            times_us.astype(np.int64, copy=False),
            sample_ids.astype(np.int64, copy=False),
            id_prefix="evt_ivt_sp_",
            algorithm_id="ivt_spatial",
            event_run_id=event_run_id,
            param_hash=param_hash,
            min_fix_dur_us=min_fix_dur_us,
        )
