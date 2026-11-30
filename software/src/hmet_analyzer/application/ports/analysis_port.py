"""Analysis Port — Protocol for data preprocessing configurations and runs."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.analysis import (
    InputStatusView,
    PreprocessingConfigView,
    PreprocessingMethodView,
    PreprocessingRunSummaryView,
    ProvenanceView,
)
from hmet_analyzer.application.dto.common import CapabilityState, ProgressSink
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort


class PreprocessingPort(Protocol):
    """Protocol for data preprocessing configuration drafts and execution."""

    @property
    def capability(self) -> CapabilityState:
        """Indicate implementation capability."""
        ...

    def validate_config(self, config: PreprocessingConfigView) -> list[UserError]:
        """Validate preprocessing parameters returning UserErrors if any."""
        ...

    def list_preprocessing_methods(self) -> list[PreprocessingMethodView]:
        """Return every registered validity/smoothing/interpolation method with its parameters."""
        ...

    def get_config(self, project_id: str, recording_id: str) -> PreprocessingConfigView:
        """Retrieve current preprocessing config draft."""
        ...

    def save_config(
        self,
        project_id: str,
        recording_id: str,
        config: PreprocessingConfigView,
    ) -> ProvenanceView:
        """Save preprocessing config draft."""
        ...

    def start_run(
        self,
        project_id: str,
        recording_id: str,
        config: PreprocessingConfigView,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> str:
        """Execute preprocessing pipeline run returning the resulting preprocess_run_id."""
        ...

    def get_input_status(
        self,
        project_id: str,
        recording_id: str,
        preprocess_run_id: str | None = None,
    ) -> InputStatusView:
        """Get input status view for raw canonical or preprocessed gaze data."""
        ...

    def list_runs(
        self,
        project_id: str,
        recording_id: str,
    ) -> list[PreprocessingRunSummaryView]:
        """List completed preprocessing runs for recording."""
        ...

    def get_run(
        self,
        project_id: str,
        recording_id: str,
        preprocess_run_id: str,
    ) -> PreprocessingRunSummaryView:
        """Get a specific completed preprocessing run."""
        ...
