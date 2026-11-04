from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional, Union
import numpy as np
import pyarrow as pa

from headgaze_v01.api.contracts import (
    ImportStoragePreflightRequest,
    ImportStoragePreflightResponse,
    CreateProjectRequest,
    DetectorListResponse,
    EventArtifactAvailability,
    EventDetectionJobSummary,
    EventExportReceipt,
    EventRunDetail,
    EventRunDiagnosticsResponse,
    EventRunListResponse,
    EventRunQASummary,
    EventTimelineWindowResponse,
    ExportEventArtifactsRequest,
    GazeBatchRequest,
    GazeBatchResponse,
    GazePageResponse,
    GazeWindowPageResponse,
    GazeSchemaSummaryDTO,
    GetEventArtifactAvailabilityRequest,
    GetEventRunQASummaryRequest,
    GetEventRunRequest,
    GetEventTimelineWindowRequest,
    GetGazePageRequest,
    GetGazeWindowPageRequest,
    GetGazeSchemaRequest,
    GetGpsTrackRequest,
    GpsTrackResponse,
    GetImportReportRequest,
    GetProjectRequest,
    GetRecordingRequest,
    ImportReport,
    InputValidationReport,
    InspectSourceRequest,
    JobSummary,
    ListDetectorsRequest,
    ListEventRunDiagnosticsRequest,
    ListEventRunsRequest,
    ListProjectsRequest,
    MoveProjectReceipt,
    MoveProjectRequest,
    ListRecordingsRequest,
    PreprocessingJobSummary,
    ProgressEvent,
    QuickInspectSourceFilesRequest,
    QuickSourceFileInspection,
    ProjectListResponse,
    ProjectSummary,
    RecordingDetail,
    RecordingListResponse,
    SourceInspection,
    StartDetectionRequest,
    StartImportRequest,
    StartPreprocessingRequest,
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
    GetAnalysisSourceRequest,
    ListAnalysisSourcesRequest,
    ResolveAnalysisSourceRequest,
    SetActiveAnalysisSourceRequest,
    BuildExternalAnalysisSourceRequest,
    DeleteEpochSectionRequest,
    EpochExportResultDTO,
    ExportEpochSectionsRequest,
    FinalizeEpochSectionsRequest,
    GetEpochDesignRequest,
    GetEpochSectionRevisionRequest,
    ProjectEpochDesignDTO,
    ReopenEpochSectionsRequest,
    ResolveEpochConditionRequest,
    SaveEpochDesignRequest,
    SaveEpochSectionRequest,
    EpochConditionDTO,
    EpochSectionRevisionDTO,
    AddManualMarkerRequest,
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
    SaveAnalysisDatasetRecipeRequest,
    ValidateAnalysisDatasetRecipeRequest,
    MaterializeAnalysisDatasetRequest,
    GetAnalysisDatasetSummaryRequest,
    GetAnalysisDatasetReadinessRequest,
    GetAnalysisDatasetRecipeRequest,
    ListAnalysisDatasetRecipesRequest,
    ListAnalysisDatasetSummariesRequest,
    GetAnalysisDatasetExportReceiptRequest,
    ListAnalysisDatasetExportReceiptsRequest,
    GetAnalysisDatasetPreviewRequest,
    ExportAnalysisDatasetRequest,
    ValidateRecordingRequest,
    ValidationReport,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.data_service import DataService
from headgaze_v01.application.event_service import EventService
from headgaze_v01.application.import_service import ImportService
from headgaze_v01.application.jobs import CancellationToken
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_DINOV2_CHECKPOINT,
    ASSET_KEY_SAM2_CHECKPOINT,
)
from headgaze_v01.application.preprocessing_service import PreprocessingService
from headgaze_v01.application.project_service import ProjectService
from headgaze_v01.application.qc_service import QCService
from headgaze_v01.application.source_file_inspection_service import SourceFileInspectionService
from headgaze_v01.application.sync_preview_service import SyncPreviewService
from headgaze_v01.application.relative_media_identity_service import (
    RelativeMediaIdentityResult,
    RelativeMediaIdentityService,
)
from headgaze_v01.application.video_sync_service import VideoSyncService
from headgaze_v01.application.gaze_transfer_service import GazeTransferService
from headgaze_v01.application.action_dataset_materializer import ActionDatasetMaterializer
from headgaze_v01.application.external_analysis_source_builder import (
    ExternalAnalysisSourceBuilder,
    ExternalAnalysisSourceDescriptor,
)
from headgaze_v01.application.analysis_source_service import AnalysisSourceService
from headgaze_v01.application.summary_recording_service import SummaryRecordingService
from headgaze_v01.application.recording_discovery_service import RecordingDiscoveryService
from headgaze_v01.application.recording_management_service import RecordingManagementService
from headgaze_v01.application.epoch_v2_service import EpochV2Service
from headgaze_v01.application.epoch_export_service import EpochExportService
from headgaze_v01.application.epoch_segmentation_service import EpochSegmentationService
from headgaze_v01.application.marker_service import MarkerService
from headgaze_v01.application.gps_track_service import GpsTrackService
from headgaze_v01.application.recording_resource_service import RecordingResourceService
from headgaze_v01.application.statistics_service import StatisticsService
from headgaze_v01.application.statistics_models import (
    RecipeValidationView,
    StatisticsComputationSpec,
    StatisticsDataset,
    StatisticsDatasetPreviewPage,
    StatisticsDatasetSummary,
    StatisticsDatasetExportOptions,
    StatisticsDatasetExportReceipt,
    StatisticsDatasetRecipe,
    StatisticsResultBundle,
)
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
from headgaze_v01.application.aoi.fixation import (
    FixationAttributionService,
    WeightedMappingV3Config,
)
from headgaze_v01.application.aoi.tracking_preflight_service import TrackingPreflightService
from headgaze_v01.application.aoi.trackers.registry import TrackerRegistry, TrackingRuntimeConfig
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.statistics_store import StatisticsStore

