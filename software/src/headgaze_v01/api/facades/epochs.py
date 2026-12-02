"""Epoch V2 design/sections, GPS track projection and experiment markers."""
from __future__ import annotations

from headgaze_v01.api.contracts import (
    CommitGeofenceEpochsRequest,
    CommitGeofenceEpochsResultDTO,
    GeofenceEpochPreviewDTO,
    GetGeofenceSetRequest,
    GetGpsTrackRequest,
    GpsTrackResponse,
    DeleteEpochSectionRequest,
    EpochExportResultDTO,
    ExportEpochSectionsRequest,
    FinalizeEpochSectionsRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    PreviewGeofenceEpochsRequest,
    ProjectEpochDesignDTO,
    ProjectGeofenceSetDTO,
    PublishEpochReviewRequest,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    RestoreGpsEpochSectionRequest,
    EditEpochDesignRequest,
    EditEpochDesignResponse,
    EpochDesignUsageDTO,
    GetEpochDesignUsageRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
    SaveGeofenceSetRequest,
    SetEpochSectionReviewStatusRequest,
    EpochConditionDTO,
    EpochSectionRevisionDTO,
    AddManualMarkerRequest,
    InitializeExperimentMarkersRequest,
    CommitEpochSegmentationRequest,
    DeleteManualMarkerRequest,
    EpochSegmentationPreviewDTO,
    EpochSegmentationReceiptDTO,
    GetExperimentMarkersRequest,
    GetExperimentMarkersResponse,
    GetEpochSegmentationPreviewRequest,
    GetMarkerRuleSetRequest,
    GetMarkerRuleSetResponse,
    ImportExperimentMarkersRequest,
    ListMarkerCandidatesRequest,
    ListMarkerCandidatesResponse,
    MarkerCandidateDTO,
    MarkerRevisionDTO,
    MarkerRuleSetDTO,
    SaveMarkerRuleSetRequest,
    UpdateManualMarkerRequest,
)


