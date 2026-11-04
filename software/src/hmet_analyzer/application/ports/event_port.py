"""Event Port — Protocol for event detector enumeration and detection runs."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.analysis import (
    DetectorDescriptorView,
    DiagnosticLogEntryView,
    EventArtifactAvailabilityView,
    EventDetectionRequestView,
    EventQASummaryView,
    EventRunDetailView,
    EventTimelineWindow,
    EventValidationView,
    GroupQASummaryView,
    RecordingEligibilityView,
)

from hmet_analyzer.application.dto.common import ProgressSink
from hmet_analyzer.application.ports.cancellation_port import CancellationPort


class EventPort(Protocol):
    """Protocol decoupling analysis controllers from V01 event service."""

    def list_detectors(
        self,
        project_id: str | None = None,
        recording_id: str | None = None,
    ) -> list[DetectorDescriptorView]:
        """Return available event detector algorithms dynamically from backend."""
        ...

    def validate_request(self, request: EventDetectionRequestView) -> EventValidationView:
        """Validate parameters for an event detection run."""
        ...

    def start_detection(
        self,
        request: EventDetectionRequestView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> EventRunDetailView:
        """Execute event detection algorithm run on backend."""
        ...

    def list_event_runs(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[EventRunDetailView]:
        """List historical event detection runs for a recording."""
        ...

    def get_timeline_window(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        start_us: int,
        duration_us: int,
        max_sample_points: int = 5000,
    ) -> EventTimelineWindow:
        """Query structured event and sample points within a time window for preview and QA."""
        ...

    def get_event_qa_summary(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> EventQASummaryView:
        """Return QA summary for one completed event run."""
        ...

    def list_event_run_diagnostics(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        limit: int = 100,
    ) -> list[DiagnosticLogEntryView]:
        """Return structured diagnostic log entries for one event run."""
        ...

    def get_event_artifact_availability(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> EventArtifactAvailabilityView:
        """Return which export artifacts are available for one event run."""
        ...

    def get_recordings_eligibility(
        self,
        project_id: str,
    ) -> list[RecordingEligibilityView]:
        """Return project-wide eligibility and status for all recordings."""
        ...

    def get_group_qa_summary(
        self,
        project_id: str,
        recording_ids: tuple[str, ...],
        batch_run_id: str | None = None,
    ) -> GroupQASummaryView:
        """Calculate and return group-level QA metrics and distribution histogram."""
        ...

