from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional, Union
from headgaze_v01.application.data_service import DataService
from headgaze_v01.application.event_service import EventService
from headgaze_v01.events.registry import EventDetectorRegistry
from headgaze_v01.application.import_service import ImportService
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_DINOV2_CHECKPOINT,
    ASSET_KEY_SAM2_CHECKPOINT,
)
from headgaze_v01.application.preprocessing_service import PreprocessingService
from headgaze_v01.application.project_service import ProjectService
from headgaze_v01.application.qc_service import QCService
from headgaze_v01.application.source_file_inspection_service import SourceFileInspectionService
from headgaze_v01.application.sync_preview_service import SyncPreviewService
from headgaze_v01.application.relative_media_identity_service import RelativeMediaIdentityService
from headgaze_v01.application.video_sync_service import VideoSyncService
from headgaze_v01.application.gaze_transfer_service import GazeTransferService
from headgaze_v01.application.action_dataset_materializer import ActionDatasetMaterializer
from headgaze_v01.application.external_analysis_source_builder import ExternalAnalysisSourceBuilder
from headgaze_v01.application.analysis_source_service import AnalysisSourceService
from headgaze_v01.application.summary_recording_service import SummaryRecordingService
from headgaze_v01.application.recording_discovery_service import RecordingDiscoveryService
from headgaze_v01.application.recording_management_service import RecordingManagementService
from headgaze_v01.application.epoch_v2_service import EpochV2Service
from headgaze_v01.application.epoch_export_service import EpochExportService
from headgaze_v01.application.epoch_segmentation_service import EpochSegmentationService
from headgaze_v01.application.marker_service import MarkerService
from headgaze_v01.application.stream_binding_service import StreamBindingService
from headgaze_v01.application.stream_rule_service import StreamRuleService
from headgaze_v01.application.gps_geofence_service import GpsGeofenceService
from headgaze_v01.application.gps_track_service import GpsTrackService
from headgaze_v01.application.recording_resource_service import RecordingResourceService
from headgaze_v01.application.statistics_service import StatisticsService
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.frame_index_service import FrameIndexService
from headgaze_v01.application.aoi.initialization_service import AoiInitializationService
from headgaze_v01.application.aoi.localization_service import (
    AoiLocalizationService,
    DinoV2FeatureExtractor,
    OpenCVFrameReader,
    SlidingWindowProposalProvider,
)
from headgaze_v01.application.aoi.tracking_service import AoiTrackingService
from headgaze_v01.application.aoi.review_service import AoiReviewService
from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.correction_service import AoiCorrectionService
from headgaze_v01.application.aoi.correction_service import CorrectionRequestService
from headgaze_v01.application.aoi.mask_editor_service import MaskEditorService
from headgaze_v01.application.aoi.fixation import FixationAttributionService
from headgaze_v01.application.aoi.tracking_preflight_service import TrackingPreflightService
from headgaze_v01.application.aoi.trackers.registry import TrackerRegistry, TrackingRuntimeConfig
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.statistics_store import StatisticsStore

from headgaze_v01.api.facades.composite import CompositeFacade
from headgaze_v01.api.facades.photo_yolo import PhotoYoloFacade
from headgaze_v01.api.facades.projects import ProjectFacade
from headgaze_v01.api.facades.data import DataFacade
from headgaze_v01.api.facades.statistics import StatisticsFacade
from headgaze_v01.api.facades.preprocessing_events import PreprocessingEventsFacade
from headgaze_v01.api.facades.sync import SyncFacade
from headgaze_v01.api.facades.aoi import AoiFacade
from headgaze_v01.api.facades.aoi_library import AoiLibraryFacade
from headgaze_v01.api.facades.aoi_tracking import AoiTrackingFacade
from headgaze_v01.api.facades.review import ReviewFacade
from headgaze_v01.api.facades.sources import SourcesFacade
from headgaze_v01.api.facades.epochs import EpochFacade
from headgaze_v01.api.facades.paths import PathsFacade
from headgaze_v01.api.facades.mapping_versions import MappingVersionsFacade
from headgaze_v01.api.facades.review_workflow import ReviewWorkflowFacade
from headgaze_v01.api.facades.streams import StreamsFacade
from headgaze_v01.api.facades.composite import _SequentialFrameFetcher  # noqa: F401 (re-exported)


