"""V01 adapter implementing the GUI EpochPort."""

from __future__ import annotations

from typing import Optional

from headgaze_v01.api.contracts import (
    DeleteEpochSectionRequest,
    ExportEpochSectionsRequest,
    FinalizeEpochSectionsRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    EpochFactorAssignmentDTO,
    EpochFactorDTO,
    EpochLevelDTO,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
)
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.engine import HeadGazeEngine

from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.dto.epoch import (
    EpochConditionView,
    EpochDesignView,
    EpochExportResultView,
    EpochFactorAssignmentView,
    EpochFactorView,
    EpochLevelView,
    EpochSectionRevisionView,
    EpochSectionView,
    SaveEpochDesignCommand,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.ports.epoch_port import EpochPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class V01EpochAdapter(EpochPort):
    """Map HeadGazeEngine Epoch V2 DTOs to GUI-side immutable views."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL

    def get_design(self, project_id: str, design_revision_id: Optional[str] = None) -> EpochDesignView:
        try:
            return self._design_view(self._engine.get_epoch_design(GetEpochDesignRequest(project_id=project_id, design_revision_id=design_revision_id)))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def save_design(self, command: SaveEpochDesignCommand) -> EpochDesignView:
        try:
            request = SaveEpochDesignRequest(
                project_id=command.project_id,
                expected_design_revision_id=command.expected_design_revision_id,
                factors=[EpochFactorDTO(factor_id=factor.factor_id, display_name=factor.display_name, order=factor.order, active=factor.active, levels=[EpochLevelDTO(level_id=level.level_id, display_name=level.display_name, order=level.order, active=level.active) for level in factor.levels]) for factor in command.factors],
            )
            return self._design_view(self._engine.save_epoch_design(request))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def resolve_condition(self, project_id: str, design_revision_id: str, assignments: tuple[tuple[str, str], ...]) -> EpochConditionView:
        try:
            response = self._engine.resolve_epoch_condition(ResolveEpochConditionRequest(project_id=project_id, design_revision_id=design_revision_id, assignments=[EpochFactorAssignmentDTO(factor_id=factor_id, level_id=level_id) for factor_id, level_id in assignments]))
            return self._condition_view(response)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_section_revision(self, project_id: str, recording_id: str, revision_id: Optional[str] = None, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView:
        try:
            response = self._engine.get_epoch_section_revision(GetEpochSectionRevisionRequest(project_id=project_id, recording_id=recording_id, epoch_revision_id=revision_id, analysis_source_id=analysis_source_id))
            return self._section_revision_view(response)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def save_section(self, command: SaveEpochSectionCommand) -> EpochSectionRevisionView:
        try:
            request = SaveEpochSectionRequest(
                project_id=command.project_id,
                recording_id=command.recording_id,
                based_on_revision_id=command.based_on_revision_id,
                design_revision_id=command.design_revision_id,
                assignments=[EpochFactorAssignmentDTO(factor_id=item.factor_id, level_id=item.level_id) for item in command.assignments],
                start_frame_idx=command.start_frame_idx,
                end_frame_idx=command.end_frame_idx,
                start_time_us=command.start_time_us,
                end_time_exclusive_us=command.end_time_exclusive_us,
                time_quality=command.time_quality,
                frame_rate=command.frame_rate,
                video_sha256=command.video_sha256,
                total_frames=command.total_frames,
                edited_section_id=command.edited_section_id,
                note=command.note,
                analysis_source_id=command.analysis_source_id,
                analysis_source_kind=command.analysis_source_kind,
                event_projection_id=command.event_projection_id,
            )
            return self._section_revision_view(self._engine.save_epoch_section(request))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def delete_section(self, project_id: str, recording_id: str, section_id: str, based_on_revision_id: Optional[str], design_revision_id: str, video_sha256: str, total_frames: int, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView:
        try:
            request = DeleteEpochSectionRequest(project_id=project_id, recording_id=recording_id, section_id=section_id, based_on_revision_id=based_on_revision_id, design_revision_id=design_revision_id, video_sha256=video_sha256, total_frames=total_frames, analysis_source_id=analysis_source_id)
            return self._section_revision_view(self._engine.delete_epoch_section(request))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def finalize_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView:
        try:
            return self._section_revision_view(self._engine.finalize_epoch_sections(FinalizeEpochSectionsRequest(project_id=project_id, recording_id=recording_id, epoch_revision_id=revision_id, analysis_source_id=analysis_source_id)))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def reopen_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochSectionRevisionView:
        try:
            return self._section_revision_view(self._engine.reopen_epoch_sections(ReopenEpochSectionsRequest(project_id=project_id, recording_id=recording_id, epoch_revision_id=revision_id, analysis_source_id=analysis_source_id)))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def export_sections(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str = "original_scene") -> EpochExportResultView:
        try:
            response = self._engine.export_epoch_sections(ExportEpochSectionsRequest(project_id=project_id, recording_id=recording_id, epoch_revision_id=revision_id, analysis_source_id=analysis_source_id))
            return EpochExportResultView(response.export_dir, response.manifest.model_dump(mode="json"))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    @staticmethod
    def _level_view(item) -> EpochLevelView:
        return EpochLevelView(item.level_id, item.display_name, item.order, item.active)

    @classmethod
    def _factor_view(cls, item) -> EpochFactorView:
        return EpochFactorView(item.factor_id, item.display_name, item.order, item.active, tuple(cls._level_view(level) for level in item.levels))

    @classmethod
    def _design_view(cls, item) -> EpochDesignView:
        return EpochDesignView(item.schema_version, item.project_id, item.design_revision_id, item.parent_revision_id, item.created_at_utc, tuple(cls._factor_view(factor) for factor in item.factors))

    @staticmethod
    def _condition_view(item) -> EpochConditionView:
        return EpochConditionView(item.condition_id, item.project_id, item.design_revision_id, tuple(EpochFactorAssignmentView(a.factor_id, a.level_id) for a in item.assignments), item.display_name, item.color_hex, item.created_at_utc)

    @staticmethod
    def _section_view(item) -> EpochSectionView:
        return EpochSectionView(item.project_id, item.recording_id, item.section_id, item.condition_id, item.design_revision_id, item.analysis_source_id, item.analysis_source_kind, item.video_sha256, item.start_frame_idx, item.end_frame_idx, item.start_time_us, item.end_time_exclusive_us, item.time_quality, item.created_at_utc, item.supersedes_section_id, item.note, item.event_projection_id)

    @classmethod
    def _section_revision_view(cls, item) -> EpochSectionRevisionView:
        return EpochSectionRevisionView(item.schema_version, item.epoch_revision_id, item.project_id, item.recording_id, item.parent_revision_id, item.status, item.design_revision_id, item.analysis_source_id, item.analysis_source_kind, item.video_sha256, item.total_frames, item.created_at_utc, tuple(cls._section_view(section) for section in item.sections), tuple(cls._condition_view(condition) for condition in item.conditions), cls._design_view(item.design), item.finalized_at_utc)
