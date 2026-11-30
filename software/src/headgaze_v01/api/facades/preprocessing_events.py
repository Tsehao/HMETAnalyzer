"""Preprocessing runs and event detection."""
from __future__ import annotations

from typing import Callable, Optional
from headgaze_v01.api.contracts import (
    DetectorListResponse,
    EventArtifactAvailability,
    EventDetectionJobSummary,
    EventExportReceipt,
    EventRunDetail,
    EventRunDiagnosticsResponse,
    EventRunListResponse,
    EventRunQASummary,
    EventTimelineWindowResponse,
    ExportEventArtifactsRequest,
    GetEventArtifactAvailabilityRequest,
    GetEventRunQASummaryRequest,
    GetEventRunRequest,
    GetEventTimelineWindowRequest,
    InputValidationReport,
    ListDetectorsRequest,
    ListEventRunDiagnosticsRequest,
    ListEventRunsRequest,
    PreprocessingJobSummary,
    PreprocessingMethodDTO,
    PreprocessingMethodListResponse,
    PreprocessingParameterDTO,
    ProgressEvent,
    StartDetectionRequest,
    StartPreprocessingRequest,
)
from headgaze_v01.application.jobs import CancellationToken
from headgaze_v01.preprocessing.method_registry import (
    PreprocessingMethodRegistry,
    default_preprocessing_registry,
)


def _method_list_response(registry: PreprocessingMethodRegistry) -> PreprocessingMethodListResponse:
    methods = [
        PreprocessingMethodDTO(
            stage=method.stage,
            method_id=method.method_id,
            display_name=method.display_name,
            description=method.description,
            parameters=[
                PreprocessingParameterDTO(
                    name=p.name,
                    label=p.label,
                    kind=p.kind,
                    unit=p.unit,
                    default=p.default,
                    minimum=p.minimum,
                    maximum=p.maximum,
                    required=p.required,
                    description=p.description,
                )
                for p in method.parameters
            ],
            available=method.available,
            unavailable_reason=method.unavailable_reason,
            source=registry.source_of(method.stage, method.method_id),
        )
        for method in registry.list()
    ]
    return PreprocessingMethodListResponse(methods=methods)


class PreprocessingEventsFacade:
    """Mixin for ``HeadGazeEngine``: Preprocessing runs and event detection. Methods use the engine's ``self.<service>`` attributes."""

    # Quality Control
    # Preprocessing
    def list_preprocessing_methods(self) -> PreprocessingMethodListResponse:
        """Every registered validity/smoothing/interpolation method with its parameters."""
        return _method_list_response(default_preprocessing_registry())

    def start_preprocessing(
        self,
        request: StartPreprocessingRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> PreprocessingJobSummary:
        return self.preprocessing_service.start_preprocessing(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    # Event Detection
    def list_event_detectors(self, request: Optional[ListDetectorsRequest] = None) -> DetectorListResponse:
        return self.event_service.list_detectors(request)

    def validate_event_request(self, request: StartDetectionRequest) -> InputValidationReport:
        return self.event_service.validate_request(request)

    def start_event_detection(
        self,
        request: StartDetectionRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> EventDetectionJobSummary:
        return self.event_service.start_detection(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def list_event_runs(self, request: ListEventRunsRequest) -> EventRunListResponse:
        return self.event_service.list_runs(request)

    def get_event_run(self, request: GetEventRunRequest) -> EventRunDetail:
        return self.event_service.get_run(request)

    def get_event_timeline_window(
        self, request: GetEventTimelineWindowRequest
    ) -> EventTimelineWindowResponse:
        return self.event_service.get_event_timeline_window(request)

    def get_event_run_qa_summary(
        self, request: GetEventRunQASummaryRequest
    ) -> EventRunQASummary:
        return self.event_service.get_event_run_qa_summary(request)

    def list_event_run_diagnostics(
        self, request: ListEventRunDiagnosticsRequest
    ) -> EventRunDiagnosticsResponse:
        return self.event_service.list_event_run_diagnostics(request)

    def get_event_artifact_availability(
        self, request: GetEventArtifactAvailabilityRequest
    ) -> EventArtifactAvailability:
        return self.event_service.get_event_artifact_availability(request)

    def export_event_artifacts(
        self, request: ExportEventArtifactsRequest
    ) -> EventExportReceipt:
        return self.event_service.export_event_artifacts(request)
