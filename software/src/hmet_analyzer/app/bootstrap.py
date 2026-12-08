"""Application Bootstrap & Wiring.

The class body here holds construction, preference wiring, routes, project
opening and shutdown.  Functional flows live in ``hmet_analyzer.app.bootstrap_flows``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import sys
import threading
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QStackedWidget

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.workspace_paths import resolve_workspace_root, source_app_project_path_map
from hmet_analyzer.app.i18n import LanguageManager
from hmet_analyzer.app.navigation.router import Router
from hmet_analyzer.app.pages.analysis.analysis_workspace import AnalysisWorkspace
from hmet_analyzer.app.pages.project.project_workspace import ProjectWorkspace
from hmet_analyzer.app.qml import motion_preference
from hmet_analyzer.app.qml.page_host import QML_PAGES_DIR, QmlPageHost
from hmet_analyzer.app.viewmodels._device_names import set_custom_device_names
from hmet_analyzer.app.viewmodels.custom_import_vm import CustomImportViewModel
from hmet_analyzer.app.viewmodels.settings_vm import SettingsViewModel
from hmet_analyzer.app.viewmodels.statistics_vm import StatisticsViewModel
from hmet_analyzer.app.viewmodels.stream_binding_vm import StreamBindingViewModel
from hmet_analyzer.app.viewmodels.welcome_vm import WelcomeViewModel
from hmet_analyzer.app.state.app_state import AppSessionState
from hmet_analyzer.app.state.project_context import ProjectContextManager
from hmet_analyzer.app.controllers.project_controller import ProjectController
from hmet_analyzer.app.controllers.analysis_controller import AnalysisController
from hmet_analyzer.app.controllers.create_project_controller import CreateProjectController
from hmet_analyzer.app.pages.project.batch_preview_dialog import BatchPreviewDialog
from hmet_analyzer.app.workers.task_runner import TaskRunner
from hmet_analyzer.application.dto.review import EventItemView, GazeSampleView
from hmet_analyzer.application.dto.project import ProjectEditDraft
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.qsettings_preferences_store import QSettingsAppPreferencesStore
from hmet_analyzer.infrastructure.v01.model_import_adapter import V01ModelImportAdapter
from hmet_analyzer.application.services.app_settings_service import AppSettingsService
from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.model_assets import (
    apply_pending_pytorch,
    llm_asset_entry,
    load_llm_catalog,
    resolve_default_download_root,
)
from headgaze_v01.api.runtime import collect_core_about_metadata
from hmet_analyzer.application.services.hardware_info_service import probe_hardware
from hmet_analyzer.application.services.hardware_profile_service import (
    AdaptiveCapabilityProfile,
    build_adaptive_capability_profile,
)
from hmet_analyzer.app.controllers.settings_controller import SettingsController
from hmet_analyzer.app.controllers.download_queue_controller import DownloadQueueController
from hmet_analyzer.infrastructure.download_consent_log import DownloadConsentLog
from hmet_analyzer.infrastructure import uninstall_manifest
from hmet_analyzer.infrastructure.v01.cancellation_adapter import V01CancellationBridge
from hmet_analyzer.infrastructure.v01.data_adapter import V01DataAdapter
from hmet_analyzer.infrastructure.v01.engine_factory import create_engine
from hmet_analyzer.infrastructure.v01.import_adapter import V01ImportAdapter
from hmet_analyzer.infrastructure.v01.stream_binding_adapter import V01StreamBindingAdapter
from hmet_analyzer.infrastructure.v01.project_adapter import V01ProjectAdapter
from hmet_analyzer.infrastructure.v01.event_adapter import V01EventAdapter
from hmet_analyzer.infrastructure.v01.event_export_adapter import V01EventExportAdapter
from hmet_analyzer.application.services.event_batch_service import EventBatchService
from hmet_analyzer.application.services.current_results_export_service import (
    CurrentResultsExportService,
)
from hmet_analyzer.application.services.analysis_pipeline_service import AnalysisPipelineService
from hmet_analyzer.infrastructure.v01.event_batch_adapter import EventBatchAdapter
from hmet_analyzer.infrastructure.v01.preprocessing_adapter import V01PreprocessingAdapter
from hmet_analyzer.infrastructure.v01.project_notes_adapter import V01ProjectNotesAdapter
from hmet_analyzer.infrastructure.v01.sync_preview_adapter import V01SyncPreviewAdapter
from hmet_analyzer.infrastructure.v01.analysis_source_adapter import V01AnalysisSourceAdapter
from hmet_analyzer.infrastructure.v01.summary_recording_adapter import V01SummaryRecordingAdapter
from hmet_analyzer.infrastructure.v01.recording_management_adapter import (
    V01RecordingManagementAdapter,
)
from hmet_analyzer.infrastructure.v01.epoch_adapter import V01EpochAdapter
from hmet_analyzer.infrastructure.v01.gps_adapter import V01GpsAdapter
from hmet_analyzer.infrastructure.v01.marker_adapter import V01MarkerAdapter
from hmet_analyzer.infrastructure.ffmpeg.video_decoder import (
    FFmpegVideoDecoder,
    VideoDecodeMode,
    VideoDecodeStatusStore,
    VideoDecoderConfig,
)
from hmet_analyzer.app.controllers.sync_preview_controller import SyncPreviewController
from hmet_analyzer.app.controllers.epoch_labeling_controller import EpochLabelingController
from hmet_analyzer.infrastructure.v01.aoi_adapter import V01AOIAdapter
from hmet_analyzer.infrastructure.v01.review_adapter import V01ReviewAdapter
from hmet_analyzer.infrastructure.v01.current_results_export_adapter import (
    V01CurrentResultsExportAdapter,
)
from hmet_analyzer.infrastructure.v01.statistics_adapter import V01StatisticsAdapter
from hmet_analyzer.app.controllers.aoi_controller import AoiController
from hmet_analyzer.app.controllers.photo_model_controller import PhotoModelController
from hmet_analyzer.app.controllers.recording_batch_controller import RecordingBatchController
from hmet_analyzer.infrastructure.v01.recording_batch_adapter import V01RecordingBatchAdapter
from hmet_analyzer.app.controllers.aoi_tracking_controller import AoiTrackingController
from hmet_analyzer.app.controllers.aoi_frame_controller import AoiFrameController
from hmet_analyzer.app.controllers.event_gaze_buffer import (
    EventGazePlaybackContext,
    EventGazeWindowBuffer,
)
from hmet_analyzer.app.controllers.review_controller import ReviewController
from hmet_analyzer.app.controllers.statistics_controller import StatisticsController
from hmet_analyzer.app.controllers.summary_recording_controller import SummaryRecordingController
from hmet_analyzer.infrastructure.v01.workspace_locator import locate_v01_project
from hmet_analyzer.infrastructure.logging.logger import default_log_dir, log_event
from hmet_analyzer.agent.knowledge import (
    EMBEDDING_MODEL_KEY,
    KNOWLEDGE_INDEX_FOLDER,
    KnowledgeService,
    default_doc_dir,
    default_knowledge_dir,
    default_notes_dir,
)
from hmet_analyzer.agent.runtime import LocalModelManager
from hmet_analyzer.agent.flows import CustomImportFlow
from hmet_analyzer.agent.assist import AiAssistServices
from hmet_analyzer.agent.assistant import AssistantChatBackend
from hmet_analyzer.agent.chat import EchoChatBackend
from hmet_analyzer.agent.context import ToolContext
from hmet_analyzer.app.controllers.external_mcp_controller import ExternalMcpController
from hmet_analyzer.app.viewmodels.external_mcp_vm import ExternalMcpViewModel
from hmet_analyzer.mcp.server import APP_INSTRUCTIONS, McpServer
from hmet_analyzer.agent.tools import build_default_registry
from hmet_analyzer.app.controllers.ai_assist_controller import AiAssistController
from hmet_analyzer.app.bootstrap_flows.custom_import_frames import make_spot_frame_grabber
from hmet_analyzer.infrastructure.observability.review_playback_perf import ReviewPlaybackMetrics
from hmet_analyzer.infrastructure.logging.qt import install_signal_audit

from hmet_analyzer.app.bootstrap_flows.project_flow import ProjectFlowMixin
from hmet_analyzer.app.bootstrap_flows.statistics_flow import StatisticsFlowMixin
from hmet_analyzer.app.bootstrap_flows.analysis_source_flow import AnalysisSourceFlowMixin
from hmet_analyzer.app.bootstrap_flows.event_flow import EventFlowMixin
from hmet_analyzer.app.bootstrap_flows.aoi_define_flow import AoiDefineFlowMixin
from hmet_analyzer.app.bootstrap_flows.aoi_review_flow import AoiReviewFlowMixin
from hmet_analyzer.app.bootstrap_flows.epoch_flow import EpochFlowMixin
from hmet_analyzer.app.bootstrap_flows.mapping_review_flow import MappingReviewFlowMixin
from hmet_analyzer.app.bootstrap_flows.analysis_context_flow import AnalysisContextFlowMixin
from hmet_analyzer.app.bootstrap_flows.analysis_navigation import AnalysisNavigationMixin
from hmet_analyzer.app.bootstrap_flows.analysis_wiring import AnalysisWiringMixin

# PAGE7_EXECUTABLE_REVIEW_OPERATIONS / ProjectOpenStageEvent stay importable here
# for callers of the former single module.
from hmet_analyzer.app.bootstrap_flows._shared import (
    PAGE7_EXECUTABLE_REVIEW_OPERATIONS,
    ProjectOpenStageEvent,
)  # noqa: F401
from PySide6.QtCore import QCoreApplication


# Late enough not to compete with startup and opening the first project.
_STARTUP_HARDWARE_CHECK_MS = 8000


class ApplicationBootstrap(
    ProjectFlowMixin,
    StatisticsFlowMixin,
    AnalysisSourceFlowMixin,
    EventFlowMixin,
    AoiDefineFlowMixin,
    AoiReviewFlowMixin,
    EpochFlowMixin,
    MappingReviewFlowMixin,
    AnalysisContextFlowMixin,
    AnalysisNavigationMixin,
    AnalysisWiringMixin,
):
    """Wire up router, state, and workspace pages into a QStackedWidget."""

    def __init__(
        self,
        workspace_root: str | Path | None = None,
        *,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> None:
        t_boot_start = perf_counter()
        # Real startup progress sink (wired to the splash screen by main.py).
        self._progress_callback = progress_callback
        self.workspace_root = resolve_workspace_root(workspace_root)
        self.task_runner = TaskRunner()
        self.language_manager = LanguageManager()
        self._app_settings = QSettings("HMET", "HMET Analyzer")
        # Settings reconstruction batch A: the versioned preference payload is
        # the single source for application-level preferences (the store
        # migrates the legacy bare `video_decode_mode` key on first load).
        self.app_preferences_store = QSettingsAppPreferencesStore(self._app_settings)
        self.app_settings_service = AppSettingsService(self.app_preferences_store)
        app_settings_load = self.app_settings_service.load()
        self.app_preferences = app_settings_load.preferences
        self.app_preferences_load_error = app_settings_load.load_error
        if self.app_preferences_load_error:
            log_event(
                "settings.preferences_load_fallback",
                "Saved preferences were unreadable; built-in defaults are active",
                level="WARNING",
                error=self.app_preferences_load_error,
            )
        # Language is applied immediately and re-persisted on every change by
        # _apply_language, so restarts restore the last applied choice.
        # set_language always (re)installs the process-wide Qt catalogue, even
        # when the saved choice equals the manager's initial language.
        self.language_manager.set_language(
            self.app_preferences.general.ui_language or self.language_manager.language
        )
        # Before any page engine exists, so every page starts with the saved choice.
        motion_preference.set_motion_mode(self.app_preferences.general.motion_mode)
        self.video_decoder_config = VideoDecoderConfig(
            self.app_preferences.video.decode_mode
        )
        self.video_decoder_status = VideoDecodeStatusStore()
        self.state = AppSessionState()
        self.project_context = ProjectContextManager()
        self._report_startup_progress(0.05, QCoreApplication.translate("ApplicationBootstrap", "Initializing session state"))
        t_engine_start = perf_counter()
        self.engine = create_engine(
            self.workspace_root,
            model_asset_overrides=self._model_asset_overrides(),
        )
        self.engine.update_third_party_links(self._third_party_link_overrides())
        self._refresh_uninstall_manifest()
        # Must run before anything imports torch, while its files can be replaced.
        apply_pending_pytorch()
        self.project_port = V01ProjectAdapter(self.engine)
        self.import_port = V01ImportAdapter(self.engine)
        self.stream_binding_port = V01StreamBindingAdapter(self.engine)
        self.data_port = V01DataAdapter(self.engine)
        self.summary_recording_port = V01SummaryRecordingAdapter(self.engine)
        self.recording_management_port = V01RecordingManagementAdapter(self.engine)
        engine_init_ms = round((perf_counter() - t_engine_start) * 1000.0, 2)
        self._report_startup_progress(0.18, QCoreApplication.translate("ApplicationBootstrap", "Initializing data engine"))
        t_controllers_start = perf_counter()
        self.project_controller = ProjectController(
            project_port=self.project_port,
            import_port=self.import_port,
            data_port=self.data_port,
            context_manager=self.project_context,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
        )
        self.summary_recording_controller = SummaryRecordingController(
            summary_port=self.summary_recording_port,
            management_port=self.recording_management_port,
            import_port=self.import_port,
            task_runner=self.task_runner,
        )
        self.event_port = V01EventAdapter(self.engine)
        self.preprocessing_port = V01PreprocessingAdapter(self.engine)
        self.event_export_port = V01EventExportAdapter(self.engine)
        self.notes_port = V01ProjectNotesAdapter(self.engine)
        self.event_batch_adapter = EventBatchAdapter(self.engine.derived_run_store)
        self.pipeline_service = AnalysisPipelineService(self.preprocessing_port, self.event_port)
        self.event_batch_service = EventBatchService(self.event_batch_adapter, self.pipeline_service)
        self.analysis_controller = AnalysisController(
            event_port=self.event_port,
            preprocessing_port=self.preprocessing_port,
            task_runner=self.task_runner,
            context_manager=self.project_context,
            cancellation_factory=V01CancellationBridge,
            event_export_port=self.event_export_port,
            notes_port=self.notes_port,
            event_batch_service=self.event_batch_service,
        )
        self.sync_preview_port = V01SyncPreviewAdapter(self.engine)
        # All post-Sync analysis pages resolve their recording source through
        # this shared port.  Page10 keeps its dedicated preview contract and
        # never exposes this selector.
        self.analysis_source_port = V01AnalysisSourceAdapter(self.engine)
        self.video_decoder = FFmpegVideoDecoder(
            config=self.video_decoder_config,
            status_store=self.video_decoder_status,
            decoder_id="sync_scene",
            decoder_label="Sync · main video",
        )
        # FFmpegVideoDecoder owns one active subprocess; keep the action
        # stream on a distinct decoder so two panes can play/seek independently.
        self.external_video_decoder = FFmpegVideoDecoder(
            config=self.video_decoder_config,
            status_store=self.video_decoder_status,
            decoder_id="sync_action",
            decoder_label="Sync · action video",
        )
        self.sync_preview_controller = SyncPreviewController(
            port=self.sync_preview_port,
            decoder=self.video_decoder,
            external_decoder=self.external_video_decoder,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
        )
        self.recording_batch_port = V01RecordingBatchAdapter(self.workspace_root)
        self.recording_batch_controller = RecordingBatchController(
            runner=self.task_runner,
            batch_port=self.recording_batch_port,
            cancellation_factory=V01CancellationBridge,
        )
        self.aoi_port = V01AOIAdapter(self.engine)
        self.aoi_controller = AoiController(
            port=self.aoi_port,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
            source_port=self.analysis_source_port,
        )
        self.photo_model_controller = PhotoModelController(
            port=self.aoi_port,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
        )
        self.aoi_tracking_controller = AoiTrackingController(
            port=self.aoi_port,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
        )
        self.aoi_video_decoder = FFmpegVideoDecoder(
            config=self.video_decoder_config,
            status_store=self.video_decoder_status,
            decoder_id="aoi",
            decoder_label="AOI video",
        )
        self.aoi_frame_controller = AoiFrameController(
            port=self.aoi_port,
            decoder=self.aoi_video_decoder,
            source_port=self.analysis_source_port,
        )
        self.epoch_port = V01EpochAdapter(self.engine)
        self.marker_port = V01MarkerAdapter(self.engine)
        self.epoch_video_decoder = FFmpegVideoDecoder(
            config=self.video_decoder_config,
            status_store=self.video_decoder_status,
            decoder_id="epoch",
            decoder_label="Epoch video",
        )
        self.review_port = V01ReviewAdapter(self.engine)
        self.current_results_export_adapter = V01CurrentResultsExportAdapter(
            self.engine, self.review_port
        )
        self.current_results_export_service = CurrentResultsExportService(
            self.current_results_export_adapter
        )
        self.epoch_labeling_controller = EpochLabelingController(
            self.epoch_port,
            self.sync_preview_port,
            self.epoch_video_decoder,
            source_port=self.analysis_source_port,
            marker_port=self.marker_port,
        )
        # GPS Epoch reuses the Label Epoch controller contract with its own
        # isolated decoder so the two pages never contend for playback state.
        self.gps_port = V01GpsAdapter(self.engine)
        self.gps_epoch_video_decoder = FFmpegVideoDecoder(
            config=self.video_decoder_config,
            status_store=self.video_decoder_status,
            decoder_id="gps_epoch",
            decoder_label="GPS Epoch video",
        )
        self._epoch_revision_refresh_scopes: set[tuple[str, str, str]] = set()
        self.gps_epoch_controller = EpochLabelingController(
            self.epoch_port,
            self.sync_preview_port,
            self.gps_epoch_video_decoder,
            source_port=self.analysis_source_port,
            marker_port=self.marker_port,
        )
        self.review_controller = ReviewController(
            self.review_port,
            self.task_runner,
            V01CancellationBridge,
        )
        self.statistics_port = V01StatisticsAdapter(self.engine)
        self.statistics_controller = StatisticsController(
            self.statistics_port,
            self.task_runner,
            V01CancellationBridge,
        )


        self.create_project_controller = CreateProjectController(
            quick_import_port=self.import_port,
            backend_factory=self._create_project_backend,
            task_runner=self.task_runner,
            cancellation_factory=V01CancellationBridge,
        )
        controllers_init_ms = round((perf_counter() - t_controllers_start) * 1000.0, 2)
        self._report_startup_progress(0.40, QCoreApplication.translate("ApplicationBootstrap", "Initializing analysis services"))
        self.batch_preview_dialog: BatchPreviewDialog | None = None
        self._pending_edit_draft: ProjectEditDraft | None = None
        self._pending_tracking_anchor: tuple[str, str] | None = None
        # Project selection is asynchronous.  Keep the target here so the
        # shared project-opened signal can route only the request that is
        # currently waiting for its metadata snapshot.
        self._project_ready_scope = None
        self._project_ready_epoch_generation = None
        self._pending_project_open_id: str | None = None
        self._pending_project_open_callback: Callable[[], None] | None = None
        self._pending_project_open_snapshot_callback: Callable[[object], None] | None = None
        self._pending_project_open_failure_callback: Callable[[str], None] | None = None
        self._pending_project_open_edit_draft: ProjectEditDraft | None = None
        # Opening an existing project runs through staged work units
        # (resolve → prepare → snapshot → home).  The sequence number is the
        # request identity: every progress/success/failure callback carries
        # it and a stale callback is dropped instead of overwriting a newer
        # request.  Listeners receive (GUI-thread) stage events so the
        # welcome loading card can show real completed/total stages.
        self._project_open_seq = 0
        self._project_open_listeners: list[Callable[[object], None]] = []
        self._project_open_stage_started_at: dict[str, float] = {}
        self._analysis_context_generation = 0
        # AOI/Review hold per-recording event-run catalogs; they must be
        # dropped when the active project changes so results from a previous
        # project can never surface as selectable runs in the new one.
        self._aoi_event_catalog_project_id: str | None = None
        # Project-wide statistics sources are loaded lazily on the first
        # Results entry (per project) so the open burst stays light.
        self._statistics_sources_loaded_project: str | None = None
        # SAM2 warm-up is deferred behind the project-open task storm.
        self._sam_preload_scheduled = False
        # Silent hardware capability profile (updated once cached or freshly
        # probed by _wire_hardware_cache / _probe_and_cache_hardware).
        self.hardware_snapshot = None
        self.adaptive_profile: AdaptiveCapabilityProfile = build_adaptive_capability_profile(None)
        # During a staged open the heavy analysis-snapshot submission is held
        # behind the summary read (see ``_refresh_analysis_context``).
        self._deferred_heavy_snapshot = None
        # Event-page playback/QA artifacts load on first Event entry per
        # (project, recording) instead of in the open burst.
        self._event_page_artifacts_key: tuple[str, str] | None = None
        # Correlate a user's page-level recording load with the first frame
        # delivered to the active viewport.  Telemetry remains opt-in and the
        # helper is inert when HMET_REVIEW_PERF is unset.
        self._recording_load_perf = ReviewPlaybackMetrics("recording_load")
        self._recording_loads: dict[tuple[str, str, str], str] = {}
        self._recording_load_source_timers: dict[str, float | None] = {}
        # Independent overlay reads can outlive a recording/source switch.
        # This generation prevents a late result from the previous source
        # from being painted onto the newly selected video.
        self._analysis_source_overlay_generation = 0
        self._analysis_source_overlay_active_key: tuple[str, str, str] | None = None
        self._analysis_source_overlay_loaded_key: tuple[int, str, str, str] | None = None
        # One source overlay request owns its initial gaze/context pair and
        # any gaze tail.  Route transitions can call the loader more than once
        # before either worker returns; this state is the single-flight gate
        # that prevents duplicate 20-30 second artifact reads.
        self._analysis_source_overlay_inflight: dict[str, object] | None = None
        self._analysis_source_gaze_samples: dict[
            tuple[str, str, str], tuple[GazeSampleView, ...]
        ] = {}
        # The same samples as raw read batches for the Epoch pages, and whether
        # the rest of the recording has been read too.
        self._analysis_gaze_batches: dict[
            tuple[str, str, str], tuple[tuple[tuple[GazeSampleView, ...], ...], bool]
        ] = {}
        # Latest batches converted for the Epoch pages, and the ones in progress.
        self._analysis_gaze_prepared: tuple[object, object] | None = None
        self._analysis_gaze_preparing: object | None = None
        self._analysis_source_context_cache: dict[
            tuple[str, str, str], tuple[object, tuple[EventItemView, ...], tuple[object, ...]]
        ] = {}
        # Epoch's shared Review controller emits events without ownership on
        # EventItemView. Keep the active request lineage here so only the
        # selected project/recording/run/source can publish to its timeline.
        self._epoch_timeline_events_request: tuple[str, str, str, str] | None = None
        # The request whose events the Epoch page shows now, with that exact
        # event tuple; activating the page again skips re-reading them.
        self._epoch_timeline_events_applied: tuple[tuple[str, str, str, str], tuple] | None = None
        # Last fixation snapshot that rebound the AOI Review frame.
        self._page7_overlay_fixations: tuple = ()
        # Keep one source-scoped projection event result. It can arrive before
        # the Epoch source resolves, or be replayed after a same-source reload
        # whose page reset cleared the visible lane.
        self._epoch_source_events_cache: tuple[
            str, str, str, tuple[object, ...]
        ] | None = None
        # Source persistence is asynchronous.  Keep a per-recording request
        # generation so a slower completion from an older source selection
        # cannot reload the AOI player after a newer selection has won.
        self._analysis_source_selection_generation = 0
        self._analysis_source_selection_by_recording: dict[tuple[str, str], int] = {}
        self._analysis_context_task_id: str | None = None
        self._analysis_recording_choices: tuple[object, ...] = ()
        self._sync_sources_refresh_seq = 0
        self._sync_sources_inflight_key: tuple[str, int, str | None] | None = None
        self._sync_sources_last_signature: tuple[object, ...] | None = None
        # Keep the latest decoded frame as a DTO so an analysis page that was
        # hidden during playback can catch up on activation without forcing a
        # second decode.  Hidden pages must not perform per-frame painting.
        self._last_aoi_frame_presentation = None
        # A recording click can emit both scene-selected and event-overlay
        # signals.  Keep the current player request identity so those signals
        # share one pair of worker tasks instead of competing for the same
        # parquet/video resources.
        self._event_playback_request_key: tuple[str, str, str, str] | None = None
        self._event_gaze_window_buffer = EventGazeWindowBuffer()
        self._event_gaze_published_bucket: tuple[
            EventGazePlaybackContext, int, int
        ] | None = None
        self._review_mapping_refresh_generation = 0
        self._review_mapping_refresh_task_id: str | None = None
        self._page7_review_pending_draft_ids: dict[str, list[str]] = {}
        self._page7_review_drafts_by_recording: dict[str, dict[str, object]] = {}
        self._page7_review_batch_ids: dict[str, str] = {}
        self._page7_review_batch_draft_recordings: dict[str, dict[str, str]] = {}
        self._page7_review_batch_active_recording: dict[str, str] = {}
        self._page7_review_batch_queue: list[dict[str, object]] = []
        self._page7_review_batch_creating_group: dict[str, object] | None = None
        self._page7_review_references: dict[str, object] = {}
        self._page7_review_version_history_by_recording: dict[str, object] = {}
        # A confirm emitted before the version lineage arrived.  The frozen
        # identity (recording, operation, target AOI, fixation) is replayed
        # once the history lands instead of bouncing the operator.
        self._pending_page7_fixation_commit: tuple[str, str, str, str] | None = None
        self._pending_page7_fixation_commit_scope: tuple[
            str, str, str, str
        ] | None = None
        # Mapping-pinned Review sources that were deferred because the Review
        # page was hidden.  Keyed by recording; applied on Review activation.
        self._pending_review_pinned_source: dict[str, tuple[str, object]] = {}
        self._mapping_review_context: tuple[
            str, str, tuple[tuple[str, str], ...]
        ] | None = None
        self._mapping_preflight_generation = 0
        t_workspaces_start = perf_counter()
        self.stack = QStackedWidget()
        self.router = Router(self.stack)

        project_path_map = source_app_project_path_map(workspace_root)
        self.welcome_page = QmlPageHost(
            None,
            QML_PAGES_DIR / "WelcomePage.qml",
            WelcomeViewModel(
                project_path_map_file=project_path_map,
                repository_root=(self.workspace_root.parent if project_path_map else None),
            ),
        )
        self.project_workspace = ProjectWorkspace()
        self.analysis_workspace = AnalysisWorkspace(
            language_manager=self.language_manager,
            summary_view_model=self.project_workspace.summary_overview_page.vm,
        )
        self.results_workspace = QmlPageHost(
            None,
            QML_PAGES_DIR / "StatisticsPage.qml",
            StatisticsViewModel(),
        )
        self._wire_preference_consumers()
        # Settings batch C/D: the draft state machine + the rebuilt left-nav
        # workspace; every visible field is bound through the controller.
        self.model_import_port = V01ModelImportAdapter()
        self.settings_controller = SettingsController(
            self.app_settings_service,
            self.app_preferences,
            task_runner=self.task_runner,
            model_import_port=self.model_import_port,
        )
        self.settings_controller.saved.connect(self._on_app_preferences_saved)
        if hasattr(self.settings_controller, "model_links_persisted"):
            self.settings_controller.model_links_persisted.connect(
                self._on_model_links_persisted
            )
        # Batch download queue: one download at a time, driven by the settings controller.
        self.download_queue = DownloadQueueController(
            start=self._start_queued_download,
            cancel=self._cancel_queued_download,
        )
        self.settings_controller.asset_download_bytes.connect(self.download_queue.on_bytes)
        self.settings_controller.asset_download_result.connect(self.download_queue.on_result)
        self.download_consent_log = DownloadConsentLog()
        # AI assist (top-bar chat, assisted custom import, local model, docs search). Nothing
        # AI-related is created until the switch is on: see hmet_analyzer.agent.assist.
        # The saved switch is applied once the Settings view model exists.
        self.custom_import_vm: CustomImportViewModel | None = None
        self.ai_assist = AiAssistController(self._build_ai_services)
        self.ai_assist.enabledChanged.connect(self._on_ai_assist_changed)
        self._on_custom_devices_updated()
        # Bind, change and unbind GPS / IMU / external events / external video (U2).
        self.stream_binding_vm = StreamBindingViewModel(self.stream_binding_port)
        self.stream_binding_vm.streamsChanged.connect(self._on_streams_changed)
        self.project_workspace.summary_overview_page.vm.set_stream_binding(self.stream_binding_vm)
        settings_vm = SettingsViewModel(
            self.language_manager,
            controller=self.settings_controller,
            video_decode_config=self.video_decoder_config,
            video_decode_status=self.video_decoder_status,
            video_decode_mode_changed=self._save_video_decode_mode,
            hardware_probe=self._probe_and_cache_hardware,
            engine_storage_path=str(self.workspace_root),
            model_import_catalog_loader=self.model_import_port.load_catalog,
            model_import_port=self.model_import_port,
            about_info_provider=collect_core_about_metadata,
            download_queue=self.download_queue,
            consent_recorder=self.download_consent_log.append,
            local_model_manager_provider=lambda: self.local_model_manager,
            ai_assist_switch=self.set_ai_assist_enabled,
            ai_assist_running_work=self.ai_assist.running_work,
        )
        self.settings_vm = settings_vm
        self.ai_assist.set_enabled(bool(self.app_preferences.general.ai_assist_enabled))
        settings_vm.set_ai_assist_state(self.ai_assist.enabled)
        # Outside AI tools (Claude Code, Codex, ...) over local HTTP MCP; only with AI assist on.
        self.external_mcp = ExternalMcpController(
            settings_loader=self.settings_controller.external_mcp_settings,
            settings_saver=self.settings_controller.set_external_mcp,
            mcp_factory=self._external_mcp_server,
        )
        settings_vm.set_external_mcp(ExternalMcpViewModel(self.external_mcp, settings_vm))
        self.external_mcp.set_ai_enabled(self.ai_assist.enabled)
        # The bubble's footer and no-model reply follow Settings > AI assistant > Start/Stop.
        settings_vm.assistantRunChanged.connect(self.ai_assist.ask_vm.refresh_model_running)
        settings_vm.assistantRunChanged.connect(self._prepare_assistant_index)
        settings_vm.hardwareSnapshotReady.connect(self._refresh_adaptive_profile)
        self.settings_workspace = QmlPageHost(
            None,
            QML_PAGES_DIR / "SettingsPage.qml",
            settings_vm,
        )
        settings_vm.bind_engine(self.settings_workspace.engine())
        self._wire_system_motion_refresh(settings_vm)
        self._wire_resolver_stem_provider()
        self._wire_hardware_cache()
        self.language_manager.language_changed.connect(
            lambda _lang: self._refresh_adaptive_profile(self.hardware_snapshot)
        )
        self._refresh_adaptive_profile(self.hardware_snapshot)
        workspaces_init_ms = round((perf_counter() - t_workspaces_start) * 1000.0, 2)
        self._report_startup_progress(0.62, QCoreApplication.translate("ApplicationBootstrap", "Creating page workspaces"))

        t_wiring_start = perf_counter()
        self._setup_routes()
        self.router.route_changed.connect(self._on_mapping_review_route_changed)
        self.project_workspace.overview_page.settings_requested.connect(
            lambda: self.router.navigate(PrimaryRoute.SETTINGS)
        )
        self.project_workspace.back_requested.connect(
            self._on_project_workspace_back_requested
        )
        self._setup_project_flow()
        self._setup_analysis_flow()
        self._setup_statistics_flow()
        self.language_manager.language_changed.connect(self._apply_language)
        self._apply_language(self.language_manager.language)
        self.state.project_changed.connect(
            lambda project_id: self.router.set_project_active(project_id is not None)
        )
        wiring_ms = round((perf_counter() - t_wiring_start) * 1000.0, 2)
        self._report_startup_progress(0.72, QCoreApplication.translate("ApplicationBootstrap", "Connecting data pipelines"))
        t_audit_start = perf_counter()
        self._signal_audit = install_signal_audit(
            {
                "router": self.router,
                "project_context": self.project_context,
                "language_manager": self.language_manager,
                "welcome_page": self.welcome_page,
                "project_workspace": self.project_workspace,
                "analysis_workspace": self.analysis_workspace,
                "results_workspace": self.results_workspace,
                "settings_workspace": self.settings_workspace,
                "project_controller": self.project_controller,
                "summary_recording_controller": self.summary_recording_controller,
                "create_project_controller": self.create_project_controller,
                "analysis_controller": self.analysis_controller,
                "sync_preview_controller": self.sync_preview_controller,
                "analysis_source_port": self.analysis_source_port,
                "aoi_controller": self.aoi_controller,
                "aoi_tracking_controller": self.aoi_tracking_controller,
                "aoi_frame_controller": self.aoi_frame_controller,
                "epoch_labeling_controller": self.epoch_labeling_controller,
                "gps_epoch_controller": self.gps_epoch_controller,
                "review_controller": self.review_controller,
                "statistics_controller": self.statistics_controller,
            }
        )
        signal_audit_ms = round((perf_counter() - t_audit_start) * 1000.0, 2)
        total_bootstrap_ms = round((perf_counter() - t_boot_start) * 1000.0, 2)
        self.startup_timings_ms: dict[str, float] = {
            "engine_init_ms": engine_init_ms,
            "controllers_init_ms": controllers_init_ms,
            "workspaces_init_ms": workspaces_init_ms,
            "wiring_ms": wiring_ms,
            "signal_audit_ms": signal_audit_ms,
            "total_bootstrap_ms": total_bootstrap_ms,
        }
        log_event(
            "application.bootstrap_ready",
            "Application services and UI flow wired",
            level="INFO",
            workspace_root=str(self.workspace_root),
            controller_count=10,
            startup_timings_ms=self.startup_timings_ms,
        )

    def _report_startup_progress(self, fraction: float, text: str) -> None:
        """Forward a completed real startup stage to the splash callback."""
        if self._progress_callback is not None:
            self._progress_callback(float(fraction), text)

    def project_folder(self, project_id: str) -> Path | None:
        """Folder of a project in the open workspace, or None for an invalid id.

        The project list page cannot be used for this: opening a project from
        the Welcome page never loads that list.
        """
        try:
            return Path(self.engine.project_path(project_id))
        except HeadGazeError:
            return None

    def create_aoi_photo_controller(
        self, draft_directory: str | Path, *, parent=None
    ):
        """Create a photo session against the current runtime AOI port.

        Runtime bundles replace ``self.aoi_port`` when a project opens. A
        fresh controller per dialog keeps photo editing pinned to the current
        port while the MainWindow owns it beyond the dialog lifetime for any
        checkpoint callback already in flight.
        """
        from hmet_analyzer.app.controllers.aoi_photo_controller import AoiPhotoController

        directory = Path(draft_directory)
        return AoiPhotoController(
            port=self.aoi_port,
            task_runner=self.task_runner,
            parent=parent,
            cancellation_factory=V01CancellationBridge,
            draft_directory=lambda target=directory: str(target),
        )

    def _apply_language(self, language) -> None:
        """Persist a software language change (pages retranslate via the Qt catalogue)."""
        # Persist the applied choice: the language takes effect immediately,
        # so the saved preference must match it even if the form is undone
        # afterwards (plan §5: undo must not leave a silent language change).
        language_value = str(getattr(language, "value", language) or "").strip()
        if not language_value:
            return
        if self.app_preferences.general.ui_language == language_value:
            return
        self.app_preferences = self.app_preferences.with_general(
            ui_language=language_value
        )
        saved, error = self.app_settings_service.save_or_keep(self.app_preferences)
        if saved is not None:
            self.app_preferences = saved
        else:
            log_event(
                "settings.language_preference_save_failed",
                "Language preference could not be persisted",
                level="WARNING",
                language=language_value,
                error=error,
            )

    def _wire_preference_consumers(self) -> None:
        """Hand saved preferences to their real consumers (plan step 2).

        Each consumer reads a live provider so a later save takes effect for
        the next use without touching running tasks or this bootstrapped
        engine.
        """
        saved_root = self.app_preferences.general.default_workspace_root
        if saved_root:
            self.project_workspace.overview_page.set_default_workspace_root(saved_root)

        def export_root_provider() -> str:
            return self.app_preferences.general.export_root

        self.analysis_workspace.event_detection_page.default_export_root_provider = (
            export_root_provider
        )
        # Set on the view-model: QmlPageHost forwards reads, not attribute writes.
        self.results_workspace.vm.default_export_root_provider = export_root_provider

        def basemap_root_provider() -> str:
            return getattr(self.app_preferences.general, "gps_basemap_root", "")

        for page_name in ("gps_epoch_page", "epoch_review_page"):
            page = getattr(self.analysis_workspace, page_name, None)
            if page is not None and hasattr(page, "set_basemap_root_provider"):
                page.set_basemap_root_provider(basemap_root_provider)

    def _refresh_adaptive_profile(
        self, snapshot: Any | None = None
    ) -> AdaptiveCapabilityProfile:
        if snapshot is not None:
            self.hardware_snapshot = snapshot
        profile = build_adaptive_capability_profile(self.hardware_snapshot)
        self.adaptive_profile = profile

        aoi_vm = getattr(self.analysis_workspace.aoi_page, "vm", None)
        if hasattr(aoi_vm, "set_adaptive_capability_profile"):
            aoi_vm.set_adaptive_capability_profile(profile)
        sync_vm = getattr(self.analysis_workspace.sync_preview_page, "vm", None)
        if hasattr(sync_vm, "set_adaptive_capability_profile"):
            sync_vm.set_adaptive_capability_profile(profile)
        return profile

    def _probe_and_cache_hardware(self):
        """Probe once and persist the snapshot to the runtime folder.

        Used as the settings page's hardware check, so every successful check
        refreshes the cache.  It runs on a background thread and must not touch
        the interface: ``hardwareSnapshotReady`` updates the adaptive profile on
        the GUI thread.  After a failed check the previous values stay visible.
        """
        from hmet_analyzer.application.services.hardware_info_service import (
            hardware_cache_path,
            save_hardware_snapshot_cache,
        )

        snapshot = probe_hardware()
        save_hardware_snapshot_cache(
            hardware_cache_path(self.workspace_root), snapshot
        )
        return snapshot

    def _wire_hardware_cache(self) -> None:
        """Show the cached hardware snapshot, or probe once in the background.

        First launch (no runtime cache): the automatic probe starts off the
        GUI thread immediately — foreground loading is never blocked — and
        the result renders + caches when it arrives.  Later launches show
        the cached snapshot at once, then check again in the background,
        because FFmpeg, PyTorch or the driver may have changed since.
        """
        from hmet_analyzer.application.services.hardware_info_service import (
            hardware_cache_path,
            load_hardware_snapshot_cache,
        )

        cached = load_hardware_snapshot_cache(hardware_cache_path(self.workspace_root))
        if cached is not None:
            self.settings_workspace.show_cached_hardware(cached)
            self._refresh_adaptive_profile(cached)
            self.settings_vm.schedule_hardware_refresh(_STARTUP_HARDWARE_CHECK_MS)
            return
        self.settings_workspace.auto_refresh_hardware_when_unprobed()

    def _wire_system_motion_refresh(self, settings_vm: SettingsViewModel) -> None:
        """Re-read the Windows animation setting whenever HMET becomes active."""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        app = QGuiApplication.instance()
        if app is None:
            return

        def _on_state(state) -> None:
            if state == Qt.ApplicationState.ApplicationActive:
                settings_vm.refreshSystemMotion()

        app.applicationStateChanged.connect(_on_state)

    def _wire_resolver_stem_provider(self) -> None:
        """Point the shared media resolver at the saved search-name list.

        Every discovery consumer reads the same live provider (summary,
        sync preview catalog, video pair, gaze transfer, dataset
        materializer), so an applied settings change takes effect for the
        next discovery without restarting.  An empty tuple — either the
        auto-discover toggle turned off or an intentionally cleared list —
        disables discovery; explicitly bound media is unaffected (plan
        §4.2: bindings win before the resolver is ever consulted).
        """
        engine = self.engine

        def stems_provider() -> tuple[str, ...]:
            video = self.app_preferences.video
            if not video.auto_discover_external_video:
                return ()
            return video.external_video_names

        # Plan §4.2 display label: the discovered external video is titled
        # with the configured label in the sync surfaces; file identity is
        # untouched (the descriptor keeps the real file name and hash).
        def label_provider() -> str:
            return self.app_preferences.video.external_video_label

        engine.set_external_video_providers(stems_provider, label_provider)

        # Plan §4.2 dry run: read-only discovery preview against any
        # directory using the SAVED rule (live preferences).  It never saves
        # bindings, recomputes or publishes sources.
        from hmet_analyzer.application.dto.settings import (
            ExternalVideoProbeResultView,
            ExternalVideoProbeRowView,
        )
        from hmet_analyzer.application.dto.app_preferences import normalize_video_names

        def external_video_probe(
            directory: str, names: tuple[str, ...] | None = None
        ) -> ExternalVideoProbeResultView:
            video = self.app_preferences.video
            if not video.auto_discover_external_video:
                return ExternalVideoProbeResultView(
                    status="DISABLED",
                    message=QCoreApplication.translate("ApplicationBootstrap", "External-video auto-discovery is off; only explicitly bound media are available."),
                )
            trimmed = str(directory or "").strip()
            probe_dir = Path(trimmed) if trimmed else None
            if probe_dir is None or not probe_dir.is_dir():
                return ExternalVideoProbeResultView(
                    status="INVALID_DIRECTORY",
                    message=QCoreApplication.translate("ApplicationBootstrap", "The folder does not exist or is not accessible."),
                )
            # Draft-aware: the dry run previews exactly the names currently
            # typed into the field, cleaned like the save path cleans them.
            stems = (
                normalize_video_names(names)
                if names is not None
                else video.external_video_names
            )
            matches = self.engine.describe_external_video_candidates(probe_dir, stems)
            rows = tuple(
                ExternalVideoProbeRowView(
                    stem=match.stem, location=match.location, path=str(match.path)
                )
                for match in matches
            )
            if not matches:
                return ExternalVideoProbeResultView(
                    status="NOT_FOUND",
                    message=QCoreApplication.translate("ApplicationBootstrap", "No candidate found (tried: {}).").format(
                        ", ".join(stems) if stems else QCoreApplication.translate("ApplicationBootstrap", "(empty list)")
                    ),
                )
            distinct = {row.path.lower() for row in rows}
            if len(distinct) > 1:
                return ExternalVideoProbeResultView(
                    status="AMBIGUOUS",
                    message=QCoreApplication.translate("ApplicationBootstrap", "Several different candidates found; an explicit binding is required, the first one is not picked automatically."),
                    rows=rows,
                )
            return ExternalVideoProbeResultView(
                status="FOUND", message=QCoreApplication.translate("ApplicationBootstrap", "Found a single candidate."), rows=rows
            )

        self.settings_workspace.external_video_probe = external_video_probe

    def _on_app_preferences_saved(self, committed) -> None:
        """Fan a saved settings payload out to its real consumers (plan step 8)."""
        previous_language = self.app_preferences.general.ui_language
        self.app_preferences = committed
        saved_root = committed.general.default_workspace_root
        if saved_root:
            self.project_workspace.overview_page.set_default_workspace_root(saved_root)
        aoi_prefs = committed.aoi
        aoi_page = self.analysis_workspace.aoi_page
        if not aoi_page.has_mapping_v3_operator_edits():
            aoi_page.set_mapping_v3_defaults(
                coverage_mode=aoi_prefs.coverage_mode,
                spatial_shortlist_max_per_frame=aoi_prefs.spatial_shortlist_max_per_frame,
                matched_score_minimum=aoi_prefs.matched_score_minimum,
                matched_margin_minimum=aoi_prefs.matched_margin_minimum,
            )
        new_language = committed.general.ui_language
        if new_language and new_language != previous_language:
            self.language_manager.set_language(new_language)
        for page_name in ("gps_epoch_page", "epoch_review_page"):
            page = getattr(self.analysis_workspace, page_name, None)
            if page is not None and hasattr(page, "set_basemap_root_provider"):
                page.set_basemap_root_provider(
                    lambda: committed.general.gps_basemap_root
                )
        self._hot_reload_engine_assets(committed)

    def _on_model_links_persisted(self, committed) -> None:
        """Merge isolated model-import writeback into live preferences & hot-reload."""
        if committed is not None:
            self.app_preferences = replace(
                self.app_preferences, model_import=committed.model_import
            )
        self._hot_reload_engine_assets(self.app_preferences)

    def _hot_reload_engine_assets(self, prefs) -> None:
        if getattr(self, "engine", None) is None or prefs is None:
            return
        self.engine.update_model_asset_overrides(
            self._model_asset_overrides(prefs)
        )
        self.engine.update_third_party_links(
            self._third_party_link_overrides(prefs)
        )
        self._refresh_uninstall_manifest(prefs)

    def _refresh_uninstall_manifest(self, prefs=None) -> None:
        """Record downloaded components outside the folders the uninstaller cleans."""
        source = prefs if prefs is not None else self.app_preferences
        try:
            model_import = source.model_import
            download_root = str(getattr(model_import, "download_root", "") or "")
        except AttributeError:
            return
        app_root = (
            Path(sys.executable).resolve().parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[3]
        )
        data_root = uninstall_manifest.user_data_root()
        paths = uninstall_manifest.external_component_paths(
            download_root,
            self._third_party_link_overrides(source).values(),
            excluded_roots=(app_root, data_root),
        )
        uninstall_manifest.write_manifest(paths, data_root)

    def rebind_app_settings_store(self, settings: QSettings) -> None:
        """Point the whole preference chain at ``settings`` (test isolation).

        Used by tests: every holder of the store/service (bootstrap, the
        settings controller, the sync default factory) reads the live
        attribute, so one call re-seats the chain on the isolated handle.
        """
        self.app_preferences_store = QSettingsAppPreferencesStore(settings)
        self.app_settings_service = AppSettingsService(self.app_preferences_store)
        self.app_preferences = self.app_settings_service.load().preferences
        self.settings_controller.rebind_service(
            self.app_settings_service, self.app_preferences
        )

    def _model_asset_overrides(self, prefs=None) -> dict:
        """Project the saved model-import links into resolver overrides.

        Read at engine assembly and hot-reloaded after downloads/saves (plan M2):
        only entries with ``sha256_verified=True`` reach the runtime, and
        nothing here writes environment variables — a moved file surfaces as that
        checkpoint missing instead of silently falling back to the bundled default.
        """
        source = prefs if prefs is not None else self.app_preferences
        try:
            links = dict(source.model_import.links or {})
        except AttributeError:
            # An older in-memory payload without the additive group.
            return {}
        return HeadGazeEngine.verified_model_link_paths(links)

    def _knowledge_index_dir(self) -> Path:
        """Docs index folder under the same download root the LLM models use."""
        custom = str(getattr(self.app_preferences.model_import, "download_root", "") or "")
        root, _ = resolve_default_download_root(custom_root=custom or None)
        return root / KNOWLEDGE_INDEX_FOLDER

    def _knowledge_cap_mib(self) -> int:
        """Same limit the Settings test uses: saved cap within 30% of the card.

        0 (processor only) until the hardware check has reported the card.
        """
        settings_vm = getattr(self, "settings_vm", None)
        if settings_vm is None:
            return 0
        return int(settings_vm.assistant_cap_effective_mib())

    def _knowledge_embedding_model_path(self) -> Path | None:
        """Installed embedding GGUF: the linked file, else the download folder when its size matches."""
        port = getattr(self, "model_import_port", None)
        if port is None:
            return None
        links = dict(getattr(self.app_preferences.model_import, "links", None) or {})
        link = links.get(f"llm:{EMBEDDING_MODEL_KEY}")
        linked = str(getattr(link, "path", "") or "").strip() if link else ""
        if linked and Path(linked).is_file():
            return Path(linked)
        entry = next((e for e in load_llm_catalog() if e.key == EMBEDDING_MODEL_KEY), None)
        if entry is None:
            return None
        custom = str(getattr(self.app_preferences.model_import, "download_root", "") or "")
        try:
            root, _ = resolve_default_download_root(custom_root=custom or None)
            dest = Path(port.resolve_model_destination(llm_asset_entry(entry, "huggingface"), str(root)))
        except (OSError, ValueError):
            return None
        if dest.is_file() and dest.stat().st_size == int(entry.size_bytes):
            return dest
        return None

    def _on_streams_changed(self, _recording_id: str) -> None:
        """A stream was bound, unbound or its stale note cleared: reload the overview rows."""
        project_id = self.stream_binding_vm.project_id
        if project_id:
            self.summary_recording_controller.load(project_id)

    def _on_custom_devices_updated(self) -> None:
        """Saved custom devices changed: refresh the shared names and the Import page list.

        With AI assist off there are none: the rules stay on disk but are not offered.
        """
        vm = self.custom_import_vm
        names = vm.device_names() if vm is not None else {}
        set_custom_device_names(names)
        self.project_workspace.import_page.vm.set_custom_devices(names)

    # -- AI assist switch ---------------------------------------------------
    @property
    def local_model_manager(self) -> LocalModelManager | None:
        """The local model manager while AI assist is on, else None."""
        services = self.ai_assist.services if hasattr(self, "ai_assist") else None
        return services.local_models if services is not None else None

    def _build_ai_services(self) -> AiAssistServices:
        """Called by the switch only: with AI assist off none of these objects exist."""
        manager = LocalModelManager(
            server_exe_provider=self._llama_server_exe,
            log_dir=default_log_dir(),
        )
        settings_vm = getattr(self, "settings_vm", None)
        if settings_vm is not None:
            manager.set_chat_ctx_tokens(settings_vm.assistant_ctx_tokens())
        # Docs index for the assistant's docs_search tool; shares the model manager and cap.
        knowledge = KnowledgeService(
            index_dir=self._knowledge_index_dir(),
            doc_dir_provider=default_doc_dir,
            notes_dir=default_notes_dir(),
            knowledge_dir=default_knowledge_dir(),
            embed_model_provider=self._knowledge_embedding_model_path,
            cap_provider=self._knowledge_cap_mib,
            manager=manager,
            embed_model_id_provider=lambda: EMBEDDING_MODEL_KEY,
        )
        # Custom device import (X1): fixed steps, model optional. The gate registers saved rules.
        flow = CustomImportFlow(
            manager=manager,
            knowledge=knowledge,
            chat_model_provider=self._custom_import_chat_model_path,
            cap_provider=self._knowledge_cap_mib,
            rules_dir=self._custom_import_rules_dir(),
            work_dir=self._custom_import_work_dir(),
        )
        return AiAssistServices(
            local_models=manager,
            knowledge=knowledge,
            custom_import=flow,
            # Answers with the model loaded by Settings > AI assistant > Start, from the docs
            # index and the open project's read-only tools; lists passages until then.
            chat=AssistantChatBackend(
                manager,
                knowledge=knowledge,
                registry=build_default_registry(),
                tool_context_provider=lambda project_id: ToolContext(
                    engine=self.engine, project_id=project_id, knowledge=knowledge
                ),
                fallback=EchoChatBackend(),
            ),
        )

    def _external_mcp_server(self) -> McpServer | None:
        """MCP server for outside tools: read-only tools on the project open in the app."""
        services = self.ai_assist.services
        if services is None:
            return None
        knowledge = services.knowledge

        def context() -> ToolContext | None:
            # Read on every call, so the tools follow the project the user opens.
            if self.ai_assist.services is None:
                return None
            project_id = str(getattr(self.state, "active_project_id", "") or "")
            if not project_id:
                return None
            return ToolContext(engine=self.engine, project_id=project_id, knowledge=knowledge)

        return McpServer(
            build_default_registry(), context, reuse_context=False, instructions=APP_INSTRUCTIONS
        )

    def _prepare_assistant_index(self) -> None:
        """Once the model is ready, build or open the docs index in the background.

        Otherwise the first question waits for it (about 12 s with the search model).
        """
        services = self.ai_assist.services
        knowledge = getattr(services, "knowledge", None) if services is not None else None
        settings_vm = getattr(self, "settings_vm", None)
        if knowledge is None or settings_vm is None:
            return
        if str(dict(settings_vm.assistantRun or {}).get("state", "")) != "ready":
            return

        def build() -> None:
            try:
                knowledge.ensure_index()
            except Exception as exc:  # noqa: BLE001 - the first question retries
                log_event("agent.index_prepare_failed", "Docs index preparation failed", level="WARNING", error=str(exc))

        threading.Thread(target=build, name="knowledge-index", daemon=True).start()

    def set_ai_assist_enabled(self, enabled: bool) -> None:
        """Settings switch: takes effect at once; the choice is saved by the Settings view model."""
        self.ai_assist.set_enabled(bool(enabled))

    def _on_ai_assist_changed(self, enabled: bool) -> None:
        services = self.ai_assist.services
        new_project_vm = self.project_workspace.overview_page.vm
        old_vm = self.custom_import_vm
        if services is None:
            new_project_vm.set_custom_import(None)
            self.custom_import_vm = None
            if old_vm is not None:
                try:
                    old_vm.devicesUpdated.disconnect(self._on_custom_devices_updated)
                except (RuntimeError, TypeError):
                    pass
                old_vm.cancel()
                old_vm.deleteLater()
        elif old_vm is None:
            # The wizard and the saved-device cards of the New Project form share one view model.
            vm = CustomImportViewModel(
                services.custom_import,
                frame_grabber=make_spot_frame_grabber(),
                work_dir=self._custom_import_work_dir(),
            )
            vm.devicesUpdated.connect(self._on_custom_devices_updated)
            self.custom_import_vm = vm
            new_project_vm.set_custom_import(vm)
        self._on_custom_devices_updated()
        settings_vm = getattr(self, "settings_vm", None)
        if settings_vm is not None:
            settings_vm.set_ai_assist_state(bool(enabled))
        external_mcp = getattr(self, "external_mcp", None)
        if external_mcp is not None:
            external_mcp.set_ai_enabled(bool(enabled))

    def _custom_import_rules_dir(self) -> Path:
        """Saved custom device rules: a folder under the same download root as the LLM models."""
        custom = str(getattr(self.app_preferences.model_import, "download_root", "") or "")
        root, _ = resolve_default_download_root(custom_root=custom or None)
        return root / "custom_adapters"

    def _custom_import_work_dir(self) -> Path:
        """Scratch folder for trial conversions. Follows the process temp policy (dev_env sets TEMP to TMP)."""
        import tempfile

        return Path(tempfile.gettempdir()) / "hmet_custom_import_work"

    def _custom_import_chat_model_path(self) -> Path | None:
        """Installed chat model: the catalogue pick for this hardware, else the first installed one."""
        from hmet_analyzer.application.services.hardware_info_service import (
            hardware_cache_path,
            load_hardware_snapshot_cache,
        )

        port = getattr(self, "model_import_port", None)
        if port is None:
            return None
        catalog = list(load_llm_catalog())
        snapshot = load_hardware_snapshot_cache(hardware_cache_path(self.workspace_root))
        keys: list[str] = []
        settings_vm = getattr(self, "settings_vm", None)
        chosen = settings_vm.assistant_chat_model_key() if settings_vm is not None else ""
        if chosen:
            keys.append(str(chosen))  # the model chosen in Settings comes first
        try:
            rec = port.recommend_llm(
                catalog,
                cuda_available=bool(getattr(snapshot, "cuda_available", False)),
                vram_total_mib=getattr(snapshot, "gpu_vram_total_mib", None),
                ram_total_gib=getattr(snapshot, "ram_total_gib", None),
                free_disk_bytes=None,
                cap_mib=int(self._knowledge_cap_mib()),
            )
            if getattr(rec, "chat_model_key", None):
                keys.append(str(rec.chat_model_key))
        except Exception as exc:  # noqa: BLE001 - a failed recommendation falls back to catalogue order
            log_event("agent.custom_import_recommend_failed", "Chat model recommendation failed", level="WARNING", error=str(exc))
        keys += [str(entry.key) for entry in catalog if getattr(entry, "role", "") == "chat"]
        by_key = {str(entry.key): entry for entry in catalog}
        for key in dict.fromkeys(keys):
            entry = by_key.get(key)
            if entry is None or getattr(entry, "role", "") != "chat":
                continue
            path = self._custom_import_llm_file(port, entry)
            if path is not None:
                return path
        return None

    def _custom_import_llm_file(self, port, entry) -> Path | None:
        """Installed LLM file: the linked file, else the download folder when its size matches."""
        links = dict(getattr(self.app_preferences.model_import, "links", None) or {})
        link = links.get(f"llm:{entry.key}")
        linked = str(getattr(link, "path", "") or "").strip() if link else ""
        if linked and Path(linked).is_file():
            return Path(linked)
        custom = str(getattr(self.app_preferences.model_import, "download_root", "") or "")
        try:
            root, _ = resolve_default_download_root(custom_root=custom or None)
            dest = Path(port.resolve_model_destination(llm_asset_entry(entry, "huggingface"), str(root)))
        except (OSError, ValueError):
            return None
        if dest.is_file() and dest.stat().st_size == int(entry.size_bytes):
            return dest
        return None

    def _llama_server_exe(self) -> Path | None:
        """Path to llama-server.exe when the llama.cpp runtime is installed, else None."""
        port = getattr(self, "model_import_port", None)
        if port is None:
            return None
        try:
            link = dict(self.app_preferences.model_import.third_party_links or {}).get("llama_cpp")
            linked = str(getattr(link, "path", "") or "").strip() or None
            revision = str(getattr(link, "revision", "") or "").strip()
            entry = port.get_third_party_source("llama_cpp", revision=revision)
            status = port.check_third_party_status(entry, linked_root=linked)
        except Exception as exc:  # noqa: BLE001 - a missing runtime is a normal state here
            log_event("agent.runtime_check_failed", "llama.cpp runtime check failed", level="WARNING", error=str(exc))
            return None
        if not getattr(status, "present", False) or getattr(status, "resolved_path", None) is None:
            return None
        return Path(status.resolved_path) / "llama-server.exe"

    def _third_party_link_overrides(self, prefs=None) -> dict[str, str]:
        """Project saved third-party GitHub source links to component -> dir."""
        source = prefs if prefs is not None else self.app_preferences
        try:
            links = dict(source.model_import.third_party_links or {})
        except AttributeError:
            return {}
        return {
            str(key): str(getattr(record, "path", "") or "").strip()
            for key, record in links.items()
            if str(getattr(record, "path", "") or "").strip()
        }

    def _wire_processing_defaults(self) -> None:
        """Give saved Sync/AOI defaults real new-run consumers (plan steps 4-5).

        Sync: recordings without a saved per-recording settings row fall back
        to the saved application defaults; saved rows always win.  AOI: the
        run-settings form is prefilled once while it is fresh — operator
        edits afterwards are never overwritten by page/source switches.
        """
        from hmet_analyzer.application.dto.sync_preview import SyncPreviewSettingsView

        def default_sync_settings() -> SyncPreviewSettingsView:
            # Read the LIVE preference object so an applied settings change
            # takes effect for the next unsaved recording without a restart.
            sync_prefs = self.app_preferences.sync
            return SyncPreviewSettingsView(
                mapping_phase="p0",
                mapping_mode=sync_prefs.mapping_mode,
                # Older Settings pages saved the invalid profile name "full".
                mapping_output_profile=(
                    "standard"
                    if sync_prefs.mapping_output_profile == "full"
                    else sync_prefs.mapping_output_profile
                ),
                enable_cotracker=(
                    sync_prefs.mapping_mode
                    in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=sync_prefs.local_homography_ransac_threshold_norm,
                mast3r_input_size=int(sync_prefs.mast3r_input_size),
                mast3r_precision=str(sync_prefs.mast3r_precision),
            )

        self.sync_preview_controller.default_settings_factory = default_sync_settings

        aoi_prefs = self.app_preferences.aoi
        self.analysis_workspace.aoi_page.set_mapping_v3_defaults(
            coverage_mode=aoi_prefs.coverage_mode,
            spatial_shortlist_max_per_frame=aoi_prefs.spatial_shortlist_max_per_frame,
            matched_score_minimum=aoi_prefs.matched_score_minimum,
            matched_margin_minimum=aoi_prefs.matched_margin_minimum,
        )
        # Operator edits after this point are theirs; saved settings never
        # overwrite them (plan step 5).
        self.analysis_workspace.aoi_page.install_mapping_v3_touch_guard()

    def _save_video_decode_mode(self, mode: VideoDecodeMode) -> None:
        """Persist the app-wide decoder preference for the next request."""
        self.video_decoder_config.set_mode(mode)
        self.app_preferences = self.app_preferences.with_video(decode_mode=mode.value)
        saved, error = self.app_settings_service.save_or_keep(self.app_preferences)
        if saved is not None:
            self.app_preferences = saved
            return
        log_event(
            "settings.video_decode_preference_save_failed",
            "Video decode preference could not be persisted",
            level="WARNING",
            mode=mode.value,
            error=error,
        )

    def _setup_routes(self) -> None:
        routes_and_pages = [
            (PrimaryRoute.WELCOME, self.welcome_page),
            (PrimaryRoute.PROJECT, self.project_workspace),
            (PrimaryRoute.ANALYSIS, self.analysis_workspace),
            (PrimaryRoute.RESULTS, self.results_workspace),
            (PrimaryRoute.SETTINGS, self.settings_workspace),
        ]

        for route, page_widget in routes_and_pages:
            idx = self.stack.addWidget(page_widget)
            self.router.register_route(route, idx)

        # Wire settings back button
        if hasattr(self.settings_workspace, "back_requested"):
            self.settings_workspace.back_requested.connect(self.router.return_from_settings)
        elif hasattr(self.settings_workspace, "back_btn"):
            self.settings_workspace.back_btn.clicked.connect(self.router.return_from_settings)
        # Lazy per-project data loads keyed on primary-route entry.
        self.router.route_changed.connect(self._on_primary_route_changed)
        self.router.route_changed.connect(lambda *_routes: self._schedule_visible_gaze())

    def open_existing_project(
        self,
        selected_path: Path,
        *,
        on_opened: Callable[[], None] | None = None,
        on_snapshot_ready: Callable[[object], None] | None = None,
        on_failed: Callable[[str], None] | None = None,
        project_edit_draft: ProjectEditDraft | None = None,
    ) -> bool:
        """Start opening a selected V01 workspace without blocking the GUI thread.

        The flow is event-driven over five real work units — resolve (path
        lookup), prepare (engine/port construction), snapshot (project
        metadata + recordings), home (front-page summary), analysis (initialization) — each announced
        through :meth:`add_project_open_listener` listeners as it starts and
        finishes.  The slow resolve and prepare steps run on the TaskRunner;
        everything that touches QObject wiring, shared state, widgets, or
        routing stays on the GUI thread. ``on_snapshot_ready`` runs when the
        snapshot is active, before the front-page summary finishes; ``on_opened``
        runs after the initial Analysis work and its GUI callbacks have settled.
        """
        seq = self._project_open_seq + 1
        self._project_open_seq = seq
        self._project_open_stage_started_at.clear()
        self._clear_pending_project_open()
        from hmet_analyzer.app.workers.task_submission_scope import TaskSubmissionScope
        scope = TaskSubmissionScope(
            lambda: QTimer.singleShot(0, lambda: self._complete_project_ready(seq, scope)),
            accept_task=lambda task_id: not task_id.startswith("analysis_source_overlay_gaze_tail_"),
        )
        scope.hold("home")
        scope.hold("activation")
        self._project_ready_scope = scope
        self._pending_project_open_callback = on_opened
        self._pending_project_open_snapshot_callback = on_snapshot_ready
        self._pending_project_open_failure_callback = on_failed
        self._pending_project_open_edit_draft = project_edit_draft
        self._project_open_stage_begin(seq, "resolve", 0, QCoreApplication.translate("ApplicationBootstrap", "Resolving project path…"))
        try:
            self.task_runner.submit(
                lambda: locate_v01_project(Path(selected_path)),
                task_id=f"project_open_resolve_{seq}_{uuid4().hex}",
                on_succeeded=lambda _tid, location: self._on_project_location_resolved(
                    seq, location
                ),
                on_failed=lambda tid, error: self._on_project_open_stage_failed(
                    seq, tid, error, QCoreApplication.translate("ApplicationBootstrap", "Resolve project path")
                ),
            )
        except Exception as error:
            failure_callback = self._pending_project_open_failure_callback
            self._clear_pending_project_open()
            self._finish_project_open(seq, False, str(error))
            if failure_callback is not None:
                failure_callback(str(error))
            self.project_controller.error_occurred.emit(
                UserError(
                    code="PROJECT_OPEN_SUBMIT_FAILED",
                    title=QCoreApplication.translate("ApplicationBootstrap", "Cannot open project"),
                    message=str(error),
                    retryable=True,
                )
            )
            return False
        return True

    def _start_queued_download(self, item: Any) -> bool:
        """Start one batch item through the settings controller (the queue never does)."""
        payload = dict(getattr(item, "payload", None) or {})
        target_root = str(payload.get("target_root", "") or "")
        persist = bool(payload.get("persist_download_root", False))
        if getattr(item, "kind", "") == "library":
            return bool(
                self.settings_controller.download_third_party_source(
                    str(payload.get("component_id", "") or ""),
                    target_root=target_root,
                    revision=str(payload.get("revision", "") or ""),
                    persist_download_root=persist,
                )
            )
        return bool(
            self.settings_controller.download_model_asset(
                payload.get("entry"),
                target_root=target_root,
                persist_download_root=persist,
            )
        )

    def _cancel_queued_download(self) -> bool:
        return bool(self.settings_controller.cancel_active_download())

    def shutdown(self, timeout_ms: int = 2000) -> bool:
        """Stop UI-owned playback/segmentation work before closing the app.

        Controllers that own decoders or a long-running task are given a
        chance to cancel first.  The shared task runner remains the final
        arbiter and reports whether every worker stopped within the close
        timeout.  Keeping this orchestration here prevents a hidden AOI page
        from leaving a SAM worker alive after the Welcome page is shown again.
        """
        log_event(
            "application.shutdown_started",
            "Application bootstrap shutdown started",
            level="INFO",
            timeout_ms=timeout_ms,
        )
        batch_ctrl = getattr(self, "recording_batch_controller", None)
        if batch_ctrl is not None and getattr(batch_ctrl, "is_busy", lambda: False)():
            batch_ctrl.cancel_active_batch()
        for controller in (
            self.aoi_controller,
            self.photo_model_controller,
            self.aoi_tracking_controller,
            self.sync_preview_controller,
            self.aoi_frame_controller,
            self.epoch_labeling_controller,
        ):
            shutdown = getattr(controller, "shutdown", None)
            if callable(shutdown):
                shutdown()
        # Before the task runner: a running download is cancelled and no next item starts.
        download_queue = getattr(self, "download_queue", None)
        if download_queue is not None:
            download_queue.shutdown()
        # Stops the local model servers (if any) so no llama-server outlives the app.
        external_mcp = getattr(self, "external_mcp", None)
        if external_mcp is not None:
            external_mcp.shutdown()
        ai_assist = getattr(self, "ai_assist", None)
        if ai_assist is not None:
            ai_assist.shutdown()
        success = self.task_runner.shutdown(timeout_ms=timeout_ms)
        signal_audit = getattr(self, "_signal_audit", None)
        if signal_audit is not None:
            signal_audit.close()
        log_event(
            "application.shutdown_completed" if success else "application.shutdown_incomplete",
            "Application bootstrap shutdown completed" if success else "Application bootstrap shutdown incomplete",
            level="INFO" if success else "ERROR",
            success=success,
        )
        return success