class HeadGazeEngine(
    CompositeFacade,
    PhotoYoloFacade,
    ProjectFacade,
    DataFacade,
    StatisticsFacade,
    PreprocessingEventsFacade,
    SyncFacade,
    AoiFacade,
    AoiLibraryFacade,
    AoiTrackingFacade,
    ReviewFacade,
    SourcesFacade,
    EpochFacade,
    PathsFacade,
    MappingVersionsFacade,
    ReviewWorkflowFacade,
    StreamsFacade,
):
    """
    Unified public Facade entry point for HeadGaze V01 Engine.
    Exposes project management, source inspection, atomic import execution,
    gaze batch data access, quality control, preprocessing, and event detection.
    """

    def __init__(
        self,
        workspace_root: Union[str, Path],
        *,
        model_asset_overrides: Optional[Mapping[str, str | Path]] = None,
        event_detector_registry: Optional[EventDetectorRegistry] = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.store = FilesystemStore(self.workspace_root)
        # Verified "model import" settings links (asset key -> local file).
        # Injected once at assembly; resolvers read them before environment
        # variables and the runtime never writes environment variables.
        self.model_asset_overrides = dict(model_asset_overrides or {})
        
        self.project_service = ProjectService(self.store)
        self.sync_preview_service = SyncPreviewService(self.store)
        self.relative_media_identity_service = RelativeMediaIdentityService(self.store)
        self.import_service = ImportService(
            self.store,
            scene_video_cache_seed=(
                self.sync_preview_service.seed_imported_scene_video_metadata
            ),
        )
        self.data_service = DataService(self.store)
        self.qc_service = QCService(self.store)
        self.event_service = EventService(
            self.store,
            detector_registry=event_detector_registry,
        )
        self.preprocessing_service = PreprocessingService(self.store)
        self.video_sync_service = VideoSyncService(
            self.store,
            preview_service=self.sync_preview_service,
        )
        self.gaze_transfer_service = GazeTransferService(
            self.store,
            sync_weight_overrides=self.model_asset_overrides,
        )
        self.action_dataset_materializer = ActionDatasetMaterializer(self.store)
        self.external_analysis_source_builder = ExternalAnalysisSourceBuilder(self.store)
        self.analysis_source_service = AnalysisSourceService(
            self.store, preview_service=self.sync_preview_service
        )
        # Unified per-recording resource inventory (recording-resources/v1).
        # Shares the engine-owned store/event/source catalog instances so a
        # snapshot build never re-probes vendor state independently.
        self.recording_resource_service = RecordingResourceService(
            self.store,
            event_service=self.event_service,
            analysis_source_service=self.analysis_source_service,
        )
        self.summary_recording_service = SummaryRecordingService(
            self.data_service,
            self.analysis_source_service,
            event_service=self.event_service,
        )
        self.recording_discovery_service = RecordingDiscoveryService()
        self.recording_management_service = RecordingManagementService(
            self.store,
            self.analysis_source_service,
        )
        self.epoch_v2_service = EpochV2Service(self.store)
        self.marker_service = MarkerService(self.store)
        self.stream_binding_service = StreamBindingService(
            self.store, self.marker_service, self.recording_resource_service
        )
        self.stream_rule_service = StreamRuleService(self.store, self.stream_binding_service)
        self.epoch_segmentation_service = EpochSegmentationService(
            self.store,
            marker_store=self.marker_service.store,
            epoch_store=self.epoch_v2_service._store,
            analysis_source_service=self.analysis_source_service,
        )
        self.epoch_v2_service.set_segmentation_service(self.epoch_segmentation_service)
        self.epoch_export_service = EpochExportService(self.store)
        self.gps_track_service = GpsTrackService(
            self.store,
            source_clock_provider=self.analysis_source_service.scene_to_source_clock,
        )
        self.gps_geofence_service = GpsGeofenceService(
            self.store,
            self.epoch_v2_service,
            self.gps_track_service,
            analysis_source_service=self.analysis_source_service,
        )
        self.statistics_service = StatisticsService(StatisticsStore(self.store))
        # Source resolution is shared by every post-Sync consumer.  Services
        # receive the same catalog instance so an external source can never
        # be silently replaced with the original scene descriptor.
        set_statistics_source = getattr(self.statistics_service, "set_analysis_source_service", None)
        if callable(set_statistics_source):
            set_statistics_source(self.analysis_source_service)
        self.source_file_inspection_service = SourceFileInspectionService()

        self._composite_aoi_service = None

        # AOI services
        self.aoi_library_service = AoiLibraryService(self.store)
        self.aoi_frame_index_service = FrameIndexService(self.store)
        self.aoi_initialization_service = AoiInitializationService(
            self.store,
            sam2_checkpoint=self.model_asset_overrides.get(ASSET_KEY_SAM2_CHECKPOINT),
        )
        # Fixation → AOI mapping (V3) loads its models lazily per run.
        self.fixation_attribution_service = FixationAttributionService(
            self.store,
            analysis_source_service=self.analysis_source_service,
            model_asset_overrides=self.model_asset_overrides,
        )
        # Runtime construction is lazy: DINOv2, OpenCV and SAM2 are not
        # imported/loaded during application startup.  The service is wired
        # here so the GUI reaches one formal backend path when matching starts.
        self.aoi_localization_service = AoiLocalizationService(
            frame_reader=OpenCVFrameReader(),
            feature_extractor=DinoV2FeatureExtractor(
                checkpoint=self.model_asset_overrides.get(ASSET_KEY_DINOV2_CHECKPOINT)
            ),
            proposal_provider=SlidingWindowProposalProvider(),
            segmenter=self.aoi_initialization_service.sam_adapter,
            anchor_writer=self.aoi_initialization_service.set_anchor,
        )
        self.aoi_tracker_registry = TrackerRegistry.from_runtime_config(
            TrackingRuntimeConfig.from_environment(overrides=self.model_asset_overrides)
        )
        self.aoi_tracking_preflight_service = TrackingPreflightService(
            store=self.store,
            library_service=self.aoi_library_service,
            initialization_service=self.aoi_initialization_service,
            frame_index_service=self.aoi_frame_index_service,
            capability_lookup=lambda tracker_id: self.aoi_tracker_registry.get(tracker_id).capabilities,
            analysis_source_service=self.analysis_source_service,
        )
        self.aoi_tracking_service = AoiTrackingService(
            self.store,
            self.aoi_frame_index_service,
            self.aoi_initialization_service,
            tracker_lookup=lambda tracker_id: self.aoi_tracker_registry.get(tracker_id),
            analysis_source_service=self.analysis_source_service,
        )
        self.mapping_version_service = MappingVersionService(self.store)
        self.aoi_review_service = AoiReviewService(self.store, self.mapping_version_service)
        self.aoi_correction_service = AoiCorrectionService(self.store, self.aoi_review_service)
        self.aoi_correction_request_service = CorrectionRequestService(
            self.store,
            self.mapping_version_service,
        )
        self.aoi_mask_editor_service = MaskEditorService(
            self.store,
            self.aoi_initialization_service.sam_adapter,
        )

    def update_model_asset_overrides(
        self, overrides: Optional[Mapping[str, str | Path]] = None
    ) -> None:
        """Hot-update verified checkpoint links across all engine runtimes."""
        cleaned = {
            str(key): str(val)
            for key, val in dict(overrides or {}).items()
            if str(key or "").strip() and str(val or "").strip()
        }
        self.model_asset_overrides = cleaned
        self.gaze_transfer_service.update_sync_weight_overrides(cleaned)
        self.fixation_attribution_service._model_asset_overrides = dict(cleaned)
        set_sam_ckpt = getattr(
            self.aoi_initialization_service.sam_adapter, "set_checkpoint_path", None
        )
        if callable(set_sam_ckpt):
            set_sam_ckpt(cleaned.get(ASSET_KEY_SAM2_CHECKPOINT))
        set_dino_paths = getattr(
            getattr(self.aoi_localization_service, "_feature_extractor", None),
            "set_runtime_paths",
            None,
        )
        if callable(set_dino_paths):
            set_dino_paths(checkpoint=cleaned.get(ASSET_KEY_DINOV2_CHECKPOINT))
        self.aoi_tracker_registry = TrackerRegistry.from_runtime_config(
            TrackingRuntimeConfig.from_environment(overrides=cleaned)
        )
        # Reconstruct composite AOI service lazily on next use so V3 & YOLO
        # registries pick up the latest overrides.
        self._composite_aoi_service = None

    def update_third_party_links(
        self, links: Optional[Mapping[str, str | Path]] = None
    ) -> None:
        """Hot-update third-party source directory overrides across the engine."""
        from headgaze_v01.application.asset_paths import set_third_party_link_overrides

        set_third_party_link_overrides(links)
        set_dino_paths = getattr(
            getattr(self.aoi_localization_service, "_feature_extractor", None),
            "set_runtime_paths",
            None,
        )
        if callable(set_dino_paths):
            set_dino_paths(
                checkpoint=self.model_asset_overrides.get(ASSET_KEY_DINOV2_CHECKPOINT)
            )
        self.aoi_tracker_registry = TrackerRegistry.from_runtime_config(
            TrackingRuntimeConfig.from_environment(overrides=self.model_asset_overrides)
        )
        self._composite_aoi_service = None



    @property
    def derived_run_store(self):
        return self.event_service.derived_store

    @property
    def filesystem_store(self):
        return self.store
