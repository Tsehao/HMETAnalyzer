"""Port separating Epoch UI/application code from V01 persistence."""

from __future__ import annotations

from typing import Optional, Protocol

from hmet_analyzer.application.dto.epoch import (
    EditEpochDesignCommand,
    EpochConditionView,
    EpochDesignEditView,
    EpochDesignUsageView,
    EpochDesignView,
    EpochExportResultView,
    EpochSectionRevisionView,
    SaveEpochDesignCommand,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.geofence import (
    CommitGeofenceEpochsResultView,
    GeofenceEpochPreviewView,
    GeofenceZoneView,
    ProjectGeofenceSetView,
)


class EpochPort(Protocol):
    # Structured Epoch V2 design/section API.
    def get_design(self, project_id: str, design_revision_id: Optional[str] = None) -> EpochDesignView: ...

    def save_design(self, command: SaveEpochDesignCommand) -> EpochDesignView: ...

    def edit_design(self, command: EditEpochDesignCommand) -> EpochDesignEditView: ...

    def design_usage(self, project_id: str, factor_id: str, level_id: str = "") -> EpochDesignUsageView: ...

    def resolve_condition(self, project_id: str, design_revision_id: str, assignments: tuple[tuple[str, str], ...]) -> EpochConditionView: ...

    def get_section_revision(self, project_id: str, recording_id: str, revision_id: Optional[str] = None, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def save_section(self, command: SaveEpochSectionCommand) -> EpochSectionRevisionView: ...

    def delete_section(self, project_id: str, recording_id: str, section_id: str, based_on_revision_id: Optional[str], design_revision_id: str, video_sha256: str, total_frames: int, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def finalize_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def reopen_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def export_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochExportResultView: ...

    def set_section_review_status(self, project_id: str, recording_id: str, revision_id: str, section_id: str, review_status: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def restore_gps_section(self, project_id: str, recording_id: str, based_on_revision_id: str, section_id: str, video_sha256: str, total_frames: int, frame_rate: float = 30.0, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def publish_epoch_review(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    # Project-shared GPS geofence library and automatic Epoch computation.
    def get_geofence_set(self, project_id: str) -> ProjectGeofenceSetView: ...

    def save_geofence_set(
        self,
        project_id: str,
        zones: tuple[GeofenceZoneView, ...],
        design_revision_id: Optional[str] = None,
    ) -> ProjectGeofenceSetView: ...

    def preview_epochs_from_geofences(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        total_frames: int = 0,
        frame_rate: Optional[float] = None,
        zones: Optional[tuple[GeofenceZoneView, ...]] = None,
    ) -> GeofenceEpochPreviewView: ...

    def commit_epochs_from_geofences(
        self,
        project_id: str,
        recording_ids: tuple[str, ...],
        *,
        primary_recording_id: str = "",
        analysis_source_id: str = "original_scene",
        design_revision_id: Optional[str] = None,
        replace_previous_gps: bool = True,
        zones: Optional[tuple[GeofenceZoneView, ...]] = None,
    ) -> CommitGeofenceEpochsResultView: ...
