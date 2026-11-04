from __future__ import annotations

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
        gaze_valid = gaze_table.column(valid_name).to_numpy()
        x = gaze_table.column(x_name).to_numpy()
        y = gaze_table.column(y_name).to_numpy()

        n = len(sample_ids)
        sample_types: list[Optional[str]] = [None] * n

        # Based on GitHub IVT logic
        for i in range(n - 1):
            if cancellation and cancellation.is_cancelled():
                from headgaze_v01.api.errors import ErrorCode, HeadGazeError
                raise HeadGazeError(ErrorCode.JOB_CANCELLED, "I-VT spatial event detection job cancelled by user")

            if not (gaze_valid[i] and gaze_valid[i+1]):
                continue

            dx = float(x[i+1]) - float(x[i])
            dy = float(y[i+1]) - float(y[i])
            dt_s = (float(times_us[i+1]) - float(times_us[i])) / 1_000_000.0
            
            if dt_s <= 0:
                continue

            dist = np.sqrt(dx**2 + dy**2)
            velocity = dist / dt_s
            
            if velocity < v_threshold:
                sample_types[i] = "fixation"
            else:
                sample_types[i] = "saccade"
                
        # Handle the last element type propagation like github
        if n > 1 and sample_types[n-2] is not None:
            sample_types[n-1] = sample_types[n-2]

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
                    onset = int(times_us[start_idx])
                    offset = int(times_us[end_idx])
                    dur = offset - onset

                    if current_type != "fixation" or dur >= min_fix_dur_us:
                        e_id = f"evt_ivt_sp_{event_seq:06d}"
                        event_seq += 1

                        event_ids.append(e_id)
                        event_run_ids.append(event_run_id)
                        algorithm_ids.append("ivt_spatial")
                        event_type_list.append(current_type)
                        onset_us_list.append(onset)
                        offset_us_list.append(offset)
                        duration_us_list.append(max(0, dur))
                        start_sample_ids.append(int(sample_ids[start_idx]))
                        end_sample_ids.append(int(sample_ids[end_idx]))
                        confidences.append(1.0)
                        parameters_hashes.append(param_hash)

                        for s_i in range(start_idx, end_idx + 1):
                            mem_sample_ids.append(int(sample_ids[s_i]))
                            mem_event_ids.append(e_id)
                            mem_event_types.append(current_type)

                current_type = st
                start_idx = i

        if current_type is not None and n > 0:
            end_idx = n - 1
            onset = int(times_us[start_idx])
            offset = int(times_us[end_idx])
            dur = offset - onset
            if current_type != "fixation" or dur >= min_fix_dur_us:
                e_id = f"evt_ivt_sp_{event_seq:06d}"
                event_ids.append(e_id)
                event_run_ids.append(event_run_id)
                algorithm_ids.append("ivt_spatial")
                event_type_list.append(current_type)
                onset_us_list.append(onset)
                offset_us_list.append(offset)
                duration_us_list.append(max(0, dur))
                start_sample_ids.append(int(sample_ids[start_idx]))
                end_sample_ids.append(int(sample_ids[end_idx]))
                confidences.append(1.0)
                parameters_hashes.append(param_hash)

                for s_i in range(start_idx, end_idx + 1):
                    mem_sample_ids.append(int(sample_ids[s_i]))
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
            algorithm_id="ivt_spatial",
            events_table=events_table,
            membership_table=mem_table,
            parameters_sha256=param_hash,
            event_count=len(event_ids),
        )
