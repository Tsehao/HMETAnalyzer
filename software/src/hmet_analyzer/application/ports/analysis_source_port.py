"""Application boundary for post-Sync source catalog and selection."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.analysis_source import (
    AnalysisSourceSelectionView,
    AnalysisSourceView,
)
from hmet_analyzer.application.dto.sync_preview import SceneVideoDescriptorView


class AnalysisSourcePort(Protocol):
    def list_sources(
        self, project_id: str, recording_id: str | None = None
    ) -> tuple[AnalysisSourceView, ...]:
        ...

    def get_source(
        self, project_id: str, recording_id: str, source_id: str
    ) -> AnalysisSourceView:
        ...

    def resolve_source(
        self, project_id: str, recording_id: str, source_id: str | None = None
    ) -> AnalysisSourceView:
        ...

    def set_active_source(
        self, project_id: str, recording_id: str, source_id: str
    ) -> AnalysisSourceSelectionView:
        ...

    def get_default_source_id(
        self, project_id: str, recording_id: str
    ) -> str:
        ...

    def get_video_descriptor(
        self, project_id: str, recording_id: str, source_id: str | None = None
    ) -> SceneVideoDescriptorView:
        """Resolve the selected source into the decoder-owned descriptor."""
        ...

    def fixation_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict, ...]:
        ...

    def gaze_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict, ...]:
        ...

    def gaze_transfer_display_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ) -> tuple[dict, ...]:
        """Read real rows plus display-only derived fixation points."""
        ...

    def event_time_projection_rows(
        self, project_id: str, recording_id: str, source_id: str
    ) -> tuple[dict, ...]:
        ...