class EpochFacade:
    """Mixin for ``HeadGazeEngine``: Epoch V2 design/sections, GPS track projection and experiment markers. Methods use the engine's ``self.<service>`` attributes."""

    # Epoch V2 structured design/section API.  Rules live in the application
    # services; the engine only keeps the public request boundary thin.
    def get_epoch_design(self, request: GetEpochDesignRequest) -> ProjectEpochDesignDTO:
        return self.epoch_v2_service.get_design(request)

    def get_epoch_design_usage(self, request: GetEpochDesignUsageRequest) -> EpochDesignUsageDTO:
        """Count the saved epochs, GPS zones and marker rules that use one factor or level."""
        return self.epoch_v2_service.get_design_usage(request)

    def edit_epoch_design(self, request: EditEpochDesignRequest) -> EditEpochDesignResponse:
        """Add or remove one factor or level of the current design."""
        return self.epoch_v2_service.edit_design(request)

    def save_epoch_design(self, request: SaveEpochDesignRequest) -> ProjectEpochDesignDTO:
        return self.epoch_v2_service.save_design(request)

    def resolve_epoch_condition(self, request: ResolveEpochConditionRequest) -> EpochConditionDTO:
        return self.epoch_v2_service.resolve_condition(request)

    def get_epoch_section_revision(self, request: GetEpochSectionRevisionRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.get_section_revision(request)

    def save_epoch_section(self, request: SaveEpochSectionRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.save_section(request)

    def delete_epoch_section(self, request: DeleteEpochSectionRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.delete_section(request)

    def finalize_epoch_sections(self, request: FinalizeEpochSectionsRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.finalize_sections(request)

    def reopen_epoch_sections(self, request: ReopenEpochSectionsRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.reopen_sections(request)

    def export_epoch_sections(self, request: ExportEpochSectionsRequest) -> EpochExportResultDTO:
        return self.epoch_export_service.export_sections(request)

    # GPS track projection (GPS-assisted Epoch annotation); read-only.
    def get_gps_track(self, request: GetGpsTrackRequest) -> GpsTrackResponse:
        return self.gps_track_service.get_track(request)

    # GPS geofence library and automatic Epoch calculation.
    def get_geofence_set(self, request: GetGeofenceSetRequest) -> ProjectGeofenceSetDTO:
        return self.gps_geofence_service.get_geofence_set(request)

    def save_geofence_set(self, request: SaveGeofenceSetRequest) -> ProjectGeofenceSetDTO:
        return self.gps_geofence_service.save_geofence_set(request)

    def preview_epochs_from_geofences(
        self, request: PreviewGeofenceEpochsRequest
    ) -> GeofenceEpochPreviewDTO:
        return self.gps_geofence_service.preview_epochs(request)

    def commit_epochs_from_geofences(
        self, request: CommitGeofenceEpochsRequest
    ) -> CommitGeofenceEpochsResultDTO:
        return self.gps_geofence_service.commit_epochs(request)

    # Experiment markers (marker-driven Epoch segmentation)
    def get_experiment_markers(self, request: GetExperimentMarkersRequest) -> GetExperimentMarkersResponse:
        return GetExperimentMarkersResponse(
            revision=self._marker_revision_dto(
                self.marker_service.get_markers(request.project_id, request.recording_id, request.analysis_source_id)
            )
        )

    def list_marker_candidates(self, request: ListMarkerCandidatesRequest) -> ListMarkerCandidatesResponse:
        return ListMarkerCandidatesResponse(
            candidates=[MarkerCandidateDTO.model_validate(item) for item in self.marker_service.list_candidates(request.project_id, request.recording_id)]
        )

    def import_experiment_markers(self, request: ImportExperimentMarkersRequest) -> MarkerRevisionDTO:
        profile = self._marker_profile_from_payload(request.profile)
        revision = self.marker_service.import_from_file(
            request.project_id,
            request.recording_id,
            request.analysis_source_id,
            request.video_sha256,
            request.file_path,
            profile,
        )
        return self._marker_revision_dto(revision)

    def initialize_experiment_markers(
        self, request: InitializeExperimentMarkersRequest
    ) -> MarkerRevisionDTO:
        revision = self.marker_service.initialize_markers(
            request.project_id, request.recording_id, request.analysis_source_id, request.video_sha256,
        )
        return self._marker_revision_dto(revision)

    def add_manual_marker(self, request: AddManualMarkerRequest) -> MarkerRevisionDTO:
        revision = self.marker_service.add_manual_marker(
            request.project_id, request.recording_id, request.analysis_source_id, request.video_sha256,
            marker_code=request.marker_code, frame_idx=request.frame_idx,
            marker_label=request.marker_label, note=request.note, pair_key=request.pair_key,
            based_on_revision_id=request.based_on_revision_id,
        )
        return self._marker_revision_dto(revision)

    def update_manual_marker(self, request: UpdateManualMarkerRequest) -> MarkerRevisionDTO:
        revision = self.marker_service.update_manual_marker(
            request.project_id, request.recording_id, request.analysis_source_id, request.video_sha256,
            marker_id=request.marker_id, marker_code=request.marker_code, frame_idx=request.frame_idx,
            note=request.note, pair_key=request.pair_key,
            based_on_revision_id=request.based_on_revision_id,
        )
        return self._marker_revision_dto(revision)

    def delete_manual_marker(self, request: DeleteManualMarkerRequest) -> MarkerRevisionDTO:
        revision = self.marker_service.delete_manual_marker(
            request.project_id, request.recording_id, request.analysis_source_id, request.video_sha256,
            marker_id=request.marker_id,
            based_on_revision_id=request.based_on_revision_id,
        )
        return self._marker_revision_dto(revision)

    def get_marker_rule_set(self, request: GetMarkerRuleSetRequest) -> GetMarkerRuleSetResponse:
        rule_set = self.marker_service.get_rules(request.project_id, request.design_revision_id)
        return GetMarkerRuleSetResponse(
            rule_set=self._marker_rule_set_dto(rule_set) if rule_set else None,
        )

    def save_marker_rule_set(self, request: SaveMarkerRuleSetRequest) -> MarkerRuleSetDTO:
        rule_set = self.marker_service.save_rules(
            request.project_id, request.design_revision_id,
            rules=tuple(item.model_dump(exclude={"api_version"}) for item in request.rules),
            ignore_codes=tuple(request.ignore_codes),
            based_on_rule_revision_id=request.based_on_rule_revision_id,
        )
        return self._marker_rule_set_dto(rule_set)

    def preview_epoch_segmentation(self, request: GetEpochSegmentationPreviewRequest) -> EpochSegmentationPreviewDTO:
        return self.epoch_v2_service.preview_epoch_sections_from_markers(request)

    def commit_epoch_segmentation(self, request: CommitEpochSegmentationRequest) -> EpochSegmentationReceiptDTO:
        return self.epoch_v2_service.commit_epoch_sections_from_markers(request)

    def set_epoch_section_review_status(self, request: SetEpochSectionReviewStatusRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.set_section_review_status(request)

    def restore_gps_epoch_section(self, request: RestoreGpsEpochSectionRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.restore_gps_section(request)

    def publish_epoch_review(self, request: PublishEpochReviewRequest) -> EpochSectionRevisionDTO:
        return self.epoch_v2_service.publish_epoch_review(request)

    @staticmethod
    def _marker_revision_dto(revision) -> MarkerRevisionDTO:
        return MarkerRevisionDTO.model_validate(revision.model_dump(mode="json"))

    @staticmethod
    def _marker_rule_set_dto(rule_set) -> MarkerRuleSetDTO:
        return MarkerRuleSetDTO.model_validate(rule_set.model_dump(mode="json"))

    @staticmethod
    def _marker_profile_from_payload(payload) -> MarkerProfile | None:
        if not payload:
            return None
        from headgaze_v01.conversion.marker_converter import MarkerProfile

        return MarkerProfile.model_validate(payload)