# Forward gaps up to this many frames are crossed by decoding (grab) instead of seeking.
_COMPOSITE_FETCH_MAX_GRAB_GAP = 150
_COMPOSITE_FALLBACK_FRAME_SHAPE = (1080, 1920, 3)


class _SequentialFrameFetcher:
    """Serve video frames by index for the semantic strategy with cheap forward reads.

    ``CAP_PROP_POS_FRAMES`` re-decodes from the previous keyframe on every call,
    which is very slow on long-GOP video. Forward gaps of at most
    ``max_grab_gap`` frames are therefore crossed with ``grab()``; backward jumps
    and larger gaps seek. An unreadable frame yields a black placeholder so one
    bad frame does not abort the whole run.
    """

    def __init__(
        self,
        video_path_resolver: Callable[[], str],
        *,
        max_grab_gap: int = _COMPOSITE_FETCH_MAX_GRAB_GAP,
    ) -> None:
        self._resolve_video_path = video_path_resolver
        self._max_grab_gap = int(max_grab_gap)
        self._cap: Any | None = None
        # Index the next read() returns; None after a failed read, which forces a seek.
        self._next: int | None = 0

    def __call__(self, frame_index: int) -> Any:
        import cv2

        target = int(frame_index)
        if self._cap is None:
            self._cap = cv2.VideoCapture(self._resolve_video_path())
            self._next = 0
        cap = self._cap
        nxt = self._next

        if nxt is None or target < nxt or target - nxt > self._max_grab_gap:
            cap.set(cv2.CAP_PROP_POS_FRAMES, target)
            nxt = target
        grabbed = True
        for _ in range(target - nxt):
            if not cap.grab():
                grabbed = False
                break
        ok, frame = cap.read() if grabbed else (False, None)

        self._next = target + 1 if ok else None
        if not ok or frame is None:
            return np.zeros(_COMPOSITE_FALLBACK_FRAME_SHAPE, dtype=np.uint8)
        return frame

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
            self._next = 0


