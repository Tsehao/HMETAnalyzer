"""V01 adapter implementing the GUI EpochPort."""

from __future__ import annotations

from typing import Optional

from headgaze_v01.api.contracts import (
    CommitGeofenceEpochsRequest,
    DeleteEpochSectionRequest,
    EditEpochDesignRequest,
    GetEpochDesignUsageRequest,
    ExportEpochSectionsRequest,
    FinalizeEpochSectionsRequest,
    GeofenceZoneDTO,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    GetGeofenceSetRequest,
    LatLonPointDTO,
    PreviewGeofenceEpochsRequest,
    EpochFactorAssignmentDTO,
    EpochFactorDTO,
    EpochLevelDTO,
    PublishEpochReviewRequest,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    RestoreGpsEpochSectionRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
    SaveGeofenceSetRequest,
    SetEpochSectionReviewStatusRequest,
)
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.engine import HeadGazeEngine

from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.dto.epoch import (
    EditEpochDesignCommand,
    EpochConditionView,
    EpochDesignEditView,
    EpochDesignUsageView,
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
from hmet_analyzer.application.dto.geofence import (
    CommitGeofenceEpochsResultView,
    GeofenceEpochPreviewView,
    GeofencePreviewSpanView,
    GeofenceZoneView,
    LatLonPointView,
    ProjectGeofenceSetView,
    RecordingGeofenceCommitView,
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

    def edit_design(self, command: EditEpochDesignCommand) -> EpochDesignEditView:
        try:
            response = self._engine.edit_epoch_design(
                EditEpochDesignRequest(
                    project_id=command.project_id,
                    action=command.action,
                    factor_id=command.factor_id,
                    level_id=command.level_id,
                    name=command.name,
                    expected_design_revision_id=command.expected_design_revision_id,
                    cascade=command.cascade,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return EpochDesignEditView(
            self._design_view(response.design), response.factor_id, response.level_id
        )

    def design_usage(self, project_id: str, factor_id: str, level_id: str = "") -> EpochDesignUsageView:
        try:
            usage = self._engine.get_epoch_design_usage(
                GetEpochDesignUsageRequest(project_id=project_id, factor_id=factor_id, level_id=level_id)
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return EpochDesignUsageView(
            sections=usage.sections,
            recordings=usage.recordings,
            finalized_recordings=usage.finalized_recordings,
            zones=usage.zones,
            rules=usage.rules,
        )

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

    def set_section_review_status(
        self,
        project_id: str,
        recording_id: str,
        revision_id: str,
        section_id: str,
        review_status: str,
        analysis_source_id: str = "original_scene",
    ) -> EpochSectionRevisionView:
        try:
            dto = self._engine.set_epoch_section_review_status(
                SetEpochSectionReviewStatusRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    epoch_revision_id=revision_id,
                    section_id=section_id,
                    review_status=review_status,
                    analysis_source_id=analysis_source_id,
                )
            )
            return self._section_revision_view(dto)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def restore_gps_section(
        self,
        project_id: str,
        recording_id: str,
        based_on_revision_id: str,
        section_id: str,
        video_sha256: str,
        total_frames: int,
        frame_rate: float = 30.0,
        analysis_source_id: str = "original_scene",
    ) -> EpochSectionRevisionView:
        try:
            dto = self._engine.restore_gps_epoch_section(
                RestoreGpsEpochSectionRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    based_on_revision_id=based_on_revision_id,
                    section_id=section_id,
                    video_sha256=video_sha256,
                    total_frames=total_frames,
                    frame_rate=float(frame_rate or 30.0),
                    analysis_source_id=analysis_source_id,
                )
            )
            return self._section_revision_view(dto)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def publish_epoch_review(
        self,
        project_id: str,
        recording_id: str,
        revision_id: str,
        analysis_source_id: str = "original_scene",
    ) -> EpochSectionRevisionView:
        try:
            dto = self._engine.publish_epoch_review(
                PublishEpochReviewRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    epoch_revision_id=revision_id,
                    analysis_source_id=analysis_source_id,
                )
            )
            return self._section_revision_view(dto)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_geofence_set(self, project_id: str) -> ProjectGeofenceSetView:
        try:
            dto = self._engine.get_geofence_set(GetGeofenceSetRequest(project_id=project_id))
            return self._geofence_set_view(dto)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def save_geofence_set(
        self,
        project_id: str,
        zones: tuple[GeofenceZoneView, ...],
        design_revision_id: Optional[str] = None,
    ) -> ProjectGeofenceSetView:
        try:
            req = SaveGeofenceSetRequest(
                project_id=project_id,
                design_revision_id=design_revision_id,
                zones=[self._zone_dto(z) for z in zones],
            )
            return self._geofence_set_view(self._engine.save_geofence_set(req))
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def preview_epochs_from_geofences(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        total_frames: int = 0,
        frame_rate: Optional[float] = None,
        zones: Optional[tuple[GeofenceZoneView, ...]] = None,
    ) -> GeofenceEpochPreviewView:
        try:
            req = PreviewGeofenceEpochsRequest(
                project_id=project_id,
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                total_frames=int(total_frames or 0),
                frame_rate=frame_rate,
                zones=[self._zone_dto(z) for z in zones] if zones is not None else None,
            )
            dto = self._engine.preview_epochs_from_geofences(req)
            return GeofenceEpochPreviewView(
                project_id=dto.project_id,
                recording_id=dto.recording_id,
                analysis_source_id=dto.analysis_source_id,
                aligned=dto.aligned,
                candidates=tuple(
                    GeofencePreviewSpanView(
                        candidate_id=c.candidate_id,
                        zone_id=c.zone_id,
                        zone_name=c.zone_name,
                        factor_id=c.factor_id,
                        level_id=c.level_id,
                        display_name=c.display_name,
                        color_hex=c.color_hex,
                        start_frame_idx=c.start_frame_idx,
                        end_frame_idx=c.end_frame_idx,
                        start_time_us=c.start_time_us,
                        end_time_exclusive_us=c.end_time_exclusive_us,
                        duration_ms=c.duration_ms,
                        point_count=c.point_count,
                        overlap_trimmed=c.overlap_trimmed,
                    )
                    for c in dto.candidates
                ),
                zone_hit_counts=dict(dto.zone_hit_counts),
                zone_duration_ms=dict(dto.zone_duration_ms),
                warnings=tuple(dto.warnings),
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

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
    ) -> CommitGeofenceEpochsResultView:
        try:
            req = CommitGeofenceEpochsRequest(
                project_id=project_id,
                recording_id=primary_recording_id or (recording_ids[0] if recording_ids else ""),
                recording_ids=list(recording_ids),
                analysis_source_id=analysis_source_id,
                design_revision_id=design_revision_id,
                replace_previous_gps=replace_previous_gps,
                zones=[self._zone_dto(z) for z in zones] if zones is not None else None,
            )
            dto = self._engine.commit_epochs_from_geofences(req)
            return CommitGeofenceEpochsResultView(
                project_id=dto.project_id,
                primary_recording_id=dto.primary_recording_id,
                results=tuple(
                    RecordingGeofenceCommitView(
                        recording_id=r.recording_id,
                        status=r.status,
                        epoch_revision_id=r.epoch_revision_id,
                        added_count=r.added_count,
                        kept_manual_count=r.kept_manual_count,
                        replaced_gps_count=r.replaced_gps_count,
                        reason=r.reason,
                    )
                    for r in dto.results
                ),
                primary_revision=(
                    self._section_revision_view(dto.primary_revision)
                    if dto.primary_revision is not None
                    else None
                ),
                total_added_count=dto.total_added_count,
                warnings=tuple(dto.warnings),
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    @staticmethod
    def _zone_dto(zone: GeofenceZoneView) -> GeofenceZoneDTO:
        return GeofenceZoneDTO(
            zone_id=zone.zone_id,
            name=zone.name,
            shape="circle" if zone.shape == "circle" else "polygon",
            center=(
                LatLonPointDTO(lat=zone.center.lat, lon=zone.center.lon)
                if zone.center is not None
                else None
            ),
            radius_m=zone.radius_m,
            vertices=[LatLonPointDTO(lat=v.lat, lon=v.lon) for v in zone.vertices],
            factor_id=zone.factor_id,
            level_id=zone.level_id,
            priority=zone.priority,
            min_dwell_ms=zone.min_dwell_ms,
            gap_merge_ms=zone.gap_merge_ms,
            buffer_m=zone.buffer_m,
            color_hex=zone.color_hex,
            enabled=zone.enabled,
        )

    @classmethod
    def _geofence_set_view(cls, dto) -> ProjectGeofenceSetView:
        return ProjectGeofenceSetView(
            schema_version=dto.schema_version,
            project_id=dto.project_id,
            geofence_revision_id=dto.geofence_revision_id,
            design_revision_id=dto.design_revision_id,
            updated_at_utc=dto.updated_at_utc,
            zones=tuple(
                GeofenceZoneView(
                    zone_id=z.zone_id,
                    name=z.name,
                    shape=z.shape,
                    center=(
                        LatLonPointView(lat=z.center.lat, lon=z.center.lon)
                        if z.center is not None
                        else None
                    ),
                    radius_m=z.radius_m,
                    vertices=tuple(LatLonPointView(lat=v.lat, lon=v.lon) for v in z.vertices),
                    factor_id=z.factor_id,
                    level_id=z.level_id,
                    priority=z.priority,
                    min_dwell_ms=z.min_dwell_ms,
                    gap_merge_ms=z.gap_merge_ms,
                    buffer_m=z.buffer_m,
                    color_hex=z.color_hex,
                    enabled=z.enabled,
                )
                for z in dto.zones
            ),
        )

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
        return EpochSectionView(
            item.project_id,
            item.recording_id,
            item.section_id,
            item.condition_id,
            item.design_revision_id,
            item.analysis_source_id,
            item.analysis_source_kind,
            item.video_sha256,
            item.start_frame_idx,
            item.end_frame_idx,
            item.start_time_us,
            item.end_time_exclusive_us,
            item.time_quality,
            item.created_at_utc,
            item.supersedes_section_id,
            item.note,
            item.event_projection_id,
            getattr(item, "origin", "manual"),
            getattr(item, "review_status", "unreviewed"),
            getattr(item, "source_zone_id", None),
            getattr(item, "source_zone_name", None),
            bool(getattr(item, "overlap_trimmed", False)),
            bool(getattr(item, "can_restore_gps", False)),
        )

    @classmethod
    def _section_revision_view(cls, item) -> EpochSectionRevisionView:
        return EpochSectionRevisionView(item.schema_version, item.epoch_revision_id, item.project_id, item.recording_id, item.parent_revision_id, item.status, item.design_revision_id, item.analysis_source_id, item.analysis_source_kind, item.video_sha256, item.total_frames, item.created_at_utc, tuple(cls._section_view(section) for section in item.sections), tuple(cls._condition_view(condition) for condition in item.conditions), cls._design_view(getattr(item, "labelling_design", None) or item.design), item.finalized_at_utc)
