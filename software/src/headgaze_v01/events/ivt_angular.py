from __future__ import annotations

import math
from typing import Optional
import numpy as np
import pyarrow as pa

from headgaze_v01.api.contracts import InputValidationReport, InspectionIssueDTO
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.domain.enums import Severity
from headgaze_v01.domain.event_schema import build_events_schema, build_sample_membership_schema
from headgaze_v01.events.protocol import (
    EventDetectionRequest,
    EventDetectionResult,
    EventDetector,
    EventDetectorDescriptor,
)

def _unit_vector(x: float, y: float, z: float) -> tuple[float, float, float] | None:
    norm = math.sqrt(x * x + y * y + z * z)
    if norm <= 0.0:
        return None
    return (x / norm, y / norm, z / norm)

class IVTAngularDetector(EventDetector):
    def __init__(self) -> None:
        self._descriptor = EventDetectorDescriptor(
            algorithm_id="ivt_angular",
            display_name="3D Angular Velocity I-VT Detector",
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
        req_cols = [
            "t_session_us",
            "gaze_valid",
            "left_gaze_direction_x",
            "left_gaze_direction_y",
            "left_gaze_direction_z",
            "left_gaze_direction_valid",
        ]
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

        sample_ids = gaze_table.column("sample_id").to_pylist()
        times_us = gaze_table.column("t_session_us").to_pylist()
        valid_name = "preprocess_valid" if "preprocess_valid" in gaze_table.schema.names else "gaze_valid"
        gaze_valid = gaze_table.column(valid_name).to_pylist()
        dir_valid = gaze_table.column("left_gaze_direction_valid").to_pylist() if "left_gaze_direction_valid" in gaze_table.schema.names else gaze_valid

        # Extract 3D direction vectors
        dir_x = gaze_table.column("left_gaze_direction_x").to_pylist() if "left_gaze_direction_x" in gaze_table.schema.names else [None] * len(sample_ids)
        dir_y = gaze_table.column("left_gaze_direction_y").to_pylist() if "left_gaze_direction_y" in gaze_table.schema.names else [None] * len(sample_ids)
        dir_z = gaze_table.column("left_gaze_direction_z").to_pylist() if "left_gaze_direction_z" in gaze_table.schema.names else [None] * len(sample_ids)

        n = len(sample_ids)
        sample_types: list[Optional[str]] = [None] * n

        # Vectorized angular velocity calculation
        for i in range(1, n):
            if cancellation and cancellation.is_cancelled():
                from headgaze_v01.api.errors import ErrorCode, HeadGazeError
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "I-VT angular event detection job cancelled by user")

            if not (gaze_valid[i] and gaze_valid[i - 1] and dir_valid[i] and dir_valid[i - 1]):
                continue

            x1, y1, z1 = dir_x[i - 1], dir_y[i - 1], dir_z[i - 1]
            x2, y2, z2 = dir_x[i], dir_y[i], dir_z[i]

            if None in (x1, y1, z1, x2, y2, z2):
                continue

            dt_s = (times_us[i] - times_us[i - 1]) / 1_000_000.0
            if dt_s <= 0:
                continue

            # Normalize direction vectors before the dot product so the angle
            # is correct even when the source does not provide unit vectors.
            v1 = _unit_vector(x1, y1, z1)
            v2 = _unit_vector(x2, y2, z2)
            if v1 is None or v2 is None:
                continue
            dot = v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]
            dot_clipped = max(-1.0, min(1.0, dot))
            angle_rad = np.arccos(dot_clipped)
            angle_deg = np.degrees(angle_rad)
            vel_deg_s = angle_deg / dt_s

            if vel_deg_s < vel_thresh:
                sample_types[i] = "fixation"
            else:
                sample_types[i] = "saccade"

        # Propagate type to index 0 if index 1 is assigned
        if n > 1 and sample_types[1] is not None:
            sample_types[0] = sample_types[1]

        # Collapse sample types into events
        event_ids: list[str] = []
        event_run_ids: list[str] = []
        algorithm_ids: list[str] = []
        event_type_list: list[str] = []
        onset_us_list: list[int] = []
        offset_us_list: list[int] = []
        duration_us_list: list[int] = []
        start_sample_ids: list[int] = []
        end_sample_ids: list[int] = []
        confidences: list[Optional[float]] = []
        parameters_hashes: list[str] = []

        mem_sample_ids: list[int] = []
        mem_event_ids: list[str] = []
        mem_event_types: list[str] = []

        current_type: Optional[str] = None
        start_idx: int = 0
        event_seq = 1

        for i in range(n):
            st = sample_types[i]
            if st != current_type:
                if current_type is not None:
                    end_idx = i - 1
                    onset = times_us[start_idx]
                    offset = times_us[end_idx]
                    dur = offset - onset

                    if current_type != "fixation" or dur >= min_fix_dur_us:
                        e_id = f"evt_ivt_{event_seq:06d}"
                        event_seq += 1

                        event_ids.append(e_id)
                        event_run_ids.append(event_run_id)
                        algorithm_ids.append("ivt_angular")
                        event_type_list.append(current_type)
                        onset_us_list.append(onset)
                        offset_us_list.append(offset)
                        duration_us_list.append(max(0, dur))
                        start_sample_ids.append(sample_ids[start_idx])
                        end_sample_ids.append(sample_ids[end_idx])
                        confidences.append(1.0)
                        parameters_hashes.append(param_hash)

                        for s_i in range(start_idx, end_idx + 1):
                            mem_sample_ids.append(sample_ids[s_i])
                            mem_event_ids.append(e_id)
                            mem_event_types.append(current_type)

                current_type = st
                start_idx = i

        if current_type is not None and n > 0:
            end_idx = n - 1
            onset = times_us[start_idx]
            offset = times_us[end_idx]
            dur = offset - onset
            if current_type != "fixation" or dur >= min_fix_dur_us:
                e_id = f"evt_ivt_{event_seq:06d}"
                event_ids.append(e_id)
                event_run_ids.append(event_run_id)
                algorithm_ids.append("ivt_angular")
                event_type_list.append(current_type)
                onset_us_list.append(onset)
                offset_us_list.append(offset)
                duration_us_list.append(max(0, dur))
                start_sample_ids.append(sample_ids[start_idx])
                end_sample_ids.append(sample_ids[end_idx])
                confidences.append(1.0)
                parameters_hashes.append(param_hash)

                for s_i in range(start_idx, end_idx + 1):
                    mem_sample_ids.append(sample_ids[s_i])
                    mem_event_ids.append(e_id)
                    mem_event_types.append(current_type)

        events_schema = build_events_schema()
        dict_type = pa.dictionary(pa.int8(), pa.string())

        events_data = [
            pa.array(event_ids, type=pa.string()),
            pa.array(event_run_ids, type=pa.string()),
            pa.array(algorithm_ids, type=pa.string()),
            pa.array(event_type_list, type=dict_type),
            pa.array(onset_us_list, type=pa.int64()),
            pa.array(offset_us_list, type=pa.int64()),
            pa.array(duration_us_list, type=pa.int64()),
            pa.array(start_sample_ids, type=pa.int64()),
            pa.array(end_sample_ids, type=pa.int64()),
            pa.array(confidences, type=pa.float64()),
            pa.array(parameters_hashes, type=pa.string()),
        ]
        events_table = pa.Table.from_arrays(events_data, schema=events_schema)

        mem_schema = build_sample_membership_schema()
        mem_data = [
            pa.array(mem_sample_ids, type=pa.int64()),
            pa.array(mem_event_ids, type=pa.string()),
            pa.array(mem_event_types, type=dict_type),
        ]
        mem_table = pa.Table.from_arrays(mem_data, schema=mem_schema)

        return EventDetectionResult(
            event_run_id=event_run_id,
            algorithm_id="ivt_angular",
            events_table=events_table,
            membership_table=mem_table,
            parameters_sha256=param_hash,
            event_count=len(event_ids),
        )
