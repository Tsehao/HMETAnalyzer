"""Port separating Epoch UI/application code from V01 persistence."""

from __future__ import annotations

from typing import Optional, Protocol

from hmet_analyzer.application.dto.epoch import (
    EpochConditionView,
    EpochDesignView,
    EpochExportResultView,
    EpochSectionRevisionView,
    SaveEpochDesignCommand,
    SaveEpochSectionCommand,
)


class EpochPort(Protocol):
    # Structured Epoch V2 design/section API.
    def get_design(self, project_id: str, design_revision_id: Optional[str] = None) -> EpochDesignView: ...

    def save_design(self, command: SaveEpochDesignCommand) -> EpochDesignView: ...

    def resolve_condition(self, project_id: str, design_revision_id: str, assignments: tuple[tuple[str, str], ...]) -> EpochConditionView: ...

    def get_section_revision(self, project_id: str, recording_id: str, revision_id: Optional[str] = None, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def save_section(self, command: SaveEpochSectionCommand) -> EpochSectionRevisionView: ...

    def delete_section(self, project_id: str, recording_id: str, section_id: str, based_on_revision_id: Optional[str], design_revision_id: str, video_sha256: str, total_frames: int, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def finalize_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def reopen_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView: ...

    def export_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochExportResultView: ...