class HeadGazeEngine:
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
        self.event_service = EventService(self.store)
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
        )
        self.recording_discovery_service = RecordingDiscoveryService()
        self.recording_management_service = RecordingManagementService(
            self.store,
            self.analysis_source_service,
        )
        self.epoch_v2_service = EpochV2Service(self.store)
        self.marker_service = MarkerService(self.store)
        self.epoch_segmentation_service = EpochSegmentationService(
            self.store,
            marker_store=self.marker_service.store,
            epoch_store=self.epoch_v2_service._store,
            analysis_source_service=self.analysis_source_service,
        )
        self.epoch_v2_service.set_segmentation_service(self.epoch_segmentation_service)
        self.epoch_export_service = EpochExportService(self.store)
        self.gps_track_service = GpsTrackService(self.store)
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
            tracker_lookup=self.aoi_tracker_registry.get,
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



    @property
    def derived_run_store(self):
        return self.event_service.derived_store

    @property
    def filesystem_store(self):
        return self.store

    def prepare_weighted_fixation_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: WeightedMappingV3Config | dict[str, Any] | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ):
        """Read-only V3 input preparation for Page6's asynchronous preflight."""
        return self.fixation_attribution_service.prepare_weighted_mapping_v3(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            config=config,
            event_run_id=event_run_id,
            aoi_ids=aoi_ids,
            fixation_ids=fixation_ids,
            frame_range=frame_range,
        )

    # ------------------------------------------------------------------
    # Composite AOI Mapping (Step 06)
    # ------------------------------------------------------------------

    @property
    def composite_aoi_service(self):
        """Lazily instantiate CompositeAoiMappingService."""
        if self._composite_aoi_service is None:
            from headgaze_v01.application.aoi.composite.service import CompositeAoiMappingService
            from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry
            from headgaze_v01.application.aoi.fixation.weighted_service_v3 import (
                WeightedMappingV3ModelAssetResolver,
                WeightedMappingV3Service,
            )
            self._composite_aoi_service = CompositeAoiMappingService(
                store=self.store,
                library_service=self.aoi_library_service,
                v3_service=WeightedMappingV3Service(
                    store=self.store,
                    analysis_source_service=self.analysis_source_service,
                    aoi_library_service=self.aoi_library_service,
                    model_asset_resolver=WeightedMappingV3ModelAssetResolver(
                        overrides=self.model_asset_overrides
                    ),
                ),
                model_registry=PretrainedYoloModelRegistry(),
            )
        return self._composite_aoi_service

    @staticmethod
    def _coerce_composite_config(config: Any | None):
        """Accept a backend model, DTO view or plain dict as composite config."""
        from headgaze_v01.application.aoi.composite.contracts import CompositeMappingConfig

        if config is None or isinstance(config, CompositeMappingConfig):
            return config
        if hasattr(config, "to_backend_config"):
            config = config.to_backend_config()
        if isinstance(config, Mapping):
            return CompositeMappingConfig.model_validate(dict(config))
        return config

    def prepare_composite_aoi_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
    ):
        """Prepare composite AOI mapping execution plan and validate preconditions."""
        # The planner derives the enabled binding scope from the AOI library
        # itself; ``aoi_ids`` mirrors that scope (kept for API compatibility)
        # and ``frame_range`` has no composite equivalent — fixation targeting
        # goes through ``target_fixation_ids``.
        _ = aoi_ids, frame_range
        source_dto = self._resolve_source_quietly(project_id, recording_id, analysis_source_id)
        _plan, preflight = self.composite_aoi_service.prepare(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind or self._source_kind(source_dto),
            config=self._coerce_composite_config(config),
            event_run_id=event_run_id,
            target_fixation_ids=tuple(str(v) for v in fixation_ids) if fixation_ids else (),
            source_video_sha256=self._source_video_sha256(source_dto),
        )
        return preflight

    def _resolve_source_quietly(
        self, project_id: str, recording_id: str, analysis_source_id: str
    ) -> Any | None:
        try:
            return self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
        except Exception:
            return None

    @staticmethod
    def _source_kind(source_dto: Any | None) -> str:
        return str(getattr(source_dto, "kind", "") or "original_scene")

    @staticmethod
    def _source_video_sha256(source_dto: Any | None) -> str | None:
        """Video identity used to keep frame AOIs valid across rebuilt synced sources."""
        if source_dto is None or str(getattr(source_dto, "kind", "")) != "synced_external":
            return None
        value = str(getattr(source_dto, "video_sha256", "") or "").strip().lower()
        return value or None

    def _make_composite_frame_fetcher(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> _SequentialFrameFetcher:
        """Serve real BGR video frames for the pretrained-YOLO strategy.

        Without a fetcher the semantic strategy would feed black placeholder
        frames to the detector; the source video is resolved lazily so the
        run still fails fast when the source cannot be opened.
        """

        def resolve_video_path() -> str:
            dto = self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            video_path = str(getattr(dto, "video_path", "") or "").strip()
            if not video_path:
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    f"Analysis source '{analysis_source_id}' has no scene video for the semantic strategy.",
                    recoverable=True,
                )
            return video_path

        return _SequentialFrameFetcher(resolve_video_path)

    def _semantic_detection_cache_for(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        source_dto: Any | None,
    ) -> tuple[Path, str] | None:
        """Per-source detection cache location plus the scene video identity; None disables caching."""
        video_path = str(getattr(source_dto, "video_path", "") or "").strip() if source_dto is not None else ""
        if not video_path:
            return None
        try:
            stat = os.stat(video_path)
            video_identity = f"{video_path}|{stat.st_size}|{stat.st_mtime_ns}"
            rec_dir = self.store.recording_path(project_id, recording_id)
        except Exception:
            return None
        safe_source = re.sub(r"[^A-Za-z0-9_.-]", "_", str(analysis_source_id)) or "source"
        cache_path = rec_dir / "derived" / "aoi" / "_semantic_detection_cache" / f"{safe_source}.json"
        return cache_path, video_identity

    def count_composite_mapping_fixations(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        event_run_id: str | None = None,
    ) -> int:
        """Count the fixations a composite AOI mapping run would process."""
        inputs = self.composite_aoi_service._input_loader.load_composite_inputs(
            project_id,
            recording_id,
            analysis_source_id=analysis_source_id,
            event_run_id=event_run_id,
        )
        return len(inputs.fixations)

    def run_composite_aoi_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str | None = None,
        config: Any | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancellation: Any | None = None,
        event_run_id: str | None = None,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        fixation_ids: tuple[str | int, ...] | list[str | int] | None = None,
        frame_range: tuple[int, int] | None = None,
        prepared_scope: Any | None = None,
    ):
        """Run the composite AOI mapping pipeline across enabled strategies."""
        # A fresh ``prepare`` re-validates the library hash, so a replayed
        # ``prepared_scope`` is never trusted for execution.
        _ = prepared_scope, aoi_ids, frame_range
        resolved_source = self._resolve_source_quietly(project_id, recording_id, analysis_source_id)
        plan, preflight = self.composite_aoi_service.prepare(
            project_id=project_id,
            recording_id=recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind or self._source_kind(resolved_source),
            config=self._coerce_composite_config(config),
            event_run_id=event_run_id,
            target_fixation_ids=tuple(str(v) for v in fixation_ids) if fixation_ids else (),
            source_video_sha256=self._source_video_sha256(resolved_source),
        )
        if not preflight.can_run:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Composite mapping preflight failed: "
                + ("; ".join(preflight.blocking_errors) or "no enabled AOI bindings"),
            )
        image_size: Any | None = None
        source_dto: Any | None = None
        try:
            source_dto = self.analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            w = int(getattr(source_dto, "width_px", 0) or 0)
            h = int(getattr(source_dto, "height_px", 0) or 0)
            if w > 0 and h > 0:
                image_size = (w, h)
        except Exception:
            image_size = None
        frame_fetcher = self._make_composite_frame_fetcher(
            project_id, recording_id, analysis_source_id
        )
        try:
            return self.composite_aoi_service.run(
                plan,
                cancellation=cancellation,
                progress=progress_callback,
                frame_fetcher=frame_fetcher,
                image_size=image_size,
                detection_cache=self._semantic_detection_cache_for(
                    project_id, recording_id, analysis_source_id, source_dto
                ),
            )
        finally:
            frame_fetcher.close()

    def save_semantic_aoi(
        self,
        project_id: str,
        *,
        name: str,
        target_classes: Sequence[str],
        color_hex: str = "#3B82F6",
        aoi_id: str | None = None,
        description: str = "",
        parent_aoi_id: str | None = None,
        enabled: bool = True,
        model_asset_id: str = "bdd100k_yolo26s_det",
        minimum_confidence: float = 0.25,
        top_k: int = 3,
        iou_threshold: float = 0.45,
        prompt_text: str | None = None,
        custom_model_ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        scope_mode: str = "all_recordings",
        recording_ids: Sequence[str] | None = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
    ):
        """Save or update a semantic AOI definition in the AOI Library."""
        from headgaze_v01.application.aoi.models import AoiScopeMode
        scope = AoiScopeMode(scope_mode) if isinstance(scope_mode, str) else scope_mode
        # The library service stores the canonical key plus the raw class
        # list; runtime-only tuning fields (top_k / iou_threshold /
        # prompt_text / custom_model_ref / metadata / minimum_confidence)
        # have no persisted counterpart in the binding schema.
        target_classes_tuple = tuple(target_classes)
        canonical_semantic_key = (
            target_classes_tuple[0] if target_classes_tuple else name.strip().lower()
        )
        return self.aoi_library_service.save_semantic_aoi(
            project_id=project_id,
            name=name,
            canonical_semantic_key=canonical_semantic_key,
            raw_class_names=target_classes_tuple,
            color_hex=color_hex,
            aoi_id=aoi_id,
            description=description,
            parent_aoi_id=parent_aoi_id,
            enabled=enabled,
            model_asset_id=model_asset_id,
            scope_mode=scope,
            recording_ids=recording_ids,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
        )

    def list_pretrained_yolo_models(self) -> list[dict[str, Any]]:
        """List registered pretrained YOLO models and their local availability."""
        from headgaze_v01.application.aoi.composite.model_registry import PretrainedYoloModelRegistry
        registry = getattr(self.composite_aoi_service, "model_registry", None) or PretrainedYoloModelRegistry()
        models = registry.list_models()
        results = []
        for m in models:
            resolved = registry.resolve(m.model_asset_id)
            results.append({
                "model_asset_id": m.model_asset_id,
                "display_name": m.display_name,
                "architecture": m.architecture,
                "dataset": m.dataset,
                "task": m.task,
                "classes": m.classes,
                "is_available": resolved.is_available,
                "local_path": str(resolved.local_path) if resolved.local_path else None,
                "description": m.description,
            })
        return results

    # ------------------------------------------------------------------
    # Recording resource snapshot / mapping readiness
    # ------------------------------------------------------------------

    def get_mapping_readiness(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: tuple[str, ...] | list[str] | None = None,
        required_reference_paths: tuple[str, ...] | list[str] | None = None,
    ):
        """Return the light mapping-readiness verdict (file existence only)."""

        return self.recording_resource_service.get_mapping_readiness(
            project_id,
            recording_id,
            aoi_ids=tuple(aoi_ids) if aoi_ids else (),
            required_reference_paths=(
                tuple(required_reference_paths) if required_reference_paths else ()
            ),
        )

    # Project Management
    def create_project(self, request: CreateProjectRequest) -> ProjectSummary:
        return self.project_service.create_project(request)

    def project_name_exists(self, name: str) -> bool:
        return self.project_service.project_name_exists(name)

    def get_project(self, request: GetProjectRequest) -> ProjectSummary:
        return self.project_service.get_project(request)

    def list_projects(self, request: Optional[ListProjectsRequest] = None) -> ProjectListResponse:
        req = request or ListProjectsRequest(limit=50, offset=0)
        return self.project_service.list_projects(req)

    def set_active_recording(self, project_id: str, recording_id: str) -> None:
        self.project_service.set_active_recording(project_id, recording_id)

    def update_project(
        self, project_id: str, name: Optional[str] = None, description: Optional[str] = None
    ) -> ProjectSummary:
        return self.project_service.update_project(project_id, name=name, description=description)

    def move_project(self, request: MoveProjectRequest) -> MoveProjectReceipt:
        return self.project_service.move_project(request)

    def delete_project(self, project_id: str) -> None:
        self.project_service.delete_project(project_id)

    # Source Inspection & Import
    def inspect_source(self, request: InspectSourceRequest) -> SourceInspection:
        return self.import_service.inspect_source(request)

    def preflight_import_storage(
        self, request: ImportStoragePreflightRequest
    ) -> ImportStoragePreflightResponse:
        return self.import_service.preflight_storage(request)

    def quick_inspect_source_files(
        self, request: QuickInspectSourceFilesRequest
    ) -> QuickSourceFileInspection:
        return self.source_file_inspection_service.quick_inspect(request)

    def start_import(
        self,
        request: StartImportRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> JobSummary:
        return self.import_service.execute_import_job(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    # Data Access
    def get_gaze_page(self, request: GetGazePageRequest) -> GazePageResponse:
        return self.data_service.get_gaze_page(request)

    def get_gaze_window_page(
        self, request: GetGazeWindowPageRequest
    ) -> GazeWindowPageResponse:
        return self.data_service.get_gaze_window_page(request)

    def iter_gaze_batches(
        self,
        project_id: str,
        recording_id: str,
        columns: Optional[list[str]] = None,
        batch_size: int = 10000,
    ) -> Iterator[pa.RecordBatch]:
        return self.data_service.iter_gaze_batches(
            project_id=project_id,
            recording_id=recording_id,
            columns=columns,
            batch_size=batch_size,
        )

    def get_recording_detail(self, request: GetRecordingRequest) -> RecordingDetail:
        return self.data_service.get_recording_detail(request)

    def list_recordings(self, request: ListRecordingsRequest) -> RecordingListResponse:
        return self.data_service.list_recordings(request)

    # Quality Control
    # Preprocessing
    def start_preprocessing(
        self,
        request: StartPreprocessingRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> PreprocessingJobSummary:
        return self.preprocessing_service.start_preprocessing(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    # Event Detection
    def list_event_detectors(self, request: Optional[ListDetectorsRequest] = None) -> DetectorListResponse:
        return self.event_service.list_detectors(request)

    def validate_event_request(self, request: StartDetectionRequest) -> InputValidationReport:
        return self.event_service.validate_request(request)

    def start_event_detection(
        self,
        request: StartDetectionRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> EventDetectionJobSummary:
        return self.event_service.start_detection(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )

    def list_event_runs(self, request: ListEventRunsRequest) -> EventRunListResponse:
        return self.event_service.list_runs(request)

    def get_event_run(self, request: GetEventRunRequest) -> EventRunDetail:
        return self.event_service.get_run(request)

    def get_event_timeline_window(
        self, request: GetEventTimelineWindowRequest
    ) -> EventTimelineWindowResponse:
        return self.event_service.get_event_timeline_window(request)

    def get_event_run_qa_summary(
        self, request: GetEventRunQASummaryRequest
    ) -> EventRunQASummary:
        return self.event_service.get_event_run_qa_summary(request)

    def list_event_run_diagnostics(
        self, request: ListEventRunDiagnosticsRequest
    ) -> EventRunDiagnosticsResponse:
        return self.event_service.list_event_run_diagnostics(request)

    def get_event_artifact_availability(
        self, request: GetEventArtifactAvailabilityRequest
    ) -> EventArtifactAvailability:
        return self.event_service.get_event_artifact_availability(request)

    def export_event_artifacts(
        self, request: ExportEventArtifactsRequest
    ) -> EventExportReceipt:
        return self.event_service.export_event_artifacts(request)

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

    def get_sync_video_pair(
        self, request: GetSyncVideoPairRequest
    ) -> SyncVideoPairDTO:
        """Resolve scene/action media without reading raw files in the GUI."""
        return self.video_sync_service.get_video_pair(request)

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

    # Epoch V2 structured design/section API.  Rules live in the application
    # services; the engine only keeps the public request boundary thin.
    def get_epoch_design(self, request: GetEpochDesignRequest) -> ProjectEpochDesignDTO:
        return self.epoch_v2_service.get_design(request)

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

    # Statistics Analysis
    @staticmethod
    def _recipe_from_dataset_request(request) -> StatisticsDatasetRecipe:
        """Decode a versioned dataset request without weakening the domain model."""

        if isinstance(request, StatisticsDatasetRecipe):
            return request
        schema_version = getattr(request, "schema_version", None)
        if schema_version not in (None, "analysis-dataset/v2", "analysis-dataset/v3"):
            raise HeadGazeError(
                ErrorCode.STATISTICS_RECIPE_INVALID,
                f"Unsupported analysis dataset schema: {schema_version}",
            )
        payload = request.recipe if hasattr(request, "recipe") else request
        return StatisticsDatasetRecipe.model_validate(payload)

    def save_analysis_dataset_recipe(
        self,
        request: SaveAnalysisDatasetRecipeRequest | StatisticsDatasetRecipe,
    ) -> StatisticsDatasetRecipe:
        """Save one immutable V2 dataset recipe revision."""

        return self.save_statistics_dataset_recipe(self._recipe_from_dataset_request(request))

    def validate_analysis_dataset_recipe(
        self,
        request: ValidateAnalysisDatasetRecipeRequest | StatisticsDatasetRecipe,
    ) -> RecipeValidationView:
        """Validate one V2 dataset recipe revision against pinned sources."""

        return self.validate_statistics_dataset_recipe(self._recipe_from_dataset_request(request))

    def materialize_analysis_dataset(
        self,
        request: MaterializeAnalysisDatasetRequest | StatisticsDatasetRecipe,
        validation_id: str | None = None,
        cancellation=None,
    ) -> StatisticsDataset:
        """Materialize one V2 recipe; no computation or inference is performed."""

        recipe = self._recipe_from_dataset_request(request)
        request_validation_id = getattr(request, "validation_id", None)
        return self.materialize_statistics_dataset(
            recipe,
            validation_id or request_validation_id or "",
            cancellation,
        )

    def get_analysis_dataset_summary(
        self,
        request: GetAnalysisDatasetSummaryRequest | tuple[str, str],
    ) -> StatisticsDatasetSummary:
        """Return a path-free summary for a committed dataset."""

        if isinstance(request, tuple):
            project_id, dataset_id = request
        else:
            project_id, dataset_id = request.project_id, request.dataset_id
        return self.statistics_service.get_dataset_summary(project_id, dataset_id)

    def get_analysis_dataset_readiness(
        self,
        request: GetAnalysisDatasetReadinessRequest | tuple[str, str],
    ):
        """Return Page9 shape/QC findings without running computation."""

        if isinstance(request, tuple):
            project_id, dataset_id = request
        else:
            project_id, dataset_id = request.project_id, request.dataset_id
        return self.statistics_service.validate_dataset_readiness(project_id, dataset_id)

    def get_analysis_dataset_recipe(
        self,
        request: GetAnalysisDatasetRecipeRequest | tuple[str, str, str],
    ) -> StatisticsDatasetRecipe:
        """Reload one immutable recipe revision for Page9 reopen/inspection."""

        if isinstance(request, tuple):
            project_id, recipe_id, revision_id = request
        else:
            project_id = request.project_id
            recipe_id = request.recipe_id
            revision_id = request.revision_id
        return self.statistics_service.store.load_recipe_for_project(
            project_id,
            recipe_id,
            revision_id,
        )

    def list_analysis_dataset_recipes(
        self,
        request: ListAnalysisDatasetRecipesRequest | str,
    ) -> tuple[StatisticsDatasetRecipe, ...]:
        """List saved recipe revisions without exposing storage paths."""

        if isinstance(request, str):
            project_id, offset, limit = request, 0, 50
        else:
            project_id, offset, limit = request.project_id, request.offset, request.limit
        return self.statistics_service.store.list_recipes_for_project(
            project_id,
            offset=offset,
            limit=limit,
        )

    def list_analysis_dataset_summaries(
        self,
        request: ListAnalysisDatasetSummariesRequest | str,
    ) -> tuple[StatisticsDatasetSummary, ...]:
        """List immutable dataset summaries without exposing artifact paths."""

        if isinstance(request, str):
            project_id, offset, limit = request, 0, 50
        else:
            project_id, offset, limit = request.project_id, request.offset, request.limit
        return self.statistics_service.list_dataset_summaries(
            project_id,
            offset=offset,
            limit=limit,
        )

    def get_analysis_dataset_export_receipt(
        self,
        request: GetAnalysisDatasetExportReceiptRequest | tuple[str, str],
    ) -> StatisticsDatasetExportReceipt:
        """Load one persisted dataset-export receipt."""

        if isinstance(request, tuple):
            project_id, export_id = request
        else:
            project_id, export_id = request.project_id, request.export_id
        return self.statistics_service.store.load_dataset_export_receipt(
            project_id,
            export_id,
        )

    def list_analysis_dataset_export_receipts(
        self,
        request: ListAnalysisDatasetExportReceiptsRequest | str,
    ) -> tuple[StatisticsDatasetExportReceipt, ...]:
        """List persisted dataset-export receipts newest first."""

        if isinstance(request, str):
            project_id, dataset_id, offset, limit = request, None, 0, 50
        else:
            project_id = request.project_id
            dataset_id = request.dataset_id
            offset, limit = request.offset, request.limit
        return self.statistics_service.store.list_dataset_export_receipts(
            project_id,
            dataset_id=dataset_id,
            offset=offset,
            limit=limit,
        )

    def get_analysis_dataset_preview(
        self,
        request: GetAnalysisDatasetPreviewRequest,
    ) -> StatisticsDatasetPreviewPage:
        """Return a bounded preview page through the V01 boundary."""

        return self.statistics_service.get_dataset_preview(
            request.project_id,
            request.dataset_id,
            offset=request.offset,
            limit=request.limit,
            columns=tuple(request.columns) if request.columns is not None else None,
            representation=str(getattr(request, "representation", "") or ""),
        )

    def export_analysis_dataset(
        self,
        request: ExportAnalysisDatasetRequest,
        cancellation=None,
    ) -> StatisticsDatasetExportReceipt:
        """Export an already materialized dataset; no result bundle is needed."""

        # Preserve whether a representation/profile was explicitly supplied;
        # this lets the service keep the historical v2 default as a truthful
        # Fully Long compatibility export while gating explicit v2 upgrades.
        export_kwargs = {
            "output_directory": request.output_directory,
            "include_long": request.include_long,
            "include_wide": request.include_wide,
            "include_dictionary": request.include_dictionary,
            "include_exclusions": request.include_exclusions,
            "include_readme": request.include_readme,
            "include_manifest": request.include_manifest,
            "include_rtgct_bundle": request.include_rtgct_bundle,
        }
        # Do not turn Pydantic defaults into explicit overrides of a supplied
        # profile.  In particular, a profile's missing-value encoding and
        # statistical-use label must survive the Engine boundary, while an
        # entirely omitted representation remains the v2 Fully Long
        # compatibility request handled by the service.
        for field_name in (
            "missing_encoding",
            "target_software",
            "target",
            "representation",
            "file_format",
            "statistical_use",
            "include_optional_script",
            "project_name",
        ):
            if field_name in request.model_fields_set:
                export_kwargs[field_name] = getattr(request, field_name)
        if "profile" in request.model_fields_set:
            export_kwargs["profile"] = request.profile
        if "layout" in request.model_fields_set:
            export_kwargs["layout"] = request.layout
        return self.statistics_service.export_dataset(
            request.project_id,
            request.dataset_id,
            StatisticsDatasetExportOptions(**export_kwargs),
            cancellation,
        )

    def save_statistics_dataset_recipe(
        self, recipe: StatisticsDatasetRecipe
    ) -> StatisticsDatasetRecipe:
        # A recipe ID can have multiple immutable revisions.  When a caller
        # creates a follow-up revision without explicitly supplying a parent,
        # link it to the latest persisted revision before hashing/committing.
        # The first revision remains byte-for-byte compatible with older
        # clients.
        if recipe.parent_revision_id is None:
            recipe_dir = (
                self.statistics_service.store.root(recipe.project_id)
                / "recipes"
                / recipe.recipe_id
            )
            existing = sorted(path.stem for path in recipe_dir.glob("*.json"))
            if existing:
                payload = recipe.model_dump(mode="json")
                payload["parent_revision_id"] = existing[-1]
                payload["analysis_schema_hash"] = ""
                payload["recipe_sha256"] = ""
                recipe = StatisticsDatasetRecipe.model_validate(payload)
        return self.statistics_service.store.commit_recipe(recipe)

    def validate_statistics_dataset_recipe(
        self, recipe: StatisticsDatasetRecipe
    ) -> RecipeValidationView:
        return self.statistics_service.validate_dataset_recipe(recipe)

    def materialize_statistics_dataset(
        self,
        recipe: StatisticsDatasetRecipe,
        validation_id: str,
        cancellation=None,
    ) -> StatisticsDataset:
        return self.statistics_service.materialize_dataset(recipe, validation_id, cancellation)

    def compute_statistics_results(
        self,
        request: StatisticsComputationSpec,
        cancellation=None,
    ) -> StatisticsResultBundle:
        return self.statistics_service.compute_results(request, cancellation)

    def compute_statistics_group_results(
        self,
        request,
        cancellation=None,
    ) -> StatisticsResultBundle:
        return self.statistics_service.compute_group_results(request, cancellation)

    def export_statistics_result_bundle(
        self,
        project_id: str,
        dataset_id: str,
        result_bundle_id: str,
        output_directory: str = "",
        cancellation=None,
    ) -> dict[str, str]:
        return self.statistics_service.export_result_bundle(
            project_id,
            dataset_id,
            result_bundle_id,
            output_directory,
            cancellation,
        )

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
