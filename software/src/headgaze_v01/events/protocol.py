from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Optional, Protocol
import pyarrow as pa

from headgaze_v01.api.contracts import InputValidationReport
from headgaze_v01.application.jobs import CancellationToken, ProgressSink

@dataclass(frozen=True)
class EventDetectorDescriptor:
    algorithm_id: str
    display_name: str
    version: str
    supported_event_types: tuple[str, ...]
    parameter_schema: dict[str, Any] = field(default_factory=dict)
    detector_kind: str = "algorithm"
    requires_columns: tuple[str, ...] = ()

@dataclass(frozen=True)
class EventDetectionRequest:
    project_id: str
    recording_id: str
    algorithm_id: str
    algorithm_version: str = "1.0.0"
    parameters: dict[str, Any] = field(default_factory=dict)
    input_columns: tuple[str, ...] = ("t_session_us", "gaze_valid")

    def calculate_parameters_sha256(self) -> str:
        param_json = json.dumps(self.parameters, sort_keys=True).encode("utf-8")
        return hashlib.sha256(param_json).hexdigest()

@dataclass(frozen=True)
class EventDetectionResult:
    event_run_id: str
    algorithm_id: str
    events_table: pa.Table
    membership_table: pa.Table
    parameters_sha256: str
    event_count: int
    warnings: list[str] = field(default_factory=list)
    raw_labels_summary: dict[str, int] = field(default_factory=dict)

class EventDetector(Protocol):
    @property
    def descriptor(self) -> EventDetectorDescriptor:
        ...

    def validate_input(
        self,
        request: EventDetectionRequest,
        gaze_table_schema: pa.Schema,
    ) -> InputValidationReport:
        ...

    def detect(
        self,
        gaze_table: pa.Table,
        request: EventDetectionRequest,
        event_run_id: str,
        progress: Optional[ProgressSink] = None,
        cancellation: Optional[CancellationToken] = None,
    ) -> EventDetectionResult:
        ...
