"""Sync preview, external video providers, alignment, frame maps, gaze transfer and overlay export."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional
from headgaze_v01.api.contracts import (
    ProgressEvent,
    GetSyncOverlayWindowRequest,
    GetSyncGazeTransferWindowRequest,
    GetSyncPreviewSettingsRequest,
    GetSyncPreviewSourceRequest,
    GetSyncVideoPairRequest,
    ListSyncPreviewRecordingChoicesRequest,
    ListSyncPreviewSourcesRequest,
    RunSyncAlignmentRequest,
    RunSyncGazeTransferRequest,
    SaveSyncPreviewSettingsRequest,
    SyncOverlayWindowResponse,
    SyncGazeTransferResultDTO,
    SyncGazeTransferWindowResponse,
    SyncAlignmentResultDTO,
    SyncPreviewSettingsDTO,
    SyncPreviewRecordingChoiceListResponse,
    SyncPreviewSourceDTO,
    SyncPreviewSourceListResponse,
    SyncVideoPairDTO,
)
from headgaze_v01.application.jobs import CancellationToken
from headgaze_v01.application.media_resolver import (
    ExternalVideoCandidateMatch,
    describe_external_video_candidates,
    iter_external_video_candidates,
    stems_from_provider,
)
from headgaze_v01.application.sync_frame_map import describe_frame_sync_map
from headgaze_v01.application.relative_media_identity_service import RelativeMediaIdentityResult
from headgaze_v01.application.video_sync_service import ConfirmedSyncArtifacts, VideoSyncService
from headgaze_v01.application.gaze_transfer_service import GazeTransferService
from headgaze_v01.application.external_video_link import ExternalVideoLinkService
from headgaze_v01.application.artifact_queries import (
    count_canonical_vendor_events,
    has_canonical_vendor_event_columns,
)
from headgaze_v01.application import sync_artifact_queries as _sync_artifacts


class SyncFacade:
    """Mixin for ``HeadGazeEngine``: Sync preview, external video providers, alignment, frame maps, gaze transfer and overlay export. Methods use the engine's ``self.<service>`` attributes."""

    # Sync Preview Facades
    def list_sync_preview_sources(
        self, request: ListSyncPreviewSourcesRequest
    ) -> SyncPreviewSourceListResponse:
        return self.sync_preview_service.list_sources(request)

    def list_sync_preview_recording_choices(
        self,
        request: ListSyncPreviewRecordingChoicesRequest,
    ) -> SyncPreviewRecordingChoiceListResponse:
        return self.sync_preview_service.list_recording_choices(request)

    def get_sync_preview_source(
        self, request: GetSyncPreviewSourceRequest
    ) -> SyncPreviewSourceDTO:
        return self.sync_preview_service.get_recording_source(
            project_id=request.project_id,
            recording_id=request.recording_id,
        )

    def get_sync_overlay_window(
        self, request: GetSyncOverlayWindowRequest
    ) -> SyncOverlayWindowResponse:
        return self.sync_preview_service.get_overlay_window(request)

    def get_sync_preview_settings(
        self, request: GetSyncPreviewSettingsRequest
    ) -> SyncPreviewSettingsDTO:
        return self.sync_preview_service.get_settings(request)

    def save_sync_preview_settings(
        self, request: SaveSyncPreviewSettingsRequest
    ) -> SyncPreviewSettingsDTO:
        return self.sync_preview_service.save_settings(request)

    def link_external_video(self, project_id: str, recording_id: str, video_path: str) -> str:
        """Use a hand-picked file as this recording's external video; returns its name."""
        return ExternalVideoLinkService(self.store).link(project_id, recording_id, video_path).file_name

    def unlink_external_video(self, project_id: str, recording_id: str) -> None:
        """Forget the hand-picked external video (refused while sync results use it)."""
        ExternalVideoLinkService(self.store).unlink(project_id, recording_id)

    def get_sync_video_pair(
        self, request: GetSyncVideoPairRequest
    ) -> SyncVideoPairDTO:
        """Resolve scene/action media without reading raw files in the GUI."""
        return self.video_sync_service.get_video_pair(request)

    def set_external_video_providers(
        self,
        stems_provider: Callable[[], tuple[str, ...]],
        label_provider: Callable[[], str],
    ) -> None:
        """Bind the live external-video stem and display-label providers.

        The stem provider feeds every discovery consumer (analysis source, sync
        preview, video sync, action dataset materializer, gaze transfer); the
        label provider titles the discovered video in the sync surfaces only.
        """
        self.analysis_source_service.external_video_stems_provider = stems_provider
        self.sync_preview_service.external_video_stems_provider = stems_provider
        self.video_sync_service.external_video_stems_provider = stems_provider
        self.action_dataset_materializer.external_video_stems_provider = stems_provider
        GazeTransferService.external_video_stems_provider = staticmethod(stems_provider)
        self.video_sync_service.external_video_label_provider = label_provider

    def export_canonical_overlay_video(
        self,
        source_video: Path,
        propagation_frames_path: Optional[Path],
        masks_path: Optional[Path],
        output_path: Path,
        *,
        mask_enabled: bool = True,
        expected_source_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        """Write an optional derived overlay video from canonical mapping masks."""
        from headgaze_v01.application.aoi.mapping_overlay_export import (
            export_canonical_overlay_video,
        )

        return export_canonical_overlay_video(
            source_video,
            propagation_frames_path,
            masks_path,
            output_path,
            mask_enabled=mask_enabled,
            expected_source_sha256=expected_source_sha256,
        )

    def describe_external_video_candidates(
        self,
        directory: Path,
        stems: tuple[str, ...] | None = None,
    ) -> tuple[ExternalVideoCandidateMatch, ...]:
        """Read-only dry-run discovery of external video candidates in ``directory``."""
        return describe_external_video_candidates(directory, stems)

    def verify_relative_media_identity(
        self,
        project_id: str,
        recording_id: str,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> RelativeMediaIdentityResult:
        """Verify copied source snapshots and declared original media links.

        This full-file pass is explicit and cancellable. Relative-link import
        itself continues to leave source identity pending without reading
        video payloads.
        """
        return self.relative_media_identity_service.verify_recording(
            project_id,
            recording_id,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def run_sync_alignment(
        self,
        request: RunSyncAlignmentRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> SyncAlignmentResultDTO:
        """Run the verified motion-DTW alignment in the backend worker boundary."""
        return self.video_sync_service.run_alignment(
            request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def describe_sync_frame_map(
        self, diagnostic_files: Any, output_dir: Any
    ) -> dict[str, Any]:
        """Return frame-map view fields for an alignment's declared CSV (loads it)."""
        return describe_frame_sync_map(diagnostic_files, output_dir)

    def has_external_video_candidate(
        self,
        recording_dir: Optional[Path],
        stems: Optional[tuple[str, ...]] = None,
    ) -> bool:
        """Return True when an external-video candidate exists under ``recording_dir``."""
        return bool(iter_external_video_candidates(recording_dir, stems))

    def has_canonical_vendor_event_columns(self, rec_path: Path) -> bool:
        """Return True when the canonical gaze table has vendor event columns (schema read)."""
        return has_canonical_vendor_event_columns(rec_path)

    def count_canonical_vendor_events(self, canonical_path: Path) -> int:
        """Return the vendor-native event group count of a canonical gaze table."""
        return count_canonical_vendor_events(canonical_path)

    def prepare_sync_alignment_confirmation(
        self,
        *,
        project_id: str,
        recording_id: str,
        action_time_per_scene_time: Any,
        action_time_at_scene_zero_sec: Any,
        output_dir: Optional[str],
        diagnostic_files: Any,
        frame_sync_map_error: Optional[str],
    ) -> ConfirmedSyncArtifacts:
        """Write the confirmed frame map into a new confirmed sync directory.

        Does not publish ``alignment_result.json``; see
        :meth:`write_sync_alignment_result`.
        """
        return self.video_sync_service.prepare_frame_sync_confirmation(
            project_id=project_id,
            recording_id=recording_id,
            action_time_per_scene_time=action_time_per_scene_time,
            action_time_at_scene_zero_sec=action_time_at_scene_zero_sec,
            output_dir=output_dir,
            diagnostic_files=diagnostic_files,
            frame_sync_map_error=frame_sync_map_error,
        )

    def write_sync_alignment_result(self, output_dir: str, payload: dict[str, Any]) -> None:
        """Publish ``alignment_result.json`` into a confirmed sync directory."""
        VideoSyncService.write_confirmed_alignment_result(output_dir, payload)

    def run_sync_gaze_transfer(
        self,
        request: RunSyncGazeTransferRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> SyncGazeTransferResultDTO:
        """Run local gaze transfer using an accepted temporal affine map."""
        return self.gaze_transfer_service.run(
            request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def get_sync_gaze_transfer_window(
        self, request: GetSyncGazeTransferWindowRequest
    ) -> SyncGazeTransferWindowResponse:
        """Read only derived action-frame gaze samples for the external pane."""
        return self.gaze_transfer_service.get_window(request)

    def materialize_action_dataset(
        self,
        project_id: str,
        recording_id: str,
        transfer_run_id: str | None = None,
        operator: str = "user",
    ) -> dict[str, Any]:
        """Convert sync output into a complete, standalone view dataset package."""
        return self.action_dataset_materializer.materialize(
            project_id=project_id,
            recording_id=recording_id,
            transfer_run_id=transfer_run_id,
            operator=operator,
        )

    # Saved sync artifact queries (derived/ reads; plain data out)
    def has_sync_preview_external_candidate(self, recording_dir: Optional[Path]) -> bool:
        """Return True when an external-video candidate exists, using the live sync preview stem provider."""
        stems = stems_from_provider(
            getattr(self.sync_preview_service, "external_video_stems_provider", None)
        )
        return self.has_external_video_candidate(recording_dir, stems)

    def recordings_signature(
        self,
        recs_dir: Path,
        on_error: Optional[Callable[[OSError], None]] = None,
    ) -> tuple[object, ...]:
        """Return the recordings-folder cache signature (empty tuple on scan failure)."""
        return _sync_artifacts.recordings_signature(recs_dir, on_error=on_error)

    def has_project_sync_mapping(
        self,
        project_id: str,
        recording_id: str,
        canonical_root: Optional[Path],
    ) -> bool:
        """Return True when a saved sync mapping marker exists for a recording."""
        return _sync_artifacts.has_project_sync_mapping(
            self.store, project_id, recording_id, canonical_root
        )

    def has_event_directory_marker(self, rec_path: Path) -> bool:
        """Return True when derived event run folders exist for a recording."""
        return _sync_artifacts.has_event_directory_marker(rec_path)

    def aoi_mapping_marker(self, rec_dir: Path, *, include_masks: bool) -> bool:
        """Return True when AOI mapping artifacts exist for a recording."""
        return _sync_artifacts.aoi_mapping_marker(rec_dir, include_masks=include_masks)

    def sync_mapping_marker(self, rec_dir: Path) -> bool:
        """Return True when a motion-DTW alignment or gaze transfer exists for a recording."""
        return _sync_artifacts.sync_mapping_marker(rec_dir)

    def has_ready_analysis_source(self, rec_dir: Path) -> bool:
        """Return True when a READY analysis source folder exists for a recording."""
        return _sync_artifacts.has_ready_analysis_source(rec_dir)

    def legacy_recording_directories(self, recs_dir: Path) -> list[Path]:
        """List candidate recording folders under a project's recordings directory."""
        return _sync_artifacts.legacy_recording_directories(recs_dir)

    def manifest_display_label(self, rec_dir: Path, rec_id: str) -> str:
        """Return the display label stored in a recording manifest (or the id)."""
        return _sync_artifacts.manifest_display_label(rec_dir, rec_id)

    def has_scene_video_file(self, rec_dir: Path) -> bool:
        """Return True when a scene video file exists for a recording."""
        return _sync_artifacts.has_scene_video_file(rec_dir)

    def canonical_gaze_table_path(self, recording_path: Path) -> Optional[Path]:
        """Return the canonical gaze table path of a recording, if present."""
        return _sync_artifacts.canonical_gaze_table_path(recording_path)

    def load_saved_alignment(
        self,
        project_id: str,
        recording_id: str,
        rec_dir: Path,
        canonical_root: Optional[Path],
    ) -> Optional[tuple[Path, dict[str, Any]]]:
        """Return the saved alignment artifact path and its parsed JSON, or None."""
        return _sync_artifacts.find_saved_alignment(
            self.store, project_id, recording_id, rec_dir, canonical_root
        )

    def load_saved_gaze_transfer(
        self,
        project_id: str,
        recording_id: str,
        rec_dir: Path,
        canonical_root: Optional[Path],
    ) -> Optional[dict[str, Any]]:
        """Return the newest completed saved gaze transfer as plain field values, or None."""
        return _sync_artifacts.load_saved_gaze_transfer(
            self.store, project_id, recording_id, rec_dir, canonical_root
        )

    def has_completed_sync_gaze_transfer(
        self,
        project_id: str,
        recording_id: str,
        rec_dir: Path,
        canonical_root: Optional[Path],
    ) -> bool:
        """Return True when a completed sync gaze transfer or READY external source exists."""
        return _sync_artifacts.has_completed_sync_gaze_transfer(
            self.store, project_id, recording_id, rec_dir, canonical_root
        )
