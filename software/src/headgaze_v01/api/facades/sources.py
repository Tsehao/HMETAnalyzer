"""Analysis source catalog/selection, summary recordings, discovery, deletion and trash."""
from __future__ import annotations

from typing import Any
from headgaze_v01.api.contracts import (
    AnalysisSourceDTO,
    AnalysisSourceListResponse,
    AnalysisSourceSelectionDTO,
    ListSummaryRecordingsRequest,
    SummaryRecordingListResponse,
    DiscoverImportRecordingsRequest,
    DiscoverImportRecordingsResponse,
    GetRecordingDeletionPreviewRequest,
    RecordingDeletionPreviewDTO,
    GetAnalysisSourceArtifactInventoryRequest,
    AnalysisSourceArtifactInventoryDTO,
    DeleteAnalysisSourceArtifactsRequest,
    DeleteAnalysisSourcesRequest,
    RecordingDeletionReceiptDTO,
    DeleteRecordingRequest,
    EmptyProjectTrashRequest,
    ListProjectTrashRequest,
    ProjectTrashResponse,
    RestoreRecordingRequest,
    GetAnalysisSourceRequest,
    ListAnalysisSourcesRequest,
    ResolveAnalysisSourceRequest,
    SetActiveAnalysisSourceRequest,
    BuildExternalAnalysisSourceRequest,
)
from headgaze_v01.application.external_analysis_source_builder import (
    ExternalAnalysisSourceDescriptor,
)


class SourcesFacade:
    """Mixin for ``HeadGazeEngine``: Analysis source catalog/selection, summary recordings, discovery, deletion and trash. Methods use the engine's ``self.<service>`` attributes."""

    # Post-Sync analysis source catalog and selection
    def list_analysis_sources(
        self, request: ListAnalysisSourcesRequest
    ) -> AnalysisSourceListResponse:
        return self.analysis_source_service.list_sources(request)

    def get_analysis_source(self, request: GetAnalysisSourceRequest) -> AnalysisSourceDTO:
        return self.analysis_source_service.get_source(request)

    def resolve_analysis_source(
        self, request: ResolveAnalysisSourceRequest
    ) -> AnalysisSourceDTO:
        return self.analysis_source_service.resolve_source(request)

    def set_active_analysis_source(
        self, request: SetActiveAnalysisSourceRequest
    ) -> AnalysisSourceSelectionDTO:
        return self.analysis_source_service.set_active_source(request)

    # Summary recording read model, discovery, and management
    def list_summary_recordings(
        self, request: ListSummaryRecordingsRequest
    ) -> SummaryRecordingListResponse:
        return self.summary_recording_service.list_recordings(request)

    def discover_import_recordings(
        self, request: DiscoverImportRecordingsRequest
    ) -> DiscoverImportRecordingsResponse:
        return self.recording_discovery_service.discover(request)

    def get_recording_deletion_preview(
        self, request: GetRecordingDeletionPreviewRequest
    ) -> RecordingDeletionPreviewDTO:
        return self.recording_management_service.get_deletion_preview(request)

    def get_analysis_source_artifact_inventory(
        self, request: GetAnalysisSourceArtifactInventoryRequest
    ) -> AnalysisSourceArtifactInventoryDTO:
        return self.recording_management_service.get_source_artifact_inventory(request)

    def delete_analysis_source_artifacts(
        self, request: DeleteAnalysisSourceArtifactsRequest
    ) -> RecordingDeletionReceiptDTO:
        return self.recording_management_service.delete_source_artifacts(request)

    def delete_analysis_sources(
        self, request: DeleteAnalysisSourcesRequest
    ) -> RecordingDeletionReceiptDTO:
        return self.recording_management_service.delete_analysis_sources(request)

    def delete_recording(
        self, request: DeleteRecordingRequest
    ) -> RecordingDeletionReceiptDTO:
        return self.recording_management_service.delete_recording(request)

    def empty_project_trash(
        self, request: EmptyProjectTrashRequest
    ) -> RecordingDeletionReceiptDTO:
        return self.recording_management_service.empty_project_trash(request)

    def list_project_trash(
        self, request: ListProjectTrashRequest
    ) -> ProjectTrashResponse:
        return self.recording_management_service.list_project_trash(request)

    def restore_recording(
        self, request: RestoreRecordingRequest
    ) -> RecordingDeletionReceiptDTO:
        return self.recording_management_service.restore_recording(request)

    def build_external_analysis_source(
        self,
        request: BuildExternalAnalysisSourceRequest,
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        """Publish one complete immutable Sync-derived analysis source.

        The request contains every pinned input used by the builder.  This
        method intentionally does not infer a latest transfer/event run and
        does not route through the legacy ``action_external`` view materializer.
        """
        descriptor = ExternalAnalysisSourceDescriptor(
            project_id=request.project_id,
            recording_id=request.recording_id,
            parent_source_id=request.parent_source_id,
            alignment_id=request.alignment_id,
            transfer_run_id=request.transfer_run_id,
            event_run_id=request.event_run_id,
            event_source_kind=request.event_source_kind,
            event_source_id=request.event_source_id,
            action_video_path=request.action_video_path,
            action_video_sha256=request.action_video_sha256,
            transfer_output_dir=request.transfer_output_dir,
            alignment_snapshot_path=request.alignment_snapshot_path,
            action_pts_frame_map_path=request.action_pts_frame_map_path,
            action_width_px=request.action_width_px,
            action_height_px=request.action_height_px,
            action_fps=request.action_fps,
            action_frame_index_base=request.action_frame_index_base,
        )
        return self.external_analysis_source_builder.build(
            descriptor,
            operator=getattr(request, "operator", "user") or "user",
            progress_callback=progress_callback,
        )

    # Analysis source row reads (delegate to AnalysisSourceService)
    def gaze_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        """Return the gaze rows transferred onto an analysis source."""
        return self.analysis_source_service.gaze_transfer_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=start_frame_index,
            frame_count=frame_count,
        )

    def fixation_transfer_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        """Return the fixation rows transferred onto an analysis source."""
        return self.analysis_source_service.fixation_transfer_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=start_frame_index,
            frame_count=frame_count,
        )

    def gaze_transfer_display_rows(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        start_frame_index: int | None = None,
        frame_count: int | None = None,
    ):
        """Return the display-only gaze rows transferred onto an analysis source."""
        return self.analysis_source_service.gaze_transfer_display_rows(
            project_id,
            recording_id,
            source_id,
            start_frame_index=start_frame_index,
            frame_count=frame_count,
        )

    def event_time_projection_rows(self, project_id: str, recording_id: str, source_id: str):
        """Return the event time-projection rows for an analysis source."""
        return self.analysis_source_service.event_time_projection_rows(
            project_id, recording_id, source_id
        )
