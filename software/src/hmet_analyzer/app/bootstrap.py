"""Application Bootstrap & Wiring."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4
import numpy as np

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QMessageBox, QStackedWidget

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.workspace_paths import (
    resolve_workspace_root,
    source_app_project_path_map,
)
from hmet_analyzer.app.i18n import LanguageManager
from hmet_analyzer.app.navigation.router import Router
from hmet_analyzer.app.pages.analysis.analysis_workspace import AnalysisWorkspace
from hmet_analyzer.app.pages.analysis.aoi_page import MappingAvailabilityState
from hmet_analyzer.app.pages.project.project_workspace import ProjectWorkspace
from hmet_analyzer.app.pages.results.results_workspace import ResultsWorkspace
from hmet_analyzer.app.pages.review.review_workspace import ReviewWorkspace
from hmet_analyzer.app.pages.settings.settings_workspace import SettingsWorkspace
from hmet_analyzer.app.pages.welcome.welcome_page import WelcomePage
from hmet_analyzer.app.state.app_state import AppSessionState
from hmet_analyzer.app.state.project_context import ProjectContextManager
from hmet_analyzer.app.controllers.project_controller import ProjectController
from hmet_analyzer.app.controllers.analysis_controller import AnalysisController
from hmet_analyzer.app.controllers.create_project_controller import CreateProjectController
from hmet_analyzer.app.pages.project.batch_preview_dialog import BatchPreviewDialog
from hmet_analyzer.app.workers.task_runner import TaskRunner
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID, StepState
from hmet_analyzer.application.dto.review import (
    EventItemView,
    FixationReviewCommitRequest,
    GazeSampleView,
    PublishReviewSessionRequest,
)
from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.dto.project import (
    BatchImportSummaryView,
    CreateProjectDraft,
    ImportRequest,
    ProjectEditDraft,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.qsettings_preferences_store import (
    QSettingsAppPreferencesStore,
)
from hmet_analyzer.infrastructure.v01.model_import_adapter import V01ModelImportAdapter
from hmet_analyzer.application.services.app_settings_service import AppSettingsService
from hmet_analyzer.application.services.hardware_info_service import probe_hardware
from hmet_analyzer.app.controllers.settings_controller import SettingsController
from hmet_analyzer.infrastructure.v01.cancellation_adapter import V01CancellationBridge
from hmet_analyzer.infrastructure.v01.data_adapter import V01DataAdapter
from hmet_analyzer.infrastructure.v01.engine_factory import create_engine
from hmet_analyzer.infrastructure.v01.import_adapter import V01ImportAdapter
from hmet_analyzer.infrastructure.v01.project_adapter import V01ProjectAdapter
from hmet_analyzer.infrastructure.v01.event_adapter import V01EventAdapter
from hmet_analyzer.infrastructure.v01.event_export_adapter import V01EventExportAdapter
from hmet_analyzer.application.services.event_batch_service import EventBatchService
from hmet_analyzer.application.services.current_results_export_service import CurrentResultsExportService
from hmet_analyzer.application.services.analysis_pipeline_service import AnalysisPipelineService
from hmet_analyzer.infrastructure.v01.event_batch_adapter import EventBatchAdapter
from hmet_analyzer.infrastructure.v01.preprocessing_adapter import V01PreprocessingAdapter
from hmet_analyzer.infrastructure.v01.project_notes_adapter import V01ProjectNotesAdapter
from hmet_analyzer.infrastructure.v01.sync_preview_adapter import V01SyncPreviewAdapter
from hmet_analyzer.infrastructure.v01.analysis_source_adapter import V01AnalysisSourceAdapter
from hmet_analyzer.infrastructure.v01.summary_recording_adapter import V01SummaryRecordingAdapter
from hmet_analyzer.infrastructure.v01.recording_management_adapter import V01RecordingManagementAdapter
from hmet_analyzer.infrastructure.v01.epoch_adapter import V01EpochAdapter
from hmet_analyzer.infrastructure.v01.gps_adapter import V01GpsAdapter
from hmet_analyzer.infrastructure.v01.marker_adapter import V01MarkerAdapter
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.domain.manifests import RecordingManifest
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
from hmet_analyzer.infrastructure.v01.current_results_export_adapter import V01CurrentResultsExportAdapter
from hmet_analyzer.infrastructure.v01.statistics_adapter import V01StatisticsAdapter
from hmet_analyzer.app.controllers.aoi_controller import AoiController
from hmet_analyzer.app.controllers.aoi_mapping_dispatch import dispatch_page6_aoi_mapping
from hmet_analyzer.app.controllers.recording_batch_controller import RecordingBatchController
from hmet_analyzer.infrastructure.v01.recording_batch_adapter import V01RecordingBatchAdapter
from hmet_analyzer.app.controllers.aoi_tracking_controller import AoiTrackingController
from hmet_analyzer.app.controllers.aoi_frame_controller import AoiFrameController
from hmet_analyzer.app.controllers.event_gaze_buffer import (
    EventGazePlaybackContext,
    EventGazeWindowBuffer,
    EventGazeWindowRequest,
)
from hmet_analyzer.app.pages.analysis.aoi_scope_dialog import AoiScopeDialog
from hmet_analyzer.app.pages.analysis.aoi_review_page import FIXATION_REVIEW_OPERATIONS
from hmet_analyzer.app.controllers.review_controller import ReviewController
from hmet_analyzer.app.controllers.statistics_controller import StatisticsController
from hmet_analyzer.app.controllers.summary_recording_controller import SummaryRecordingController
from hmet_analyzer.infrastructure.v01.workspace_locator import locate_v01_project
from hmet_analyzer.infrastructure.logging.logger import (
    log_event,
    set_log_context,
)
from hmet_analyzer.infrastructure.observability.review_playback_perf import (
    ReviewPlaybackMetrics,
)
from hmet_analyzer.infrastructure.logging.qt import install_signal_audit


# Page7's pending queue and its batch execution stay reserved for the legacy
# object-level edits.  The four fixation decision operations are staged by the
# L1 confirmation and are executed by the L2 publish, so they must never enter
# the queue UI or a manually launched Review batch.
PAGE7_EXECUTABLE_REVIEW_OPERATIONS = frozenset({"UNASSIGN", "REBUILD"})


def _is_page7_executable_review_draft(draft: object) -> bool:
    """Return whether a persisted draft belongs in the Page7 pending queue."""
    operation = str(getattr(draft, "operation", "") or "").strip().upper()
    return operation in PAGE7_EXECUTABLE_REVIEW_OPERATIONS


@dataclass(frozen=True)
class ProjectOpenStageEvent:
    """One staged work unit of the existing-project open flow.

    ``completed``/``total`` count *stages*, not seconds: each stage is one
    unit of real work with its own completion event, so the ratio never
    invents a time estimate.  ``kind`` is ``"progress"`` while the flow is
    running and ``"finished"`` once it ends; a finished event carries the
    outcome and is always the last event for its ``seq``.
    """

    seq: int
    kind: str  # "progress" | "finished"
    completed: int = 0
    total: int = 4
    stage_text: str = ""
    success: bool | None = None
    error_message: str = ""


def _log_analysis_overlay_event(event: str, level: str = "INFO", **details: Any) -> None:
    """Diagnostic lifecycle event for the analysis source overlay; never raises."""
    try:
        log_event(event, level=level, **details)
    except Exception:
        pass


def _overlay_count(value: Any) -> int:
    """Length of an already-materialized row sequence, or 0 when unknown."""
    try:
        return len(value)
    except Exception:
        return 0


class ApplicationBootstrap:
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
        saved_language = self.app_preferences.general.ui_language
        if saved_language and saved_language != self.language_manager.language.value:
            self.language_manager.set_language(saved_language)
        self.video_decoder_config = VideoDecoderConfig(
            self.app_preferences.video.decode_mode
        )
        self.video_decoder_status = VideoDecodeStatusStore()
        self.state = AppSessionState()
        self.project_context = ProjectContextManager()
        self._report_startup_progress(0.05, "初始化会话状态")
        t_engine_start = perf_counter()
        self.engine = create_engine(
            self.workspace_root,
            model_asset_overrides=self._model_asset_overrides(),
        )
        self.project_port = V01ProjectAdapter(self.engine)
        self.import_port = V01ImportAdapter(self.engine)
        self.data_port = V01DataAdapter(self.engine)
        self.summary_recording_port = V01SummaryRecordingAdapter(self.engine)
        self.recording_management_port = V01RecordingManagementAdapter(self.engine)
        engine_init_ms = round((perf_counter() - t_engine_start) * 1000.0, 2)
        self._report_startup_progress(0.18, "初始化数据引擎")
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
        self._report_startup_progress(0.40, "初始化分析服务")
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
        self._analysis_source_context_cache: dict[
            tuple[str, str, str], tuple[object, tuple[EventItemView, ...], tuple[object, ...]]
        ] = {}
        # Epoch's shared Review controller emits events without ownership on
        # EventItemView. Keep the active request lineage here so only the
        # selected project/recording/run/source can publish to its timeline.
        self._epoch_timeline_events_request: tuple[str, str, str, str] | None = None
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
        self.welcome_page = WelcomePage(
            project_path_map_file=project_path_map,
            repository_root=(self.workspace_root.parent if project_path_map else None),
        )
        self.project_workspace = ProjectWorkspace()
        self.analysis_workspace = AnalysisWorkspace(language_manager=self.language_manager)
        self.review_workspace = ReviewWorkspace()
        self.results_workspace = ResultsWorkspace()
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
        self.settings_workspace = SettingsWorkspace(
            self.language_manager,
            controller=self.settings_controller,
            video_decode_config=self.video_decoder_config,
            video_decode_status=self.video_decoder_status,
            video_decode_mode_changed=self._save_video_decode_mode,
            hardware_probe=self._probe_and_cache_hardware,
            engine_storage_path=str(self.workspace_root),
            model_import_catalog_loader=self.model_import_port.load_catalog,
        )
        self._wire_resolver_stem_provider()
        self._wire_hardware_cache()
        workspaces_init_ms = round((perf_counter() - t_workspaces_start) * 1000.0, 2)
        self._report_startup_progress(0.62, "创建页面工作区")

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
        self._report_startup_progress(0.72, "连接数据链路")
        t_audit_start = perf_counter()
        self._signal_audit = install_signal_audit(
            {
                "router": self.router,
                "project_context": self.project_context,
                "language_manager": self.language_manager,
                "welcome_page": self.welcome_page,
                "project_workspace": self.project_workspace,
                "analysis_workspace": self.analysis_workspace,
                "review_workspace": self.review_workspace,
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
        """Refresh the registered page tree after a software language change."""
        self.language_manager.apply_to(self.stack)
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
        # ResultsWorkspace inherits StatisticsWorkspace, so the provider
        # attribute lands directly on the results instance.
        self.results_workspace.default_export_root_provider = export_root_provider

        def basemap_root_provider() -> str:
            return getattr(self.app_preferences.general, "gps_basemap_root", "")

        if hasattr(self.analysis_workspace, "gps_epoch_page") and hasattr(
            self.analysis_workspace.gps_epoch_page, "set_basemap_root_provider"
        ):
            self.analysis_workspace.gps_epoch_page.set_basemap_root_provider(
                basemap_root_provider
            )

    def _probe_and_cache_hardware(self):
        """Probe once and persist the snapshot to the runtime folder.

        Used as the settings workspace's hardware probe: manual refreshes
        and the first-launch automatic probe both land here, so a successful
        probe always refreshes the cache.  A failed probe raises into the
        workspace worker, which keeps the previous (cached) values visible.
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
        the result renders + caches when it arrives.  Later launches read
        the cached snapshot instantly and annotate it as cached.
        """
        from hmet_analyzer.application.services.hardware_info_service import (
            hardware_cache_path,
            load_hardware_snapshot_cache,
        )

        cached = load_hardware_snapshot_cache(hardware_cache_path(self.workspace_root))
        if cached is not None:
            self.settings_workspace.show_cached_hardware(cached)
            return
        self.settings_workspace.auto_refresh_hardware_when_unprobed()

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
        from headgaze_v01.application.gaze_transfer_service import GazeTransferService

        engine = self.engine

        def stems_provider() -> tuple[str, ...]:
            video = self.app_preferences.video
            if not video.auto_discover_external_video:
                return ()
            return video.external_video_names

        self.analysis_source_service = engine.analysis_source_service
        self.analysis_source_service.external_video_stems_provider = stems_provider
        engine.sync_preview_service.external_video_stems_provider = stems_provider
        engine.video_sync_service.external_video_stems_provider = stems_provider
        engine.action_dataset_materializer.external_video_stems_provider = (
            stems_provider
        )
        GazeTransferService.external_video_stems_provider = staticmethod(
            stems_provider
        )

        # Plan §4.2 display label: the discovered external video is titled
        # with the configured label in the sync surfaces; file identity is
        # untouched (the descriptor keeps the real file name and hash).
        def label_provider() -> str:
            return self.app_preferences.video.external_video_label

        engine.video_sync_service.external_video_label_provider = label_provider

        # Plan §4.2 dry run: read-only discovery preview against any
        # directory using the SAVED rule (live preferences).  It never saves
        # bindings, recomputes or publishes sources.
        from hmet_analyzer.application.dto.settings import (
            ExternalVideoProbeResultView,
            ExternalVideoProbeRowView,
        )
        from hmet_analyzer.application.dto.app_preferences import normalize_video_names
        from headgaze_v01.application.media_resolver import (
            describe_external_video_candidates,
        )

        def external_video_probe(
            directory: str, names: tuple[str, ...] | None = None
        ) -> ExternalVideoProbeResultView:
            video = self.app_preferences.video
            if not video.auto_discover_external_video:
                return ExternalVideoProbeResultView(
                    status="DISABLED",
                    message="自动发现外部视频已关闭；只有显式绑定的媒体可用。",
                )
            trimmed = str(directory or "").strip()
            probe_dir = Path(trimmed) if trimmed else None
            if probe_dir is None or not probe_dir.is_dir():
                return ExternalVideoProbeResultView(
                    status="INVALID_DIRECTORY",
                    message="目录不存在或不可访问。",
                )
            # Draft-aware: the dry run previews exactly the names currently
            # typed into the field, cleaned like the save path cleans them.
            stems = (
                normalize_video_names(names)
                if names is not None
                else video.external_video_names
            )
            matches = describe_external_video_candidates(probe_dir, stems)
            rows = tuple(
                ExternalVideoProbeRowView(
                    stem=match.stem, location=match.location, path=str(match.path)
                )
                for match in matches
            )
            if not matches:
                return ExternalVideoProbeResultView(
                    status="NOT_FOUND",
                    message="未找到候选（已尝试：{}）。".format(
                        ", ".join(stems) if stems else "（列表为空）"
                    ),
                )
            distinct = {row.path.lower() for row in rows}
            if len(distinct) > 1:
                return ExternalVideoProbeResultView(
                    status="AMBIGUOUS",
                    message="发现多个不同候选，需要显式绑定，不会自动取第一个。",
                    rows=rows,
                )
            return ExternalVideoProbeResultView(
                status="FOUND", message="找到唯一候选。", rows=rows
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
        if hasattr(self.analysis_workspace, "gps_epoch_page") and hasattr(
            self.analysis_workspace.gps_epoch_page, "set_basemap_root_provider"
        ):
            self.analysis_workspace.gps_epoch_page.set_basemap_root_provider(
                lambda: committed.general.gps_basemap_root
            )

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

    def _model_asset_overrides(self) -> dict:
        """Project the saved model-import links into resolver overrides.

        Read once at engine assembly (settings plan §5.4): only entries with
        ``sha256_verified=True`` reach the runtime, and nothing here writes
        environment variables — a moved file surfaces as that checkpoint
        missing instead of silently falling back to the bundled default.
        """
        from headgaze_v01.application.model_asset_import_service import (
            verified_link_paths,
        )

        try:
            links = dict(self.app_preferences.model_import.links or {})
        except AttributeError:
            # An older in-memory payload without the additive group.
            return {}
        return verified_link_paths(links)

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
            # The sync DTO stores the phase lowercase ("p0"/"p2"); the saved
            # preference keeps the display form ("P0"/"P2").
            sync_prefs = self.app_preferences.sync
            return SyncPreviewSettingsView(
                mapping_phase=sync_prefs.mapping_phase.lower(),
                mapping_mode=sync_prefs.mapping_mode,
                mapping_output_profile=sync_prefs.mapping_output_profile,
                enable_cotracker=(
                    sync_prefs.mapping_mode
                    in {"visual_control_cotracker", "legacy_anchor_tracking"}
                ),
                local_homography_ransac_threshold_norm=sync_prefs.local_homography_ransac_threshold_norm,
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
            (PrimaryRoute.REVIEW, self.review_workspace),
            (PrimaryRoute.RESULTS, self.results_workspace),
            (PrimaryRoute.SETTINGS, self.settings_workspace),
        ]

        for route, page_widget in routes_and_pages:
            idx = self.stack.addWidget(page_widget)
            self.router.register_route(route, idx)

        # Wire settings back button
        if hasattr(self.settings_workspace, "back_btn"):
            self.settings_workspace.back_btn.clicked.connect(self.router.return_from_settings)
        # Lazy per-project data loads keyed on primary-route entry.
        self.router.route_changed.connect(self._on_primary_route_changed)

    def _setup_project_flow(self) -> None:
        workspace = self.project_workspace
        controller = self.project_controller
        workspace.create_project_requested.connect(controller.create_project)
        # A real submission leaves the create form through the success path,
        # so any pending "cancel back to selection" target is void from here.
        workspace.create_project_requested.connect(
            lambda _payload: workspace.consume_creation_return_to_selection()
        )
        workspace.quick_check_requested.connect(
            self.create_project_controller.quick_check
        )
        self.create_project_controller.quick_check_completed.connect(
            self._show_batch_preview
        )
        self.create_project_controller.progress_changed.connect(
            self._update_batch_progress
        )
        self.create_project_controller.error_occurred.connect(
            self._show_batch_import_error
        )
        self.create_project_controller.batch_completed.connect(
            self._batch_import_completed
        )
        workspace.import_page.inspect_requested.connect(controller.inspect_source)
        workspace.import_page.import_requested.connect(self._start_import)
        workspace.import_page.cancel_requested.connect(controller.cancel_task)
        workspace.import_page.retry_requested.connect(controller.retry_import)
        workspace.recordings_page.recording_selected.connect(
            self._select_recording
        )
        workspace.project_switch_requested.connect(self.switch_project)
        workspace.project_delete_requested.connect(controller.delete_project)
        workspace.project_rename_requested.connect(controller.rename_project)
        workspace.project_edit_requested.connect(self._show_project_edit)
        workspace.project_edit_submitted.connect(self._submit_project_edit)
        controller.project_edit_completed.connect(self._project_edit_completed)

        controller.project_created.connect(self._activate_project)
        controller.project_opened.connect(self._activate_project)
        controller.project_open_failed.connect(self._on_project_open_failed)
        controller.inspection_completed.connect(
            workspace.import_page.set_inspection_results
        )
        controller.recordings_updated.connect(self._on_project_recordings_updated)
        # Summary uses its own source-aware read model.  Legacy recordings
        # continue feeding the rest of the analysis shell through the line
        # above, while this controller owns all management/import intents.
        self.summary_recording_controller.summary_loaded.connect(
            lambda view: self.analysis_workspace.set_summary_recordings(view.recordings)
        )
        # Front-page readiness is the last stage of the existing-project open
        # flow; the controller's own generation/project guards decide whether
        # this signal belongs to the current load.
        self.summary_recording_controller.summary_loaded.connect(
            self._on_home_ready
        )
        # The heavy analysis-snapshot tier is held behind the staged open's
        # summary read; submit it as soon as that read releases the GIL.
        self.summary_recording_controller.summary_loaded.connect(
            lambda _view: self._flush_deferred_heavy_snapshot()
        )
        self.summary_recording_controller.error_occurred.connect(
            self._on_home_load_failed
        )
        self.summary_recording_controller.discovery_loaded.connect(
            self.analysis_workspace.summary_page.show_import_discovery
        )
        self.summary_recording_controller.deletion_preview_loaded.connect(
            self.analysis_workspace.summary_page.show_deletion_preview
        )
        self.summary_recording_controller.source_artifact_inventory_loaded.connect(
            self.analysis_workspace.summary_page.show_source_artifact_inventory
        )
        self.summary_recording_controller.operation_started.connect(
            self.analysis_workspace.summary_page.set_management_operation_started
        )
        self.summary_recording_controller.operation_failed.connect(
            self.analysis_workspace.summary_page.set_management_operation_failed
        )
        self.summary_recording_controller.operation_succeeded.connect(
            self._on_summary_operation_succeeded
        )
        self.summary_recording_controller.error_occurred.connect(
            self.analysis_workspace.summary_page.set_summary_error
        )
        self.analysis_workspace.summary_page.edit_requested.connect(
            self._show_summary_management
        )
        self.analysis_workspace.summary_page.recording_delete_menu_requested.connect(
            self._prepare_summary_recording_delete
        )
        self.analysis_workspace.summary_page.import_directory_requested.connect(
            self._discover_summary_imports
        )
        self.analysis_workspace.summary_page.import_candidate_requested.connect(
            self._start_summary_import
        )
        self.analysis_workspace.summary_page.delete_sources_requested.connect(
            self._delete_summary_sources
        )
        self.analysis_workspace.summary_page.delete_recording_requested.connect(
            self._delete_summary_recording
        )
        self.analysis_workspace.summary_page.source_artifact_inventory_requested.connect(
            self._load_summary_source_artifacts
        )
        self.analysis_workspace.summary_page.delete_artifacts_requested.connect(
            self._delete_summary_artifacts
        )
        self.analysis_workspace.summary_page.empty_project_trash_requested.connect(
            self._empty_summary_trash
        )
        self.analysis_workspace.summary_page.cancel_import_requested.connect(
            controller.cancel_task
        )
        controller.progress_changed.connect(
            self.analysis_workspace.summary_page.set_import_progress
        )
        controller.task_state_changed.connect(
            self.analysis_workspace.summary_page.set_import_task_state
        )
        controller.task_failed.connect(
            self.analysis_workspace.summary_page.set_import_error
        )
        self.analysis_workspace.summary_page.recording_selected.connect(
            self._select_recording
        )
        controller.projects_updated.connect(self._show_project_selection)
        controller.progress_changed.connect(workspace.import_page.set_progress)
        controller.task_state_changed.connect(workspace.import_page.set_task_state)
        controller.task_failed.connect(self._show_project_task_error)
        controller.task_cancelled.connect(
            lambda task_id: self.analysis_workspace.summary_page.set_import_task_state(
                task_id, TaskState.CANCELLED
            )
        )
        controller.import_completed.connect(self._on_summary_import_completed)
        self.project_context.context_changed.connect(self._sync_project_context)

    def _setup_statistics_flow(self) -> None:
        page = self.results_workspace
        controller = self.statistics_controller
        page.bind_statistics_controller(controller)
        page.participant_selected.connect(self._load_statistics_sources)
        page.recording_sources_retry_requested.connect(
            self._retry_statistics_sources
        )
        page.analysis_source_changed.connect(self._set_analysis_source)
        page.recipe_save_requested.connect(controller.save_dataset_recipe)
        page.recipe_validate_requested.connect(controller.validate_dataset_recipe)
        page.dataset_create_requested.connect(controller.materialize_dataset)
        page.dataset_preview_requested.connect(controller.load_dataset_preview_request)
        page.dataset_export_requested.connect(controller.export_dataset_request)
        page.epoch_navigation_requested.connect(self._navigate_to_epoch_labeling)
        self.analysis_workspace.epoch_labeling_page.statistics_navigation_requested.connect(
            self._navigate_to_statistics_from_epoch
        )
        controller.dataset_materialized.connect(self._load_statistics_dataset_summary)
        controller.dataset_summaries_loaded.connect(self._load_latest_statistics_recipe)
        controller.dataset_recipes_loaded.connect(self._load_latest_statistics_recipe)
        controller.error_occurred.connect(self._show_statistics_error)

    def _navigate_to_epoch_labeling(self) -> None:
        """Switch to Analysis workspace and open Epoch Labeling subpage."""
        if hasattr(self, "analysis_workspace"):
            self.analysis_workspace.switch_sub_page(6)
        if hasattr(self, "router"):
            self.router.navigate(PrimaryRoute.ANALYSIS)

    def _navigate_to_statistics_from_epoch(self) -> None:
        """Refresh the active project's source catalog, then open Results."""
        project_id = str(self.state.active_project_id or "").strip()
        if project_id:
            self.statistics_controller.set_context(project_id)
            self.results_workspace.begin_recording_sources_loading()
            self._load_project_statistics_sources(project_id)
        self.router.navigate(PrimaryRoute.RESULTS)

    def _load_statistics_dataset_summary(self, dataset_view) -> None:
        """Refresh Page9 counts from the committed manifest after materialize."""

        dataset = getattr(dataset_view, "dataset", dataset_view)
        project_id = str(getattr(dataset, "project_id", "") or "")
        dataset_id = str(getattr(dataset, "dataset_id", "") or "")
        if project_id and dataset_id:
            self.statistics_controller.load_dataset_summary(project_id, dataset_id)

    def _load_latest_statistics_recipe(self, summaries) -> None:
        """Restore the latest saved recipe after a project is reopened."""

        values = tuple(summaries or ())
        if not values:
            return
        summary = values[0]
        summary = getattr(summary, "recipe", None) or getattr(summary, "summary", None) or summary
        project_id = str(getattr(summary, "project_id", "") or "")
        recipe_id = str(getattr(summary, "recipe_id", "") or "")
        revision_id = str(
            getattr(summary, "recipe_revision_id", None)
            or getattr(summary, "revision_id", "")
            or ""
        )
        if project_id and recipe_id and revision_id:
            self.statistics_controller.load_dataset_recipe(
                project_id,
                recipe_id,
                revision_id,
            )

    def _load_statistics_sources(self, participant_id: str) -> None:
        project_id = self.state.active_project_id
        # Page9 is project-scoped: recording inclusion must show every
        # recording in the active project.  The old participant callback
        # reloaded only the first participant and hid the remaining rows.
        # Keep the signal for legacy callers, but always reload the project
        # catalog when it is emitted.
        if project_id:
            self.statistics_controller.set_context(project_id)
            self.results_workspace.begin_recording_sources_loading()
            self._load_project_statistics_sources(project_id)

    def _retry_statistics_sources(self) -> None:
        """Retry the project-wide source check from the visible Page9 state."""

        project_id = self.state.active_project_id
        if not project_id:
            return
        self.statistics_controller.set_context(project_id)
        self.results_workspace.begin_recording_sources_loading()
        self._load_project_statistics_sources(project_id)

    def _load_project_statistics_sources(self, project_id: str):
        """Track project-source errors without misclassifying other Statistics errors."""
        try:
            handle = self.statistics_controller.load_project_recording_sources(project_id)
        except Exception as error:
            self.results_workspace.set_recording_sources_error(str(error))
            return None
        if handle is not None:
            handle.signals.failed.connect(
                self.results_workspace.recording_sources_task_failed
            )
        return handle

    def _on_primary_route_changed(self, _old_route: str, new_route: str) -> None:
        """Load the project-wide statistics sources on first Results entry.

        The scan is a multi-second read over every recording; running it in
        the project-open burst starved the GUI thread during the exact
        window the user starts switching pages.  Results owns its loading
        state (``begin_recording_sources_loading``) so a lazy start is
        indistinguishable from the previous eager one there.
        """
        if new_route != str(PrimaryRoute.RESULTS):
            return
        project_id = self.state.active_project_id
        if not project_id or self._statistics_sources_loaded_project == project_id:
            return
        self._statistics_sources_loaded_project = project_id
        self.statistics_controller.set_context(project_id)
        self.results_workspace.begin_recording_sources_loading()
        self._load_project_statistics_sources(project_id)

    def _show_statistics_error(self, error) -> None:
        # Keep the Results route non-modal for validation/configuration errors;
        # the page displays the actionable message in its validation area.
        self.results_workspace.validation_label.setText(getattr(error, "message", str(error)))

    def _create_project_backend(self, workspace_root: Path):
        engine = create_engine(Path(workspace_root).resolve())
        return V01ProjectAdapter(engine), V01ImportAdapter(engine)

    def _show_project_edit(self, project_id: str) -> None:
        """Open the existing project form populated from the current V01 backend."""
        try:
            project = self.project_port.get_project(project_id)
        except UserError as error:
            self.project_controller.error_occurred.emit(error)
            return
        self.project_workspace.overview_page.load_edit_project(project, self.workspace_root)
        self.project_workspace.show_creation_form()

    def _submit_project_edit(self, draft: ProjectEditDraft) -> None:
        """Coordinate project edit submission.

        If a source folder was provided, run the same quick-check/preview
        pipeline used by create so the changed source is inspected before
        anything is written.  Metadata-only edits are applied directly.
        """
        self._pending_edit_draft = draft
        if draft.source_parent is not None and str(draft.source_parent).strip():
            create_draft = CreateProjectDraft(
                name=draft.name,
                description=draft.description,
                analysis_root=draft.destination_workspace_root,
                adapter_id=draft.adapter_id,
                source_parent=draft.source_parent,
                project_id=draft.project_id,
                storage_mode=self._existing_project_storage_mode(draft.project_id),
            )
            self.create_project_controller.quick_check(create_draft)
            return
        self.project_controller.apply_project_edit(draft)

    def _existing_project_storage_mode(self, project_id: str) -> str:
        """Preserve a uniformly relative-linked project's import mode on edit."""
        try:
            project_recordings = self.engine.store.project_path(project_id) / "recordings"
            manifests = sorted(
                project_recordings.glob("*/manifest.json"),
                key=lambda path: path.parent.name.casefold(),
            )
            if not manifests:
                return "copy_all"
            modes: set[str] = set()
            for path in manifests:
                model = self.engine.store.read_json_model(
                    path, RecordingManifest
                )
                modes.add(model.source_summary.storage_mode)
            return "relative_link" if modes == {"relative_link"} else "copy_all"
        except Exception:
            # Metadata edits and legacy source re-imports must remain usable
            # even if one old recording manifest is malformed.
            return "copy_all"

    def _project_edit_completed(self, result) -> None:
        """Rebind when a project moved, then reopen the same project."""
        self._pending_edit_draft = None
        if getattr(result, "moved", False):
            self._rebind_backend(getattr(result, "workspace_root"))
        self.project_controller.open_project(result.project_id)
        self.project_workspace.show_creation_form()
        self.router.navigate(PrimaryRoute.PROJECT)

    def _remember_created_project(self, project) -> None:
        """Record a freshly created/imported project in the Welcome recents."""
        # Recents must never break import completion.
        started_at = perf_counter()
        try:
            project_path = getattr(project, "project_path", None)
            if not project_path:
                raise ValueError("The project view did not include its project path")
            project_dir = Path(project_path)
        except Exception as error:  # noqa: BLE001
            log_event(
                "project.recent_register_failed",
                "Could not resolve a created project directory for recents",
                level="WARNING",
                project_id=str(getattr(project, "project_id", "")),
                error=str(error),
            )
            log_event(
                "project.open_transition_timing",
                "Project open transition stage finished",
                level="INFO",
                stage="recent_registration",
                elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
                success=False,
            )
            return
        self.welcome_page.remember_opened_project(project_dir)
        log_event(
            "project.open_transition_timing",
            "Project open transition stage finished",
            level="INFO",
            stage="recent_registration",
            elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
            success=True,
        )

    def _show_batch_preview(self, draft, preview) -> None:
        if getattr(preview, "hierarchy_ambiguous", False):
            prompt = QMessageBox(self.project_workspace)
            prompt.setIcon(QMessageBox.Icon.Question)
            prompt.setWindowTitle("选择录制目录层级")
            prompt.setText(
                "所选文件夹本身包含录制数据，且其中还有子文件夹。请选择导入层级。"
            )
            prompt.setInformativeText(
                "请选择要导入当前文件夹本身，还是其中的子 recording。"
                if getattr(draft, "project_id", None)
                else (
                    "作为一个 recording 导入时，projects 会放在当前文件夹的上一级；"
                    "作为批次目录导入时，projects 会和子录制文件夹同级。"
                )
            )
            single_button = prompt.addButton(
                "所选文件夹是一条 recording", QMessageBox.ButtonRole.AcceptRole
            )
            batch_button = prompt.addButton(
                "子文件夹是 recordings 批次", QMessageBox.ButtonRole.ActionRole
            )
            cancel_button = prompt.addButton(
                "取消", QMessageBox.ButtonRole.RejectRole
            )
            prompt.exec()
            chosen = prompt.clickedButton()
            if chosen is cancel_button or chosen is None:
                return
            if chosen is batch_button:
                if not getattr(draft, "project_id", None):
                    draft = replace(draft, analysis_root=preview.parent_dir)
                preview = replace(
                    preview,
                    groups=preview.alternate_groups,
                    hierarchy_ambiguous=False,
                    alternate_groups=(),
                )
            elif chosen is single_button:
                preview = replace(
                    preview,
                    hierarchy_ambiguous=False,
                    alternate_groups=(),
                )
        dialog = BatchPreviewDialog(draft, preview, self.project_workspace)
        dialog.import_confirmed.connect(
            lambda: self.create_project_controller.start_import(
                draft,
                preview,
                existing_project_id=getattr(draft, "project_id", None),
            )
        )
        self.batch_preview_dialog = dialog
        dialog.open()

    def _update_batch_progress(self, group_name: str, percent: float) -> None:
        if self.batch_preview_dialog is not None:
            self.batch_preview_dialog.set_progress(group_name, percent)

    def _show_batch_import_error(self, message: str) -> None:
        """Show create/import errors in the currently active project surface."""
        dialog = self.batch_preview_dialog
        if dialog is None:
            self.project_workspace.overview_page.validation_label.setText(
                f"Project creation failed: {message}"
            )
            return
        dialog.set_finished(f"Import failed: {message}", success=False)

    def _batch_import_completed(self, project, summary) -> None:
        if self.batch_preview_dialog is None:
            return
        dialog = self.batch_preview_dialog
        draft = dialog.draft
        project_edit_draft = self._pending_edit_draft

        if summary.all_failed:
            # No group imported successfully. Keep the project available for a
            # retry, but leave it closed so recheck-only failures are not
            # presented as a successful project open.
            message_parts = [
                "Import incomplete — no recordings were created.",
                f"Project '{project.name}' was created but is empty.",
            ]
            if summary.failed_groups:
                message_parts.extend(("", "Failed groups:", _format_batch_errors(summary)))
            if summary.recheck_failures:
                message_parts.extend(("", "Groups blocked by re-inspection:"))
                details = dict(summary.recheck_failure_details)
                for name in summary.recheck_failures:
                    reason = details.get(
                        name, "Source could not be re-inspected after confirmation."
                    )
                    message_parts.append(f"• {name}: {reason}")
            message = "\n".join(message_parts)
            dialog.set_finished(message, success=False)
            # Don't auto-accept; let user read and decide
            self.batch_preview_dialog = None
            QTimer.singleShot(0, lambda created=project: self._remember_created_project(created))
            if project_edit_draft is not None:
                task_id = f"project_import_edit_{uuid4().hex}"

                def update_project_metadata() -> None:
                    project_port, _import_port = self._create_project_backend(
                        Path(draft.analysis_root)
                    )
                    project_port.update_project(
                        project_edit_draft.project_id,
                        name=project_edit_draft.name,
                        description=project_edit_draft.description,
                    )

                def metadata_updated(_task_id: str, _result: object) -> None:
                    if self._pending_edit_draft is project_edit_draft:
                        self._pending_edit_draft = None

                def metadata_update_failed(_task_id: str, error: object) -> None:
                    detail = str(getattr(error, "message", None) or error)
                    dialog.set_finished(
                        f"{message}\n\n项目资料更新失败：{detail}",
                        success=False,
                    )

                try:
                    self.task_runner.submit(
                        update_project_metadata,
                        task_id=task_id,
                        on_succeeded=metadata_updated,
                        on_failed=metadata_update_failed,
                    )
                except Exception as error:  # noqa: BLE001
                    metadata_update_failed(task_id, error)
            return

        failed_count = len(summary.failed_groups)
        recheck_count = len(summary.recheck_failures)
        parts: list[str] = [
            f"Completed: {len(summary.succeeded_groups)} imported, "
            f"{len(summary.skipped_groups)} skipped.",
        ]
        if failed_count:
            parts.append(f"{failed_count} failed.")
        if recheck_count:
            parts.append(f"{recheck_count} blocked by re-inspection.")
        if failed_count:
            parts.append("")
            parts.append(_format_batch_errors(summary))
        if summary.recheck_failures:
            parts.append("")
            parts.append("Re-inspection blocked:")
            details = dict(summary.recheck_failure_details)
            for name in summary.recheck_failures:
                reason = details.get(
                    name, "Source could not be re-inspected after confirmation."
                )
                parts.append(f"• {name}: {reason}")
        message = "\n".join(parts)
        has_failures = bool(failed_count or recheck_count)
        dialog_result_finished = False

        def snapshot_ready(opened_project) -> None:
            nonlocal dialog_result_finished
            if dialog_result_finished:
                return
            dialog_result_finished = True
            self._finish_batch_import_dialog(
                dialog,
                message,
                success=not has_failures,
                keep_visible=has_failures,
            )
            # Defer settings persistence and Welcome widget rebuilding until
            # after the Overview route has had an event-loop turn to paint.
            QTimer.singleShot(
                0,
                lambda created=opened_project: self._remember_created_project(created),
            )

        def open_failed(error_message: str) -> None:
            nonlocal dialog_result_finished
            if dialog_result_finished:
                return
            dialog_result_finished = True
            open_message = (
                f"{message}\n\n项目打开失败：{error_message}"
            )
            self._finish_batch_import_dialog(
                dialog, open_message, success=False, keep_visible=True
            )

        dialog.set_opening_project()
        project_path = getattr(project, "project_path", None)
        selected_path = Path(project_path) if project_path else Path(draft.analysis_root)
        accepted = self.open_existing_project(
            selected_path,
            on_snapshot_ready=snapshot_ready,
            on_failed=open_failed,
            project_edit_draft=project_edit_draft,
        )
        if not accepted and not dialog_result_finished:
            open_failed("The project open task could not be started.")

    def _finish_batch_import_dialog(
        self,
        dialog: BatchPreviewDialog,
        message: str,
        *,
        success: bool,
        keep_visible: bool,
    ) -> None:
        """Show the batch result after snapshot activation without blocking home load."""
        dialog.set_finished(message, success=success)
        if keep_visible:
            dialog.setModal(False)
            dialog.show()
        else:
            dialog.accept()
        if self.batch_preview_dialog is dialog:
            self.batch_preview_dialog = None

    def add_project_open_listener(self, listener: Callable[[object], None]) -> None:
        """Register a GUI-thread observer for project-open stage events."""
        if callable(listener) and listener not in self._project_open_listeners:
            self._project_open_listeners.append(listener)

    def _notify_project_open(self, event: ProjectOpenStageEvent) -> None:
        """Fan a stage event out to listeners (always called on the GUI thread)."""
        for listener in tuple(self._project_open_listeners):
            try:
                listener(event)
            except Exception as error:
                # A listener failure must never break the open flow itself.
                log_event(
                    "project.open_listener_error",
                    "Project open listener raised",
                    level="WARNING",
                    seq=event.seq,
                    kind=event.kind,
                    listener=repr(getattr(listener, "__qualname__", listener)),
                    error=str(error),
                    error_type=type(error).__name__,
                )

    def _project_open_stage_begin(self, seq: int, stage: str, completed: int, text: str) -> None:
        """Mark a stage as started, announce it, and record its clock."""
        self._project_open_stage_started_at[stage] = perf_counter()
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq, kind="progress", completed=completed, total=5, stage_text=text
            )
        )

    def _project_open_stage_done(self, seq: int, stage: str, completed: int, text: str) -> None:
        """Complete one stage, log its duration, and announce the new count."""
        started = self._project_open_stage_started_at.pop(stage, None)
        if started is not None:
            log_event(
                "project.open_stage_timing",
                "Project open stage finished",
                level="INFO",
                seq=seq,
                stage=stage,
                elapsed_ms=round((perf_counter() - started) * 1000.0, 2),
            )
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq, kind="progress", completed=completed, total=5, stage_text=text
            )
        )

    def _finish_project_open(self, seq: int, success: bool, error_message: str = "") -> None:
        """End the open flow, drop stage clocks, and announce the outcome."""
        self._project_open_stage_started_at.clear()
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq,
                kind="finished",
                completed=5 if success else 0,
                total=5,
                stage_text="项目已就绪" if success else "打开项目失败",
                success=success,
                error_message=error_message,
            )
        )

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
        self._project_open_stage_begin(seq, "resolve", 0, "正在解析项目路径…")
        try:
            self.task_runner.submit(
                lambda: locate_v01_project(Path(selected_path)),
                task_id=f"project_open_resolve_{seq}_{uuid4().hex}",
                on_succeeded=lambda _tid, location: self._on_project_location_resolved(
                    seq, location
                ),
                on_failed=lambda tid, error: self._on_project_open_stage_failed(
                    seq, tid, error, "解析项目路径"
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
                    title="无法打开项目",
                    message=str(error),
                    retryable=True,
                )
            )
            return False
        return True

    def _on_project_location_resolved(self, seq: int, location) -> None:
        """GUI thread: the path resolved; announce and prepare the services."""
        if seq != self._project_open_seq:
            return
        self._project_open_stage_done(seq, "resolve", 1, "正在准备分析服务…")
        self._pending_project_open_id = location.project_id

        edit_draft = self._pending_project_open_edit_draft

        def prepare_bundle():
            bundle = self._build_backend_bundle(Path(location.workspace_root))
            if edit_draft is not None and edit_draft.project_id == location.project_id:
                bundle.project_port.update_project(
                    edit_draft.project_id,
                    name=edit_draft.name,
                    description=edit_draft.description,
                )
            return bundle

        try:
            self.task_runner.submit(
                prepare_bundle,
                task_id=f"project_open_prepare_{seq}_{uuid4().hex}",
                on_succeeded=lambda _tid, bundle: self._on_project_backend_prepared(
                    seq, location, bundle
                ),
                on_failed=lambda tid, error: self._on_project_open_stage_failed(
                    seq, tid, error, "准备分析服务"
                ),
            )
        except Exception as error:
            self._on_project_open_stage_failed(seq, None, error, "准备分析服务")

    def _on_project_backend_prepared(self, seq: int, location, bundle) -> None:
        """GUI thread: ports rebuilt; wire controllers, then load the snapshot."""
        if seq != self._project_open_seq:
            return
        self._project_open_stage_done(seq, "prepare", 2, "正在应用项目服务…")
        apply_started = perf_counter()
        self._apply_backend_bundle(bundle)
        log_event(
            "project.open_transition_timing",
            "Project open transition stage finished",
            level="INFO",
            seq=seq,
            stage="apply",
            elapsed_ms=round((perf_counter() - apply_started) * 1000.0, 2),
        )
        edit_draft = self._pending_project_open_edit_draft
        if (
            edit_draft is not None
            and edit_draft.project_id == location.project_id
            and self._pending_edit_draft is edit_draft
        ):
            self._pending_edit_draft = None
        self._project_open_stage_begin(seq, "snapshot", 2, "正在读取项目元数据…")
        if not self._start_project_open(location.project_id):
            self._finish_project_open(seq, False, "无法提交项目快照读取任务。")

    def _on_project_open_stage_failed(self, seq: int, _task_id: object, error: object, stage_label: str) -> None:
        """GUI thread: any staged failure ends the wait and restores entry."""
        if seq != self._project_open_seq:
            return
        failure_callback = self._pending_project_open_failure_callback
        self._clear_pending_project_open()
        message = str(getattr(error, "message", None) or error)
        self._finish_project_open(seq, False, message)
        if failure_callback is not None:
            failure_callback(message)
        if isinstance(error, UserError):
            self.project_controller.error_occurred.emit(error)
        else:
            self.project_controller.error_occurred.emit(
                UserError(
                    code="PROJECT_OPEN_STAGE_FAILED",
                    title="无法打开项目",
                    message=f"{stage_label}失败：{message}",
                    retryable=True,
                )
            )

    def _on_home_ready(self, summary_view) -> None:
        """GUI thread: summary is ready; finish preparing Analysis before routing."""
        pending_open = (
            self._pending_project_open_id is not None
            and str(getattr(summary_view, "project_id", "") or "")
            == self._pending_project_open_id
        )
        if not pending_open:
            return
        seq = self._project_open_seq
        self._project_open_stage_done(seq, "home", 4, "正在准备分析工作区…")
        self._project_open_stage_begin(seq, "analysis", 4, "正在准备分析工作区…")
        self._flush_deferred_heavy_snapshot()
        scope = self._project_ready_scope
        if scope is not None:
            scope.release("home")

    def _complete_project_ready(self, seq: int, scope) -> None:
        """Expose Analysis only after scoped initialization callbacks are applied."""
        if (seq != self._project_open_seq or scope is not self._project_ready_scope
                or self._pending_project_open_id is None):
            return
        self._project_open_stage_done(seq, "analysis", 5, "项目已就绪")
        self.router.navigate(PrimaryRoute.ANALYSIS)
        callback = self._pending_project_open_callback
        self._clear_pending_project_open()
        self._finish_project_open(seq, True)
        if callback is not None:
            callback()

    def _on_project_epoch_initial_ready(self, project_id, recording_id, generation, error) -> None:
        scope = self._project_ready_scope
        if (scope is not None and project_id == self._pending_project_open_id
                and generation == self._project_ready_epoch_generation
                and recording_id == self.epoch_labeling_controller.current_recording_id):
            scope.release("epoch_initial", error)

    def _on_home_load_failed(self, error: object) -> None:
        """GUI thread: the front-page summary failed while an open is waiting."""
        if self._pending_project_open_id is None:
            return
        if "home" not in self._project_open_stage_started_at:
            # An unrelated summary operation failed; the open flow is not in
            # its home stage, so this error is not its failure.
            return
        seq = self._project_open_seq
        self._clear_pending_project_open()
        message = str(getattr(error, "message", None) or error)
        self._finish_project_open(seq, False, message)

    def _start_project_open(
        self,
        project_id: str,
        *,
        on_opened: Callable[[], None] | None = None,
    ) -> bool:
        """Submit a project snapshot load and route after it is applied."""
        batch_ctrl = getattr(self, "recording_batch_controller", None)
        if batch_ctrl is not None and getattr(batch_ctrl, "is_busy", lambda: False)():
            batch_ctrl.cancel_active_batch()
        self._pending_project_open_id = project_id
        if on_opened is not None:
            self._pending_project_open_callback = on_opened
        try:
            scope = self._project_ready_scope
            if scope is not None:
                scope.run(self.project_controller.open_project_async, project_id)
            else:
                self.project_controller.open_project_async(project_id)
        except Exception as error:
            failure_callback = self._pending_project_open_failure_callback
            self._clear_pending_project_open()
            message = str(getattr(error, "message", None) or error)
            if failure_callback is not None:
                failure_callback(message)
            self.project_controller.error_occurred.emit(
                UserError(
                    code="PROJECT_OPEN_SUBMIT_FAILED",
                    title="无法打开项目",
                    message=message,
                    retryable=True,
                )
            )
            return False
        return True

    def _clear_pending_project_open(self) -> None:
        scope = self._project_ready_scope
        if scope is not None:
            scope.cancel()
        self._project_ready_scope = None
        self._project_ready_epoch_generation = None
        self._deferred_heavy_snapshot = None
        self._pending_project_open_id = None
        self._pending_project_open_callback = None
        self._pending_project_open_snapshot_callback = None
        self._pending_project_open_failure_callback = None
        self._pending_project_open_edit_draft = None

    def _on_project_open_failed(self, _task_id: str, _error: object) -> None:
        """Drop a stale launch callback after an asynchronous open fails.

        When a staged open flow is waiting for this snapshot the failure
        also ends the wait so the welcome entry point is restored.
        """
        was_pending = self._pending_project_open_id is not None
        failure_callback = self._pending_project_open_failure_callback
        message = str(getattr(_error, "message", None) or _error)
        self._clear_pending_project_open()
        if was_pending and self._project_open_stage_started_at:
            seq = self._project_open_seq
            self._finish_project_open(seq, False, message or "项目元数据读取失败。")
        if was_pending and failure_callback is not None:
            failure_callback(message or "项目元数据读取失败。")

    def _build_backend_bundle(self, workspace_root: Path):
        """Worker thread: construct a fresh engine and its stateless ports.

        Only pure-Python object construction happens here — no QObject, no
        controller, and no shared application state — so the slow engine
        boot never blocks the GUI thread.  The result is applied by
        :meth:`_apply_backend_bundle` on the GUI thread.
        """
        from types import SimpleNamespace

        engine = create_engine(workspace_root)
        review_port = V01ReviewAdapter(engine)
        return SimpleNamespace(
            workspace_root=Path(workspace_root).resolve(),
            engine=engine,
            project_port=V01ProjectAdapter(engine),
            import_port=V01ImportAdapter(engine),
            data_port=V01DataAdapter(engine),
            summary_recording_port=V01SummaryRecordingAdapter(engine),
            recording_management_port=V01RecordingManagementAdapter(engine),
            event_port=V01EventAdapter(engine),
            preprocessing_port=V01PreprocessingAdapter(engine),
            event_export_port=V01EventExportAdapter(engine),
            notes_port=V01ProjectNotesAdapter(engine),
            event_batch_adapter=EventBatchAdapter(engine.derived_run_store),
            aoi_port=V01AOIAdapter(engine),
            epoch_port=V01EpochAdapter(engine),
            marker_port=V01MarkerAdapter(engine),
            gps_port=V01GpsAdapter(engine),
            review_port=review_port,
            current_results_export_adapter=V01CurrentResultsExportAdapter(
                engine, review_port
            ),
            statistics_port=V01StatisticsAdapter(engine),
            sync_preview_port=V01SyncPreviewAdapter(engine),
            analysis_source_port=V01AnalysisSourceAdapter(engine),
        )

    def _apply_backend_bundle(self, bundle) -> None:
        """GUI thread: point controllers and shared state at the new services."""
        log_event(
            "project.backend_rebind_started",
            "Rebinding application services to a project workspace",
            level="INFO",
            workspace_root=str(bundle.workspace_root),
        )
        self._analysis_context_generation += 1
        self._analysis_source_overlay_generation += 1
        self._analysis_source_overlay_active_key = None
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_inflight = None
        self._analysis_source_gaze_samples.clear()
        self._analysis_source_selection_generation += 1
        self._analysis_source_selection_by_recording.clear()
        self._analysis_recording_choices = ()
        self._event_playback_request_key = None
        self._event_gaze_window_buffer.clear()
        self._event_gaze_published_bucket = None
        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        self._page7_review_pending_draft_ids.clear()
        self._page7_review_drafts_by_recording.clear()
        self._page7_review_batch_ids.clear()
        self._page7_review_batch_draft_recordings.clear()
        self._page7_review_batch_active_recording.clear()
        self._page7_review_batch_queue.clear()
        self._page7_review_batch_creating_group = None
        self._page7_review_version_history_by_recording.clear()
        self._pending_review_pinned_source.clear()
        self._pending_page7_fixation_commit = None
        self._pending_page7_fixation_commit_scope = None
        self.workspace_root = bundle.workspace_root
        self.engine = bundle.engine
        self.project_port = bundle.project_port
        self.import_port = bundle.import_port
        self.data_port = bundle.data_port
        self.summary_recording_port = bundle.summary_recording_port
        self.recording_management_port = bundle.recording_management_port
        self.event_port = bundle.event_port
        self.preprocessing_port = bundle.preprocessing_port
        self.event_export_port = bundle.event_export_port
        self.notes_port = bundle.notes_port
        self.event_batch_adapter = bundle.event_batch_adapter
        self.pipeline_service = AnalysisPipelineService(
            bundle.preprocessing_port,
            bundle.event_port,
        )
        self.event_batch_service = EventBatchService(
            self.event_batch_adapter,
            self.pipeline_service,
        )
        self.aoi_port = bundle.aoi_port
        self.epoch_port = bundle.epoch_port
        self.marker_port = bundle.marker_port
        self.gps_port = bundle.gps_port
        self.review_port = bundle.review_port
        self.current_results_export_adapter = bundle.current_results_export_adapter
        self.current_results_export_service = CurrentResultsExportService(
            self.current_results_export_adapter
        )
        self.statistics_port = bundle.statistics_port
        self.sync_preview_port = bundle.sync_preview_port
        self.analysis_source_port = bundle.analysis_source_port
        self.sync_preview_controller.update_port(self.sync_preview_port)
        self.aoi_controller.update_port(self.aoi_port)
        self.aoi_tracking_controller.update_port(self.aoi_port)
        self.aoi_frame_controller.update_port(self.aoi_port)
        self.aoi_frame_controller.update_source_port(self.analysis_source_port)
        self.epoch_labeling_controller.update_ports(
            self.epoch_port,
            self.sync_preview_port,
            self.analysis_source_port,
            marker_port=self.marker_port,
        )
        self.gps_epoch_controller.update_ports(
            self.epoch_port,
            self.sync_preview_port,
            self.analysis_source_port,
            marker_port=self.marker_port,
        )
        self.review_controller.update_port(self.review_port)
        self.statistics_controller.port = self.statistics_port
        self.summary_recording_controller.update_ports(
            self.summary_recording_port,
            self.recording_management_port,
            self.import_port,
        )
        self.create_project_controller.update_quick_import_port(self.import_port)
        self.project_controller.project_port = self.project_port
        self.project_controller.import_port = self.import_port
        self.project_controller.data_port = self.data_port
        self.project_controller.invalidate_projects_cache()
        self.analysis_controller.event_port = self.event_port
        self.analysis_controller.prep_port = self.preprocessing_port
        self.analysis_controller.event_batch_service = self.event_batch_service
        self.analysis_controller.event_export_port = self.event_export_port
        self.analysis_controller.notes_port = self.notes_port
        log_event(
            "project.backend_rebind_completed",
            "Application services rebound to project workspace",
            level="INFO",
            workspace_root=str(self.workspace_root),
        )

    def _rebind_backend(self, workspace_root: Path) -> None:
        """Rebuild the backend synchronously (create/batch flows, GUI thread)."""
        self._apply_backend_bundle(self._build_backend_bundle(workspace_root))



    def _activate_project(self, project) -> None:
        activation_started = perf_counter()
        project_id = str(getattr(project, "project_id", "") or "")
        pending_open = project_id == self._pending_project_open_id
        log_event(
            "project.activated",
            "Project activated in the application session",
            level="INFO",
            project_id=getattr(project, "project_id", None),
            project_name=getattr(project, "name", None),
        )
        self.state.active_project_id = project.project_id
        # The redesigned project overview no longer exposes the legacy
        # summary setter.  Keep activation compatible with both page
        # generations; selection/opening must not fail in a Qt signal slot.
        set_project_info = getattr(
            self.project_workspace.overview_page, "set_project_info", None
        )
        if callable(set_project_info):
            set_project_info(project.name, project.recording_count)
        self.analysis_workspace.summary_page.set_project(project)

        if pending_open:
            staged_open = "snapshot" in self._project_open_stage_started_at
            seq = self._project_open_seq
            if staged_open:
                self._project_open_stage_done(
                    seq, "snapshot", 3, "正在加载首页数据…"
                )
                self._project_open_stage_begin(
                    seq, "home", 3, "正在加载首页数据…"
                )
            log_event(
                "project.open_transition_timing",
                "Project activation work finished before routing",
                level="INFO",
                seq=seq if staged_open else None,
                stage="activate_to_route_setup",
                elapsed_ms=round((perf_counter() - activation_started) * 1000.0, 2),
            )
            route_started = perf_counter()
            self.analysis_workspace.switch_sub_page(0)
            if not staged_open:
                self.router.navigate(PrimaryRoute.ANALYSIS)
            log_event(
                "project.open_transition_timing",
                "Project open transition stage finished",
                level="INFO",
                seq=seq if staged_open else None,
                stage="route",
                elapsed_ms=round((perf_counter() - route_started) * 1000.0, 2),
            )
            snapshot_callback = self._pending_project_open_snapshot_callback
            self._pending_project_open_snapshot_callback = None
            # The project is now active; open failures from this point belong
            # to page-level loading and must not leave the import dialog busy.
            self._pending_project_open_failure_callback = None
            if snapshot_callback is not None:
                try:
                    snapshot_callback(project)
                except Exception as error:  # noqa: BLE001
                    log_event(
                        "project.open_snapshot_callback_failed",
                        "Project snapshot callback raised",
                        level="WARNING",
                        project_id=project_id,
                        error=str(error),
                        error_type=type(error).__name__,
                    )
            if not staged_open:
                # A plain (non-staged) open — e.g. switching projects from
                # the top menu.  It completes here as before.
                self._clear_pending_project_open()
                return
            # The staged open flow stays pending until the front-page summary
            # reports ready and initial Analysis callbacks settle; callbacks that explicitly
            # need that heavier stage run there.

        def load_project_activation_data() -> None:
            if self.state.active_project_id != project_id:
                return
            load_started = perf_counter()
            self.summary_recording_controller.load(project.project_id)
            self.statistics_controller.set_context(project.project_id)
            project_display_name = getattr(project, "name", None) or getattr(project, "project_name", None)
            self.results_workspace.set_project_id(project.project_id, project_display_name)
            self.statistics_controller.load_metric_catalog()
            self.statistics_controller.load_preset_catalog()
            # Page9 selects recordings directly from the project catalog; the
            # participant listing stays for the legacy per-participant reload path.
            self.statistics_controller.load_participants(project.project_id)
            # The project-wide statistics-source scan is deferred to the
            # first Results entry: it is a multi-second GIL-heavy read that
            # competes with the open burst (summary + analysis snapshot)
            # and starves the GUI thread exactly when the user starts
            # switching pages.
            self.statistics_controller.load_dataset_recipes(project.project_id)
            self.statistics_controller.load_dataset_summaries(project.project_id)
            self.statistics_controller.load_dataset_export_receipts(project.project_id)
            log_event(
                "project.open_transition_timing",
                "Deferred project page data loading finished",
                level="INFO",
                project_id=project_id,
                stage="post_route_page_data",
                elapsed_ms=round((perf_counter() - load_started) * 1000.0, 2),
            )

        if pending_open:
            # Keep hidden Analysis, Results, and Statistics page catalogs out
            # of the initial overview handoff. Their controllers load after
            # the current GUI event returns and the overview can paint.
            scope = self._project_ready_scope
            def prepare_activation() -> None:
                if scope is not self._project_ready_scope or scope is None:
                    return
                try:
                    scope.run(load_project_activation_data)
                except Exception as error:
                    self._on_project_open_stage_failed(
                        self._project_open_seq, None, error, "准备项目工作区"
                    )
                finally:
                    scope.release("activation")
            QTimer.singleShot(0, prepare_activation)
        else:
            load_project_activation_data()


    def _sync_project_context(self, context) -> None:
        project_id = getattr(context, "project_id", None)
        recording_id = getattr(context, "recording_id", None)
        set_log_context(
            project_id=project_id,
            recording_id=recording_id,
        )
        log_event(
            "project.context_changed",
            "Project and recording context changed",
            level="INFO",
            project_id=project_id,
            recording_id=recording_id,
        )
        self.state.active_project_id = project_id
        self.state.active_recording_id = recording_id
        self.router.set_analysis_ready(recording_id is not None)
        if context is None:
            # A deleted project must stop feeding stale recording choices into
            # the hidden analysis workspaces. The router also blocks entry to
            # Analysis, Review, and Results until another project is opened.
            self.analysis_workspace.set_recordings(())
            self.analysis_workspace.set_summary_recordings(())
            self.project_workspace.recordings_page.set_recordings([])
            if hasattr(self.analysis_workspace.aoi_page, "set_project_context"):
                self.analysis_workspace.aoi_page.set_project_context(None, None)
            if hasattr(self.analysis_workspace.event_detection_page, "set_project_context"):
                self.analysis_workspace.event_detection_page.set_project_context(None, None)
            if hasattr(self.analysis_workspace.event_detection_page, "set_context"):
                self.analysis_workspace.event_detection_page.set_context(None, data_ready=False)
            if hasattr(self.analysis_workspace, "gps_epoch_page") and hasattr(
                self.analysis_workspace.gps_epoch_page, "reset_project_context"
            ):
                self.analysis_workspace.gps_epoch_page.reset_project_context()
            return
        if hasattr(self.analysis_workspace, "gps_epoch_page") and hasattr(
            self.analysis_workspace.gps_epoch_page, "reset_project_context"
        ):
            self.analysis_workspace.gps_epoch_page.reset_project_context()
        self.analysis_workspace.summary_page.set_context(context)
        if hasattr(self.analysis_workspace, "aoi_page") and hasattr(
            self.analysis_workspace.aoi_page, "set_project_context"
        ):
            self.analysis_workspace.aoi_page.set_project_context(
                project_id,
                getattr(context, "name", None),
            )

    def _is_staged_project_snapshot(self, project_id: str | None) -> bool:
        return bool(
            project_id
            and str(project_id) == str(self._pending_project_open_id or "")
            and ("snapshot" in self._project_open_stage_started_at
                 or "home" in self._project_open_stage_started_at)
        )

    def _on_project_recordings_updated(self, recordings) -> None:
        """Apply recording selectors after the Overview can paint on staged opens."""
        project_id = (
            getattr(recordings[0], "project_id", None)
            if recordings
            else self.state.active_project_id
        )
        if not self._is_staged_project_snapshot(project_id):
            self._apply_project_recordings_updated(recordings)
            return

        seq = self._project_open_seq
        started_at = perf_counter()

        def apply_recordings() -> None:
            if (
                seq != self._project_open_seq
                or str(self.state.active_project_id or "") != str(project_id)
            ):
                return
            self._apply_project_recordings_updated(recordings)
            log_event(
                "project.open_transition_timing",
                "Deferred recording selector refresh finished",
                level="INFO",
                seq=seq,
                stage="recordings_updated",
                elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
            )

        scope = self._project_ready_scope
        if scope is not None:
            scope.hold("recording_selectors")
            def apply_scoped_recordings() -> None:
                try:
                    scope.run(apply_recordings)
                finally:
                    scope.release("recording_selectors")
            QTimer.singleShot(0, apply_scoped_recordings)
        else:
            QTimer.singleShot(0, apply_recordings)

    def _apply_project_recordings_updated(self, recordings) -> None:
        self.project_workspace.recordings_page.set_recordings(recordings)
        self.analysis_workspace.set_recordings(recordings)
        # Page9 can render the lightweight project catalog immediately while
        # its heavier statistics-source eligibility scan runs in the worker.
        self.results_workspace.set_recordings_pending(recordings)

    def _start_import(self, source_dir: Path, adapter_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            log_event(
                "project.import_rejected",
                "Import request ignored because project context is unavailable",
                level="WARNING",
                source_dir=str(source_dir),
            )
            return
        log_event(
            "project.import_requested",
            "Project import requested",
            level="INFO",
            project_id=context.project_id,
            source_dir=str(source_dir),
            adapter_id=adapter_id,
        )
        self.project_controller.start_import(
            ImportRequest(
                project_id=context.project_id,
                source_dir=source_dir,
                adapter_id=adapter_id or None,
            )
        )

    def _discover_summary_imports(self, selection_root: Path) -> None:
        """Discover deepest eligible recording folders for Summary import."""
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                "Open a project before importing a recording."
            )
            return
        self.summary_recording_controller.discover_import_recordings(selection_root)

    def _start_summary_import(self, candidate) -> None:
        """Start the existing atomic project import for a chosen candidate."""
        context = self.project_context.current_context
        source_dir = Path(getattr(candidate, "source_dir", ""))
        if context is None or not source_dir:
            self.analysis_workspace.summary_page.set_summary_error(
                "The import candidate is no longer available."
            )
            return
        request = ImportRequest(
            project_id=context.project_id,
            source_dir=source_dir,
            adapter_id=getattr(candidate, "adapter_id", None) or None,
            recording_label=getattr(candidate, "display_name", None) or None,
            participant_label=getattr(candidate, "display_name", None) or None,
        )
        handle = self.project_controller.start_import(request)
        self.analysis_workspace.summary_page.bind_import_task(handle.task_id)

    def _show_summary_management(self, recording_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                "Open a project before managing recordings."
            )
            return
        self.summary_recording_controller.load_deletion_preview(
            context.project_id,
            recording_id,
        )

    def _prepare_summary_recording_delete(self, recording_id: str) -> None:
        """Fetch a fresh confirmation token before showing whole-recording delete."""

        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                "Open a project before deleting a recording."
            )
            return
        self.analysis_workspace.summary_page.mark_delete_pending(recording_id)
        self.summary_recording_controller.load_deletion_preview(
            context.project_id,
            recording_id,
        )

    def _load_summary_source_artifacts(
        self, recording_id: str, analysis_source_id: str
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                "Open a project before inspecting source history."
            )
            return
        self.summary_recording_controller.load_source_artifact_inventory(
            context.project_id,
            recording_id,
            analysis_source_id,
        )

    def _delete_summary_artifacts(
        self,
        recording_id: str,
        analysis_source_id: str,
        artifact_ids: object,
        confirmation_token: str,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.delete_source_artifacts(
            context.project_id,
            recording_id,
            analysis_source_id,
            tuple(str(artifact_id) for artifact_id in (artifact_ids or ())),
            confirmation_token,
        )

    def _delete_summary_sources(
        self,
        recording_id: str,
        source_ids: object,
        cascade_source_artifacts: bool,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.delete_sources(
            context.project_id,
            recording_id,
            tuple(str(source_id) for source_id in (source_ids or ())),
            cascade_source_artifacts=bool(cascade_source_artifacts),
        )

    def _delete_summary_recording(self, recording_id: str, confirmation_token: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.delete_recording(
            context.project_id,
            recording_id,
            confirmation_token,
        )

    def _empty_summary_trash(self, recording_id: str, confirmation_token: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.empty_project_trash(
            context.project_id,
            recording_id,
            confirmation_token,
        )

    def _on_summary_import_completed(self, job) -> None:
        context = self.project_context.current_context
        if context is not None and str(job.project_id) == str(context.project_id):
            self.summary_recording_controller.load(context.project_id)

    def _on_summary_operation_succeeded(self, task_id: str, receipt) -> None:
        page = self.analysis_workspace.summary_page
        page.set_management_operation_succeeded(task_id, receipt)
        context = self.project_context.current_context
        if context is None or str(receipt.project_id) != str(context.project_id):
            return
        if str(task_id).startswith("summary_delete_recording_"):
            # Keep in-memory routing consistent with the backend-cleared
            # project pointer after whole-recording deletion.
            from hmet_analyzer.application.dto.project import ProjectContext

            self.project_context.set_context(
                ProjectContext(
                    project_id=context.project_id,
                    name=context.name,
                    recording_id=None,
                    qc_state=context.qc_state,
                    data_version=None,
                )
            )
            self.project_controller.refresh_recordings(context.project_id)

    def _select_recording(self, recording_id: str) -> None:
        context = self.project_context.current_context
        if context is not None:
            log_event(
                "recording.selected",
                "Recording selected by the user",
                level="INFO",
                project_id=context.project_id,
                recording_id=recording_id,
            )
            self.project_controller.select_recording(
                context.project_id,
                recording_id,
            )

    def _load_sync_recording(self, recording_id: str) -> None:
        """Switch only SYN's player context when its subject selector changes."""
        context = self.project_context.current_context
        if context is not None and recording_id:
            self._begin_recording_load_measurement(
                "sync", context.project_id, recording_id, source_id="original_scene"
            )
            self.sync_preview_controller.load_recording(
                context.project_id,
                recording_id,
            )

    def _begin_recording_load_measurement(
        self,
        page: str,
        project_id: str,
        recording_id: str,
        *,
        source_id: str | None = None,
    ) -> str | None:
        """Start one correlated, opt-in measurement for a visible recording load."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled:
            return None
        scope_key = (str(page), str(project_id), str(recording_id))
        existing = self._recording_loads.get(scope_key)
        if existing is not None:
            return existing
        load_id = perf.begin_recording_load(
            {
                "page": page,
                "project_id": project_id,
                "recording_id": recording_id,
                "source_id": source_id,
            }
        )
        if load_id is None:
            return None
        self._recording_loads[scope_key] = load_id
        self._recording_load_source_timers[load_id] = perf.begin_load_stage(
            load_id, "source_resolve"
        )
        return load_id

    def _record_recording_source_resolved(self, page: str, source) -> None:
        """Close source lookup timing for active page loads matching a descriptor."""
        if source is None:
            return
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene") or "original_scene"
        )
        load_id = self._recording_loads.get((page, project_id, recording_id))
        if load_id is None:
            return
        perf.update_load_context(
            load_id,
            source_id=source_id,
            source_revision=getattr(source, "source_revision", None),
        )
        timer = self._recording_load_source_timers.pop(load_id, None)
        perf.end_load_stage(
            load_id,
            "source_resolve",
            timer,
            details={"source_id": source_id},
        )

    def _record_recording_frame_milestone(
        self,
        page: str,
        source,
        presentation,
        *,
        presented: bool,
    ) -> None:
        """Record decoded/presented milestones and release a completed load."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled or source is None or presentation is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        load_id = self._recording_loads.get((page, project_id, recording_id))
        if load_id is None:
            return
        frame = getattr(presentation, "frame", None)
        details = {
            "source_id": getattr(source, "analysis_source_id", "original_scene"),
            "generation": getattr(frame, "generation", None),
        }
        if not presented:
            perf.record_load_milestone(
                load_id, "first_decoded_frame", details=details
            )
            return
        perf.record_load_milestone(
            load_id, "first_presented_frame", details=details
        )
        perf.record_load_milestone(load_id, "playable", details=details)
        perf.finish_recording_load(load_id, "success")
        self._recording_loads.pop((page, project_id, recording_id), None)
        self._recording_load_source_timers.pop(load_id, None)

    def _finish_recording_load_measurement(
        self,
        page: str | None,
        project_id: str | None,
        recording_id: str | None,
        outcome: str,
    ) -> None:
        """Close an active measurement when its decoder reports a terminal state."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled or not page or not project_id or not recording_id:
            return
        scope_key = (page, str(project_id), str(recording_id))
        load_id = self._recording_loads.pop(scope_key, None)
        if load_id is None:
            return
        perf.finish_recording_load(load_id, outcome)
        self._recording_load_source_timers.pop(load_id, None)

    @staticmethod
    def _playback_state_is_error(state) -> bool:
        value = getattr(state, "value", state)
        return str(value or "").strip().lower() == "error"

    def _finish_load_on_playback_error(
        self, page: str | None, project_id: str | None, recording_id: str | None, state
    ) -> None:
        if self._playback_state_is_error(state):
            self._finish_recording_load_measurement(
                page, project_id, recording_id, "failed"
            )

    @staticmethod
    def _page_analysis_source_id(page, recording_id: str | None) -> str:
        """Read one page's source pin without exposing storage to the widget."""
        getter = getattr(page, "analysis_source_id_for_recording", None)
        if callable(getter):
            try:
                value = getter(recording_id)
            except (TypeError, ValueError):
                value = None
            return str(value or "original_scene").strip() or "original_scene"
        return "original_scene"

    def _set_analysis_source(self, recording_id: str, source_id: str) -> None:
        """Persist one recording's source and refresh all post-Sync views.

        The row widget only emits IDs.  This method is the sole bootstrap
        coordinator that performs the write, applies stale-context guards and
        reloads decoder-owned state after a source switch.
        """
        context = self.project_context.current_context
        project_id = str(getattr(context, "project_id", "") or "")
        recording_id = str(recording_id or "").strip()
        source_id = str(source_id or "").strip()
        if not project_id or not recording_id or not source_id:
            return
        # Do not replace an unsaved AOI edit with another pixel space.  The
        # page's existing navigation guard remains the single user-facing
        # policy for this protection.
        if recording_id == str(self.aoi_frame_controller.current_recording_id or ""):
            guard = self.aoi_controller.request_navigation("analysis_source")
            if getattr(guard, "value", guard) == "REQUIRE_CONFIRMATION":
                error = UserError(
                    code="UNSAVED_AOI_EDIT",
                    title="AOI edit is not saved",
                    message="Save or discard the current AOI edit before changing data source.",
                    retryable=False,
                )
                self.analysis_workspace.aoi_page.set_error(error)
                self.analysis_workspace.aoi_review_page.set_error(error)
                return

        context_generation = self._analysis_context_generation
        selection_key = (project_id, recording_id)
        self._analysis_source_selection_generation += 1
        selection_generation = self._analysis_source_selection_generation
        self._analysis_source_selection_by_recording[selection_key] = selection_generation

        def persist():
            return self.analysis_source_port.set_active_source(
                project_id, recording_id, source_id
            )

        def succeeded(_task_id: str, _selection) -> None:
            current = self.project_context.current_context
            if (
                self._analysis_source_selection_by_recording.get(selection_key)
                != selection_generation
                or context_generation != self._analysis_context_generation
                or current is None
                or str(getattr(current, "project_id", "") or "") != project_id
            ):
                return
            # Keep the application AOI context in lockstep with the
            # recording-card selector before either decoder publishes a new
            # frame.  This filters anchors/resolution reads to the persisted
            # source and prevents a late frame callback from carrying the
            # previous source's pixel space into the controller.
            if self.aoi_controller.active_recording_id == recording_id:
                self.aoi_controller.set_analysis_source(source_id)
            # Re-resolve both independent decoders.  Their generation tokens
            # invalidate old frames, overlays and thumbnail workers.
            if self.aoi_frame_controller.current_recording_id in {recording_id, None, ""}:
                self._begin_recording_load_measurement(
                    "aoi_define",
                    project_id,
                    recording_id,
                    source_id=source_id,
                )
                self.aoi_frame_controller.load_recording(project_id, recording_id, source_id=source_id)
            if self.epoch_labeling_controller.current_recording_id in {recording_id, None, ""}:
                self._begin_recording_load_measurement(
                    "epoch", project_id, recording_id, source_id=source_id
                )
                self.epoch_labeling_controller.load_recording(project_id, recording_id)
            # GPS owns a separate decoder. Only reload its already selected
            # recording; a source change elsewhere must not activate hidden
            # GPS recordings or replace an unrelated visible selection.
            gps_controller = self.gps_epoch_controller
            gps_source = gps_controller.source
            if (
                str(gps_controller.current_recording_id or "") == recording_id
                and str(getattr(gps_source, "project_id", "")
                        or getattr(gps_controller, "_project_id", "") or "") == project_id
            ):
                gps_controller.load_recording(project_id, recording_id)
            self._load_analysis_source_overlay(project_id, recording_id, source_id=source_id)
            self._refresh_analysis_source_rows(project_id, recording_id)
            # Mapping run availability is source-scoped as well.  Refresh the
            # Review registry so a source switch cannot leave an original
            # mapping run selectable over the external video (or vice versa).
            self._review_mapping_refresh_generation += 1
            self._review_mapping_refresh_task_id = None
            self._refresh_aoi_review_mapping_availability()

        def failed(_task_id: str, error) -> None:
            current = self.project_context.current_context
            if (
                self._analysis_source_selection_by_recording.get(selection_key)
                != selection_generation
                or context_generation != self._analysis_context_generation
                or current is None
                or str(getattr(current, "project_id", "") or "") != project_id
            ):
                return
            user_error = error if isinstance(error, UserError) else UserError(
                code="ANALYSIS_SOURCE_SELECTION_FAILED",
                title="切换分析数据源失败",
                message=str(error),
                retryable=True,
            )
            self.analysis_workspace.aoi_page.set_error(user_error)
            self.analysis_workspace.aoi_review_page.set_error(user_error)
            self.analysis_workspace.epoch_labeling_page.set_error(user_error)
            if str(self.gps_epoch_controller.current_recording_id or "") == recording_id:
                self.analysis_workspace.gps_epoch_page.set_error(user_error)
            self._refresh_analysis_source_rows(project_id, recording_id)

        self.task_runner.submit(
            persist,
            task_id=f"analysis_source_selection_{uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def _on_background_refresh_failed(self, task_id: str, error: object) -> None:
        """Log failed background catalog refreshes and surface them on the shared status bar."""
        log_event(
            "background_refresh.failed",
            "Background refresh task failed",
            level="WARNING",
            task_id=task_id,
            error=error,
        )
        # Reuse the analysis error channel: MainWindow prints it on the shared
        # status bar, the same path used by in-band catalog read failures.
        self.analysis_controller.error_occurred.emit(
            error if isinstance(error, UserError) else UserError(
                code="BACKGROUND_REFRESH_FAILED",
                title="后台数据刷新失败",
                message=str(error),
                retryable=True,
            )
        )

    def _mapped_source_ids_by_recording(
        self, project_id: str, sources_by_recording
    ) -> dict[str, frozenset[str]]:
        """Per recording, the analysis sources that have an AOI mapping run.

        Worker-thread helper: it scans each recording's AOI run folders.
        """
        review_port = getattr(getattr(self, "review_controller", None), "review_port", None)
        list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
        if not callable(list_mapping_runs):
            return {}
        result: dict[str, frozenset[str]] = {}
        for recording_id, sources in dict(sources_by_recording or {}).items():
            # One unscoped scan first: most recordings have no AOI run at all,
            # and each scoped call walks the recording's run folders again.
            try:
                if not tuple(list_mapping_runs(project_id, str(recording_id), None)):
                    result[str(recording_id)] = frozenset()
                    continue
            except Exception:
                pass
            source_ids = {"original_scene"} | {
                str(getattr(source, "source_id", "") or "").strip()
                for source in tuple(sources or ())
                if str(getattr(source, "source_id", "") or "").strip()
            }
            mapped: set[str] = set()
            for source_id in source_ids:
                try:
                    if tuple(list_mapping_runs(project_id, str(recording_id), source_id)):
                        mapped.add(source_id)
                except Exception:
                    continue
            result[str(recording_id)] = frozenset(mapped)
        return result

    def _refresh_analysis_source_rows(self, project_id: str, recording_id: str | None = None) -> None:
        """Refresh post-Sync card selectors from the shared catalog."""
        context_generation = self._analysis_context_generation

        def read_sources():
            sources = tuple(self.analysis_source_port.list_sources(project_id))
            by_recording: dict[str, list[object]] = {}
            for source in sources:
                by_recording.setdefault(str(source.recording_id), []).append(source)
            return sources, self._mapped_source_ids_by_recording(project_id, by_recording)

        def loaded(_task_id: str, payload) -> None:
            if context_generation != self._analysis_context_generation:
                return
            # The worker returns (sources, mapped-source ids); a plain source
            # sequence (no mapping info) leaves the Review selector unfiltered.
            if (
                isinstance(payload, tuple)
                and len(payload) == 2
                and isinstance(payload[1], dict)
            ):
                sources, mapped_by_recording = payload
            else:
                sources, mapped_by_recording = payload, {}
            by_recording: dict[str, list[object]] = {}
            for source in tuple(sources or ()):
                by_recording.setdefault(str(source.recording_id), []).append(source)
            self.analysis_workspace.aoi_review_page.set_mapped_source_ids_by_recording(
                mapped_by_recording
            )
            self.analysis_workspace.aoi_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.aoi_review_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.epoch_labeling_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.gps_epoch_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.run_monitor_page.set_analysis_sources_by_recording(
                by_recording
            )
            if hasattr(self.analysis_workspace.event_detection_page, "set_analysis_sources_by_recording"):
                self.analysis_workspace.event_detection_page.set_analysis_sources_by_recording(
                    by_recording
                )

        self.task_runner.submit(
            read_sources,
            task_id=f"analysis_source_catalog_{uuid4().hex}",
            on_succeeded=loaded,
            on_failed=self._on_background_refresh_failed,
        )

    def _on_sync_dataset_saved(self, result: object) -> None:
        """Show Save completion and refresh source selectors in the same turn."""
        sync_page = self.analysis_workspace.sync_preview_page
        if hasattr(sync_page, "page10_surface"):
            sync_page.page10_surface.set_dataset_materialized(result)
        context = self.project_context.current_context
        project_id = getattr(context, "project_id", None)
        recording_id = getattr(
            self.sync_preview_controller,
            "_active_recording_id",
            None,
        ) or getattr(context, "recording_id", None)
        if project_id:
            self._refresh_analysis_source_rows(project_id, recording_id)

    def _load_analysis_source_overlay(
        self,
        project_id: str,
        recording_id: str,
        source_id: str | None = None,
    ) -> None:
        """Project immutable Sync rows into AOI/Review overlay DTOs.

        This is the only UI-facing bridge for mapped fixation/event rows.  It
        calls the V01 source port; neither page reads Test_Sync CSVs or
        reimplements the spatial/temporal mapping algorithm.
        """
        target_source_id = source_id or self.analysis_workspace.aoi_page.analysis_source_id_for_recording(recording_id)
        request_key = (str(project_id), str(recording_id), str(target_source_id or "original_scene"))
        context_generation = self._analysis_context_generation
        request_identity = (context_generation, *request_key)
        # AOI Define and AOI Review can both request the same source during a
        # route transition.  Gate on the complete request identity before
        # submitting either worker.  The old key-only guard was insufficient:
        # one callback could clear the key while the other half of the pair
        # was still running, allowing a second 20-30 second read to start.
        inflight = self._analysis_source_overlay_inflight
        if inflight is not None and inflight.get("identity") == request_identity:
            return
        if (
            self._analysis_source_overlay_loaded_key == request_identity
            and request_key in self._analysis_source_gaze_samples
        ):
            cached_ctx = getattr(self, "_analysis_source_context_cache", {}).get(request_key)
            if cached_ctx is not None:
                cached_source, cached_events, cached_fixations = cached_ctx
                if str(getattr(cached_source, "kind", "") or "") == "synced_external":
                    self.epoch_labeling_controller.set_analysis_source_overlay(
                        cached_source.source_id, cached_fixations
                    )
                    gps_controller = self.gps_epoch_controller
                    if (str(gps_controller.current_recording_id or "") == str(recording_id)
                            and str(getattr(gps_controller, "_project_id", "") or "") == str(project_id)):
                        gps_controller.set_analysis_source_overlay(cached_source.source_id, cached_fixations)
                    self._on_epoch_source_events_loaded(
                        project_id,
                        recording_id,
                        cached_source.source_id,
                        cached_events,
                    )
            return
        # A different source or analysis context supersedes the previous
        # request.  Keep its worker alive if the runner cannot cancel it, but
        # its callbacks will fail both generation/current-state checks below.
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_generation += 1
        overlay_generation = self._analysis_source_overlay_generation
        self._analysis_source_overlay_active_key = request_key
        request_state: dict[str, object] = {
            "identity": request_identity,
            "generation": overlay_generation,
            "initial_gaze_done": False,
            "context_done": False,
            "tail_pending": False,
            "tail_submitted": False,
            "error_reported": False,
        }
        self._analysis_source_overlay_inflight = request_state
        playback_perf = ReviewPlaybackMetrics("analysis_source_overlay")

        def _resolve_source():
            return self.analysis_source_port.resolve_source(
                project_id, recording_id, source_id=target_source_id
            )

        def _event_views(event_rows):
            events: list[EventItemView] = []
            for row in event_rows:
                try:
                    start_us = float(row.get("action_onset_us"))
                    end_us = float(row.get("action_offset_us"))
                except (TypeError, ValueError):
                    continue

                def _frame(name: str):
                    try:
                        return int(float(row.get(name)))
                    except (TypeError, ValueError):
                        return None

                source_duration_ms = None
                try:
                    if row.get("source_onset_us") not in (None, "") and row.get(
                        "source_offset_us"
                    ) not in (None, ""):
                        source_duration_ms = (
                            float(row.get("source_offset_us"))
                            - float(row.get("source_onset_us"))
                        ) / 1000.0
                except (TypeError, ValueError):
                    source_duration_ms = None

                events.append(
                    EventItemView(
                        event_id=str(row.get("event_id") or ""),
                        event_type=str(row.get("event_type") or "event"),
                        start_time_ms=start_us / 1000.0,
                        # EventItemView stores the absolute timeline endpoint;
                        # duration_ms below is the separate elapsed span.
                        end_time_ms=end_us / 1000.0,
                        duration_ms=max(0.0, (end_us - start_us) / 1000.0),
                        start_frame=_frame("action_frame_start"),
                        end_frame=_frame("action_frame_end"),
                        source_onset_us=(
                            _frame("source_onset_us")
                            if row.get("source_onset_us") not in (None, "")
                            else None
                        ),
                        source_offset_us=(
                            _frame("source_offset_us")
                            if row.get("source_offset_us") not in (None, "")
                            else None
                        ),
                        source_duration_ms=source_duration_ms,
                        projected_interval=True,
                    )
                )
            return tuple(events)

        def _gaze_views(rows, fallback_rows=()):
            samples: list[GazeSampleView] = []

            def _flag(value: Any, default: bool = False) -> bool:
                if value is None:
                    return default
                if isinstance(value, str):
                    return value.strip().casefold() not in {
                        "", "0", "false", "no", "n", "f"
                    }
                return bool(value)

            for index, row in enumerate(rows or ()):
                try:
                    action_x = float(row.get("action_gaze_x"))
                    action_y = float(row.get("action_gaze_y"))
                    timestamp_key = next(
                        (
                            key
                            for key in (
                                "display_time_us",
                                "action_frame_timestamp_us",
                                "action_time_us",
                                "action_time_sec",
                                "timestamp_us",
                            )
                            if row.get(key) not in (None, "")
                        ),
                        None,
                    )
                    if timestamp_key is None:
                        continue
                    timestamp_value = float(row[timestamp_key])
                    timestamp_ms = (
                        timestamp_value * 1000.0
                        if timestamp_key == "action_time_sec"
                        else timestamp_value / 1000.0
                    )
                    raw_frame = row.get(
                        "display_action_frame_index",
                        row.get("action_frame_index", row.get("action_frame")),
                    )
                    action_frame_index = (
                        int(float(raw_frame)) if raw_frame not in (None, "") else None
                    )
                except (TypeError, ValueError):
                    continue
                synthetic = _flag(row.get("is_synthetic", False))
                raw_gaze_valid = row.get(
                    "source_gaze_valid", row.get("gaze_valid", row.get("valid"))
                )
                candidate_available = _flag(
                    row.get("candidate_available"),
                    default=bool(
                        np.isfinite(action_x)
                        and np.isfinite(action_y)
                        and _flag(raw_gaze_valid, True)
                    ),
                ) and bool(np.isfinite(action_x) and np.isfinite(action_y))
                manual_review_required = _flag(
                    row.get(
                        "manual_review_required",
                        row.get("mapping_manual_review_required"),
                    )
                )
                evidence_backed = _flag(
                    row.get("evidence_backed", row.get("mapping_evidence_backed"))
                )
                try:
                    sample_id = (
                        None
                        if synthetic or row.get("sample_id") in (None, "")
                        else int(float(row.get("sample_id")))
                    )
                except (TypeError, ValueError):
                    sample_id = None
                samples.append(
                    GazeSampleView(
                        sample_id=sample_id,
                        timestamp_ms=timestamp_ms,
                        x_px=action_x,
                        y_px=action_y,
                        valid=_flag(raw_gaze_valid, True),
                        confidence=(
                            float(row.get("confidence"))
                            if row.get("confidence") not in (None, "")
                            else None
                        ),
                        coordinate_space="action_px",
                        action_frame_index=action_frame_index,
                        event_id=(str(row.get("event_id")) if row.get("event_id") not in (None, "") else None),
                        transfer_fixation_id=(
                            str(row.get("transfer_fixation_id"))
                            if row.get("transfer_fixation_id") not in (None, "")
                            else None
                        ),
                        is_synthetic=synthetic,
                        display_only=_flag(row.get("display_only", False)),
                        exclude_from_statistics=(
                            _flag(row.get("exclude_from_statistics", False))
                            or _flag(row.get("display_only", False))
                            or synthetic
                        ),
                        source_sample_ids=tuple(
                            int(value)
                            for value in (row.get("source_sample_ids") or ())
                            if str(value).strip()
                        ),
                        display_method=(
                            str(row.get("display_method"))
                            if row.get("display_method") not in (None, "")
                            else None
                        ),
                        candidate_available=candidate_available,
                        mapping_valid=(
                            _flag(row.get("mapping_valid"))
                            if row.get("mapping_valid") not in (None, "")
                            else None
                        ),
                        mapping_confidence=(
                            float(row.get("mapping_confidence"))
                            if row.get("mapping_confidence") not in (None, "")
                            else None
                        ),
                        confidence_level=str(row.get("confidence_level") or "UNAVAILABLE"),
                        mapping_reason=(
                            str(row.get("mapping_reason"))
                            if row.get("mapping_reason") not in (None, "")
                            else None
                        ),
                        manual_review_required=manual_review_required,
                        evidence_backed=evidence_backed,
                    )
                )
            if samples or rows:
                return tuple(samples)
            # A transfer without sample rows still has one usable fixation
            # centroid per event.  Preserve the previous fallback, but keep
            # it in this small gaze task rather than delaying the full gaze
            # stream behind fixation/event artifact reads.
            for index, row in enumerate(fallback_rows or ()):
                try:
                    def _first_present(*keys):
                        for key in keys:
                            value = row.get(key)
                            if value not in (None, ""):
                                return value
                        return None

                    action_x = float(
                        _first_present(
                            "action_gaze_x", "action_gaze_x_px", "position_x"
                        )
                    )
                    action_y = float(
                        _first_present(
                            "action_gaze_y", "action_gaze_y_px", "position_y"
                        )
                    )
                    timestamp_us = _first_present(
                        "action_onset_us", "action_time_us", "onset_us"
                    )
                    timestamp_ms = float(timestamp_us) / 1000.0
                except (TypeError, ValueError):
                    continue
                try:
                    raw_frame = _first_present("action_frame_start", "action_frame_index")
                    action_frame_index = int(float(raw_frame)) if raw_frame is not None else None
                except (TypeError, ValueError):
                    action_frame_index = None
                samples.append(
                    GazeSampleView(
                        sample_id=None,
                        timestamp_ms=timestamp_ms,
                        x_px=action_x,
                        y_px=action_y,
                        valid=True,
                        confidence=(
                            float(row.get("track_confidence_median"))
                            if row.get("track_confidence_median") not in (None, "")
                            else None
                        ),
                        coordinate_space="action_px",
                        action_frame_index=action_frame_index,
                        event_id=(str(row.get("event_id")) if row.get("event_id") not in (None, "") else None),
                        transfer_fixation_id=(
                            str(row.get("transfer_fixation_id"))
                            if row.get("transfer_fixation_id") not in (None, "")
                            else None
                        ),
                        is_synthetic=True,
                        display_only=True,
                        exclude_from_statistics=True,
                        display_method="fixation_centroid_fallback",
                        candidate_available=bool(
                            np.isfinite(action_x) and np.isfinite(action_y)
                        ),
                        mapping_valid=(
                            _flag(row.get("mapping_valid"))
                            if row.get("mapping_valid") not in (None, "")
                            else None
                        ),
                        mapping_confidence=(
                            float(row.get("track_confidence_median"))
                            if row.get("track_confidence_median") not in (None, "")
                            else None
                        ),
                        confidence_level=str(row.get("confidence_level") or "DISPLAY_ONLY"),
                        mapping_reason=(
                            str(row.get("mapping_reason"))
                            if row.get("mapping_reason") not in (None, "")
                            else None
                        ),
                        manual_review_required=_flag(
                            row.get(
                                "manual_review_required",
                                row.get("mapping_manual_review_required"),
                            )
                        ),
                        evidence_backed=_flag(
                            row.get("evidence_backed", row.get("mapping_evidence_backed"))
                        ),
                    )
                )
            return tuple(samples)

        def _log_context_read(source, fixation_count: int, event_count: int, event_view_count: int) -> None:
            _log_analysis_overlay_event(
                "analysis_source_overlay.context_read",
                project_id=str(project_id),
                recording_id=str(recording_id),
                requested_source_id=str(target_source_id),
                resolved_source_id=str(getattr(source, "source_id", "") or ""),
                source_kind=str(getattr(source, "kind", "") or ""),
                source_available=getattr(source, "available", None),
                fixation_row_count=fixation_count,
                event_row_count=event_count,
                event_view_count=event_view_count,
            )

        def _log_gaze_read(start_value, count_value, rows_value, samples_value, source_value) -> None:
            _log_analysis_overlay_event(
                "analysis_source_overlay.gaze_read",
                start=start_value,
                count=count_value,
                rows_count=rows_value,
                samples_count=samples_value,
                resolved_source_id=str(getattr(source_value, "source_id", "") or ""),
                source_kind=str(getattr(source_value, "kind", "") or ""),
                source_available=getattr(source_value, "available", None),
            )

        def read_context_overlay():
            started_at = playback_perf.begin()
            try:
                source = _resolve_source()
                if source.kind != "synced_external":
                    _log_context_read(source, 0, 0, 0)
                    return source, (), ()
                fixation_rows = self.analysis_source_port.fixation_transfer_rows(
                    project_id, recording_id, source.source_id
                )
                event_rows = self.analysis_source_port.event_time_projection_rows(
                    project_id, recording_id, source.source_id
                )
                event_views = _event_views(event_rows)
                fixation_tuple = tuple(fixation_rows)
                _log_context_read(
                    source,
                    _overlay_count(fixation_tuple),
                    _overlay_count(event_rows),
                    _overlay_count(event_views),
                )
                return source, event_views, fixation_tuple
            finally:
                playback_perf.end(
                    "external_context_overlay_ms",
                    started_at,
                    details={"source_kind": "synced_external"},
                )

        # The first visible Review frames need only a bounded gaze window.
        # The remainder is submitted after that window reaches the page, so a
        # large transfer artifact cannot delay the first gaze dot.
        initial_gaze_frame_count = 900

        def read_gaze_overlay(
            start_frame_index: int = 0,
            frame_count: int | None = None,
        ):
            started_at = playback_perf.begin()
            rows_count = 0
            samples_count = 0
            source = None
            count = None
            try:
                source = _resolve_source()
                if source.kind != "synced_external":
                    return source, (), int(start_frame_index), 0
                total_frames = int(getattr(source, "total_frames", 0) or 0)
                start = max(0, int(start_frame_index))
                count = frame_count
                if total_frames <= 0:
                    # Without a source frame count the service must retain its
                    # complete-read behavior; there is no safe tail boundary.
                    count = None
                if count is None:
                    count = (
                        max(0, total_frames - start)
                        if total_frames > 0
                        else None
                    )
                display_reader = getattr(
                    self.analysis_source_port,
                    "gaze_transfer_display_rows",
                    self.analysis_source_port.gaze_transfer_rows,
                )
                gaze_rows = display_reader(
                    project_id,
                    recording_id,
                    source.source_id,
                    start_frame_index=start,
                    frame_count=count,
                )
                rows_count = len(gaze_rows or ())
                gaze_samples = _gaze_views(gaze_rows)
                # AOI and Review consume real gaze samples plus the source's
                # bounded display-only gap fill.  A fixation centroid has no
                # sample-time coordinate and can look like a real gaze mark;
                # keep an empty overlay/loading state when there are no gaze
                # candidates instead of substituting that centroid.
                samples = gaze_samples
                samples_count = len(samples)
                return source, samples, start, count or 0, gaze_samples
            finally:
                playback_perf.end(
                    "external_gaze_window_ms",
                    started_at,
                    details={
                        "start_frame": int(start_frame_index),
                        "requested_frames": int(frame_count or 0),
                        "rows": rows_count,
                        "samples": samples_count,
                    },
                )
                _log_gaze_read(
                    start_frame_index, count, rows_count, samples_count, source
                )

        def _overlay_request_is_current() -> bool:
            return bool(
                self._analysis_source_overlay_inflight is request_state
                and context_generation == self._analysis_context_generation
                and overlay_generation == self._analysis_source_overlay_generation
            )

        def _maybe_finish_overlay_request() -> None:
            """Release the single-flight gate after all owned work resolves."""
            if not _overlay_request_is_current():
                return
            if not (
                bool(request_state["initial_gaze_done"])
                and bool(request_state["context_done"])
                and not bool(request_state["tail_pending"])
            ):
                return
            self._analysis_source_overlay_inflight = None
            if self._analysis_source_overlay_active_key == request_key:
                self._analysis_source_overlay_active_key = None
            if not bool(request_state["error_reported"]):
                self._analysis_source_overlay_loaded_key = request_identity

        def _finish_overlay_part(part: str, error: object | None = None) -> None:
            if error is not None:
                _log_analysis_overlay_event(
                    "analysis_source_overlay.failed",
                    level="WARNING",
                    part=part,
                    error=str(error),
                )
            if not _overlay_request_is_current():
                return
            if part == "initial_gaze":
                request_state["initial_gaze_done"] = True
                request_state["tail_pending"] = False
            elif part == "gaze_tail":
                request_state["tail_pending"] = False
            elif part == "context":
                request_state["context_done"] = True
            if error is not None and not bool(request_state["error_reported"]):
                request_state["error_reported"] = True
                user_error = error if isinstance(error, UserError) else UserError(
                    code="ANALYSIS_SOURCE_OVERLAY_FAILED",
                    title="分析数据源叠加层不可用",
                    message=str(error),
                    retryable=True,
                )
                self.analysis_workspace.aoi_page.set_error(user_error)
                self.analysis_workspace.aoi_review_page.set_error(user_error)
            _maybe_finish_overlay_request()

        def loaded_context(_task_id: str, payload) -> None:
            if not _overlay_request_is_current():
                _log_analysis_overlay_event(
                    "analysis_source_overlay.result_discarded_stale",
                    level="WARNING",
                    part="context",
                    request_key=str(request_key),
                )
                return
            source, events, fixation_rows = payload
            if not hasattr(self, "_analysis_source_context_cache"):
                self._analysis_source_context_cache = {}
            self._analysis_source_context_cache[request_key] = (source, events, fixation_rows)
            self.analysis_workspace.aoi_page.set_analysis_source_overlay(
                source.source_id, None, events
            )
            self.analysis_workspace.aoi_review_page.set_analysis_source_overlay(
                source.source_id, None, events
            )
            if str(getattr(source, "kind", "") or "") == "synced_external":
                self.epoch_labeling_controller.set_analysis_source_overlay(
                    source.source_id, fixation_rows
                )
                gps_controller = self.gps_epoch_controller
                if (str(gps_controller.current_recording_id or "") == str(recording_id)
                        and str(getattr(gps_controller, "_project_id", "") or "") == str(project_id)):
                    gps_controller.set_analysis_source_overlay(source.source_id, fixation_rows)
            # Original-scene Review events are loaded through the native/run
            # event path below.  Its source-context read intentionally returns
            # an empty event tuple for non-external sources and must not erase
            # that independent stream.  A selected external source owns its
            # projected events, but only while its recording/source selection
            # is still current.
            if (
                str(getattr(source, "kind", "") or "") == "synced_external"
                and str(getattr(source, "project_id", "") or "")
                == str(project_id)
                and str(getattr(source, "recording_id", "") or "")
                == str(recording_id)
            ):
                self._on_epoch_source_events_loaded(
                    project_id,
                    recording_id,
                    source.source_id,
                    events,
                )
            playback_perf.flush()
            _finish_overlay_part("context")

        def _compute_merged_gaze_samples(source_id: str, samples) -> tuple[GazeSampleView, ...]:
            """Pure merge of the cached and incoming samples (no store).

            Runs in the gaze worker: merging and sorting ~10^5 samples on the
            GUI thread stalled the first Review entry for seconds.
            """
            key = (str(project_id), str(recording_id), str(source_id))
            def _sample_key(item, index):
                sample_id = getattr(item, "sample_id", None)
                try:
                    sample_id = int(sample_id) if sample_id is not None else None
                except (TypeError, ValueError):
                    sample_id = None
                try:
                    timestamp_ms = float(getattr(item, "timestamp_ms", 0.0))
                except (TypeError, ValueError):
                    timestamp_ms = 0.0
                return (
                    sample_id,
                    timestamp_ms,
                    getattr(item, "action_frame_index", None),
                    getattr(item, "event_id", None),
                    getattr(item, "transfer_fixation_id", None),
                    getattr(item, "display_method", None),
                )

            by_sample = {
                _sample_key(item, index): item
                for index, item in enumerate(self._analysis_source_gaze_samples.get(key, ()))
            }
            incoming = tuple(samples or ())
            has_authoritative_display = any(
                getattr(item, "display_method", None) != "fixation_centroid_fallback"
                for item in incoming
            )
            if has_authoritative_display:
                by_sample = {
                    sample_key: item
                    for sample_key, item in by_sample.items()
                    if getattr(item, "display_method", None)
                    != "fixation_centroid_fallback"
                }
            for index, item in enumerate(incoming):
                by_sample[_sample_key(item, index)] = item
            return tuple(
                sorted(
                    by_sample.values(),
                    key=lambda item: (
                        float(getattr(item, "timestamp_ms", 0.0)),
                        int(getattr(item, "sample_id", 0) or 0),
                        int(getattr(item, "action_frame_index", 0) or 0),
                    ),
                )
            )

        def read_and_merge_gaze_overlay(start_frame_index: int, frame_count: int | None):
            """Worker: read one gaze window and pre-merge it off the GUI thread."""
            payload = read_gaze_overlay(start_frame_index, frame_count)
            try:
                merged = _compute_merged_gaze_samples(payload[0].source_id, payload[1])
            except Exception:
                merged = None  # the GUI thread falls back to merging itself
            return payload, merged

        def loaded_gaze(_task_id: str, result) -> None:
            payload, premerged = result
            if not _overlay_request_is_current():
                _log_analysis_overlay_event(
                    "analysis_source_overlay.result_discarded_stale",
                    level="WARNING",
                    part="gaze",
                    request_key=str(request_key),
                )
                return
            source, samples, start, count, *extra = payload
            gaze_samples = extra[0] if extra else samples
            merged_samples = (
                premerged
                if premerged is not None
                else _compute_merged_gaze_samples(source.source_id, samples)
            )
            self._analysis_source_gaze_samples[
                (str(project_id), str(recording_id), str(source.source_id))
            ] = merged_samples
            # An empty optional gaze window must not clear an already visible
            # source overlay (and should not create a useless Qt repaint).
            # Context/events are delivered independently below.
            if merged_samples:
                self.analysis_workspace.aoi_page.set_analysis_source_overlay(
                    source.source_id, merged_samples, None
                )
                self.analysis_workspace.aoi_review_page.set_analysis_source_overlay(
                    source.source_id, merged_samples, None
                )
            if source.kind == "synced_external" and (gaze_samples or int(start) == 0):
                self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                    source.source_id,
                    gaze_samples,
                    replace=(int(start) == 0),
                )
                gps_controller = self.gps_epoch_controller
                if (str(gps_controller.current_recording_id or "") == str(recording_id)
                        and str(getattr(gps_controller, "_project_id", "") or "") == str(project_id)):
                    gps_controller.set_analysis_source_gaze_samples(
                        source.source_id, gaze_samples, replace=(int(start) == 0)
                    )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            next_start = int(start) + int(count)
            playback_perf.flush()
            if total_frames > next_start and int(count) > 0:
                # Mark the bounded initial window as resolved before handing
                # the tail to the same request.  The tail is owned here and
                # cannot cause a fresh source-overlay load.
                request_state["initial_gaze_done"] = True
                request_state["tail_pending"] = True
                request_state["tail_submitted"] = True

                def submit_tail() -> None:
                    if not _overlay_request_is_current():
                        # Superseded while waiting: release the tail slot so
                        # the stale request can finish its bookkeeping.
                        _finish_overlay_part("gaze_tail")
                        return
                    self.task_runner.submit(
                        lambda: read_and_merge_gaze_overlay(
                            next_start,
                            total_frames - next_start,
                        ),
                        task_id=f"analysis_source_overlay_gaze_tail_{uuid4().hex}",
                        on_succeeded=loaded_gaze,
                        on_failed=failed,
                    )

                # The initial window already covers the start of the video;
                # starting the (large) tail read a moment later keeps it from
                # competing with the Review fixation/summary loads that the
                # page needs first.
                QTimer.singleShot(int(getattr(self, "analysis_gaze_tail_delay_ms", 2500)), submit_tail)
                _maybe_finish_overlay_request()
            elif int(start) == 0:
                _finish_overlay_part("initial_gaze")
            else:
                _finish_overlay_part("gaze_tail")

        def failed(task_id: str, error) -> None:
            task_name = str(task_id)
            if "gaze_tail_" in task_name:
                part = "gaze_tail"
            elif "_context_" in task_name:
                part = "context"
            else:
                part = "initial_gaze"
            _finish_overlay_part(part, error)

        # Submit the bounded gaze window first.  Context/event materialization
        # is useful for the right panel and timeline, but it must not occupy
        # the first available worker slot ahead of the dot needed by video
        # playback.
        self.task_runner.submit(
            lambda: read_and_merge_gaze_overlay(0, initial_gaze_frame_count),
            task_id=f"analysis_source_overlay_gaze_{uuid4().hex}",
            on_succeeded=loaded_gaze,
            on_failed=failed,
        )
        self.task_runner.submit(
            read_context_overlay,
            task_id=f"analysis_source_overlay_context_{uuid4().hex}",
            on_succeeded=loaded_context,
            on_failed=failed,
        )

    def _load_aoi_recording(self, recording_id: str) -> None:
        """Switch only AOI's frame-editor recording after the dirty guard."""
        context = self.project_context.current_context
        if context is None or not recording_id:
            return
        if self.aoi_controller.request_navigation("recording").value == "REQUIRE_CONFIRMATION":
            self.aoi_controller.error_occurred.emit(UserError(
                code="UNSAVED_AOI_EDIT",
                title="AOI edit is not saved",
                message="Save or discard the current AOI edit before changing recording.",
                retryable=False,
            ))
            return
        source_id = self.analysis_workspace.aoi_page.analysis_source_id_for_recording(
            recording_id
        )
        self._begin_recording_load_measurement(
            "aoi_define", context.project_id, recording_id, source_id=source_id
        )
        self.aoi_controller.set_context(
            context.project_id,
            recording_id,
            analysis_source_id=source_id,
        )
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id=source_id
        )
        # Keep AOI Mapping aligned with Event Detection for native scenes.
        # An external source owns its fixation table, so its source id is the
        # mapping event context and cannot be overwritten by the native
        # selector when a recording is opened after choosing external video.
        if str(source_id).startswith("sync:"):
            selected_event_run_id = str(source_id)
        else:
            event_page = self.analysis_workspace.event_detection_page
            selected_event_run_id = getattr(event_page, "_visual_event_run_id", None)
            if getattr(event_page, "_visual_recording_id", None) != recording_id:
                selected_event_run_id = None
            selected_event_run_id = selected_event_run_id or NATIVE_EVENT_RUN_ID
        self.analysis_workspace.aoi_page.set_event_run_context(
            context.project_id,
            recording_id,
            selected_event_run_id,
        )
        # The in-memory catalog slot still describes the previous recording;
        # read the target recording's run directory so its computed-event
        # options appear without re-running detection.
        self.analysis_controller.load_aoi_event_runs(
            context.project_id,
            str(recording_id),
        )
        if str(source_id).startswith("sync:"):
            self._load_analysis_source_overlay(
                context.project_id, recording_id, source_id=source_id
            )
        else:
            self.review_controller.load_events_async(
                context.project_id,
                recording_id,
                selected_event_run_id,
            )
            self.review_controller.load_gaze_batch_async(
                context.project_id,
                recording_id,
                offset=0,
                limit=5000,
            )

    def _load_aoi_review_recording(self, recording_id: str) -> None:
        """Switch Page7 only after a completed AOI mapping is available."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not recording_id:
            return
        if not review_page.review_recording_available(recording_id):
            log_event(
                "aoi.review_recording_rejected",
                "Review recording selection ignored because no completed mapping exists",
                level="INFO",
                project_id=context.project_id,
                recording_id=recording_id,
            )
            return

        # Review has no AOI Define edit guard.  Keep only the active AOI scope
        # in the shared controller and avoid reloading Page6's library and
        # recording-state tasks on every Review switch.
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        self._begin_recording_load_measurement(
            "aoi_review", context.project_id, recording_id, source_id=source_id
        )
        self.aoi_controller.set_review_context(
            context.project_id,
            recording_id,
            analysis_source_id=source_id,
        )
        if str(source_id).startswith("sync:"):
            self._load_analysis_source_overlay(
                context.project_id, recording_id, source_id=source_id
            )
        # The video source and Review fixation index load independently.  Mark
        # the target before starting the index request so a faster fixation
        # response is not discarded by the later source-loaded callback.
        review_page.begin_review_recording_load(recording_id)
        # Same catalog rule as Page6's switch: read the target recording's
        # run directory so the Review event selector restores its computed
        # options instead of the previous recording's.
        self.analysis_controller.load_aoi_event_runs(
            context.project_id,
            str(recording_id),
        )
        review_page.set_review_display_version(None)
        review_page.set_review_version_history(
            self._page7_review_version_history_by_recording.get(recording_id)
        )
        review_page.set_review_fixation_context(None)
        # An accepted reference is scoped to the paused frame/object session,
        # not to the AOI card or recording.  Persisted references are carried
        # by their REBUILD draft; restoring one here would make a later SAM2
        # session look as if it already had a saved reference.
        review_page.set_review_reference(None)
        # Fixations are requested after the version history below, so the
        # load can wait for the version it should read (one full read
        # instead of an unversioned one followed by the versioned one).
        cached_pending_ids = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        cached_drafts_by_id = self._page7_review_drafts_by_recording.get(recording_id, {})
        self._page7_review_pending_draft_ids[recording_id] = [
            draft_id
            for draft_id in cached_pending_ids
            if _is_page7_executable_review_draft(cached_drafts_by_id.get(draft_id))
        ]
        cached_drafts = tuple(
            draft
            for draft in self._page7_review_drafts_by_recording.get(
                recording_id, {}
            ).values()
            if _is_page7_executable_review_draft(draft)
        )
        review_page.set_pending_review_drafts(cached_drafts)
        review_page.set_pending_review_draft_count(
            len(self._page7_review_pending_draft_ids[recording_id])
        )
        if (
            self.aoi_frame_controller.current_recording_id == recording_id
            and self.aoi_frame_controller.current_source_id == source_id
        ):
            self._load_page7_review_drafts_for_project()
            self._load_page7_review_version_history(recording_id)
            self._load_page7_review_fixations(recording_id)
            return
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id=source_id
        )

        event_page = self.analysis_workspace.event_detection_page
        selected_event_run_id = getattr(event_page, "_visual_event_run_id", None)
        if getattr(event_page, "_visual_recording_id", None) != recording_id:
            selected_event_run_id = None
        selected_event_run_id = selected_event_run_id or NATIVE_EVENT_RUN_ID
        for page in (self.analysis_workspace.aoi_page, review_page):
            page.set_event_run_context(
                context.project_id,
                recording_id,
                selected_event_run_id,
            )
        if not str(source_id).startswith("sync:"):
            self.review_controller.load_events_async(
                context.project_id,
                recording_id,
                selected_event_run_id,
            )
            self.review_controller.load_gaze_batch_async(
                context.project_id,
                recording_id,
                offset=0,
                limit=5000,
            )
        self._load_page7_review_drafts_for_project()
        self._load_page7_review_version_history(recording_id)
        self._load_page7_review_fixations(recording_id)

    def _load_page7_review_drafts_for_project(
        self,
        recording_ids=None,
    ) -> None:
        """Restore every mapped recording's pending Review drafts.

        Review batches are project-wide even though video playback is scoped
        to one recording.  Keep this read scoped to the current project and
        to recordings with a persisted mapping run; unmapped/ghost entries
        must never become draft-load candidates.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not context.project_id:
            return
        if recording_ids is None:
            choices = self._analysis_recording_choices or tuple(
                getattr(review_page, "_recording_choices", ())
            )
            recording_ids = tuple(
                str(getattr(choice, "recording_id", "") or "").strip()
                for choice in choices
                if str(getattr(choice, "recording_id", "") or "").strip()
                and review_page.review_recording_available(
                    str(getattr(choice, "recording_id", "") or "").strip()
                )
            )
        normalized_ids = tuple(
            dict.fromkeys(
                str(recording_id).strip()
                for recording_id in (recording_ids or ())
                if str(recording_id).strip()
                and review_page.review_recording_available(str(recording_id).strip())
            )
        )
        if normalized_ids:
            self.review_controller.load_review_drafts_for_recordings(
                context.project_id,
                normalized_ids,
            )

    def _load_page7_review_version_history(self, recording_id: str) -> None:
        """Load the selected recording's immutable mapping version history."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        normalized_recording_id = str(recording_id or "").strip()
        if (
            context is None
            or not normalized_recording_id
            or not review_page.review_recording_available(normalized_recording_id)
        ):
            return
        pending = self._pending_page7_fixation_commit
        if pending is not None and pending[0] != normalized_recording_id:
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
        run_ids = review_page.mapping_runs_for_recording(normalized_recording_id)
        if not run_ids:
            review_page.mark_review_version_history_failed()
            review_page.set_review_revision_status(
                "Mapping 版本不可用",
                "当前 recording 没有可读取的 Mapping run；确认未提交。请重新载入 mapping 结果后重试。",
            )
            return
        pending_scope = self._pending_page7_fixation_commit_scope
        requested_scope = self._page7_fixation_commit_scope(
            normalized_recording_id,
            mapping_run_id=run_ids[-1],
        )
        if pending is not None and pending_scope is not None and pending_scope != requested_scope:
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            review_page.set_review_revision_status(
                "确认未提交",
                "项目、recording、Mapping run 或视频来源已变化。请确认当前 fixation 后重新提交。",
            )
        cached_history = self._page7_review_version_history_by_recording.get(
            normalized_recording_id
        )
        if (
            cached_history is not None
            and str(getattr(cached_history, "mapping_run_id", "") or "").strip()
            == run_ids[-1]
            and len(getattr(cached_history, "versions", ()) or ()) >= len(run_ids)
            and not review_page.review_version_context_loading
        ):
            self._on_page7_review_version_history_loaded(cached_history)
            return
        # Mark the version context before the frame-ready signal can enqueue
        # a compatibility read.  The selected source/version must own the
        # first persisted frame payload that reaches the canvas.
        review_page.begin_review_version_history_load(
            normalized_recording_id,
            run_ids[-1],
        )
        self.review_controller.load_review_version_history(
            context.project_id,
            normalized_recording_id,
            run_ids[-1],
            mapping_run_ids=run_ids,
        )

    def _published_review_target(
        self, recording_id: str
    ) -> tuple[str | None, str | None]:
        """Resolve the recording's published mapping record, if it has one.

        Returns ``(mapping_run_id, version_id)``.  The version is ``None`` when
        no record exists, so callers keep their previous latest-run behaviour
        instead of silently switching analysis input.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        normalized_recording_id = str(recording_id or "").strip()
        if context is not None and normalized_recording_id:
            reader = getattr(
                getattr(self.review_controller, "review_port", None),
                "get_published_mapping",
                None,
            )
            if callable(reader):
                # Entering Review asks for the same record several times in
                # a burst; each read resolves paths on disk on the GUI
                # thread. Cache per recording; publish / version delete /
                # mapping completion clear the cache.
                cache = self.__dict__.setdefault("_published_review_target_cache", {})
                cache_key = (str(context.project_id), normalized_recording_id)
                if cache_key in cache:
                    published = cache[cache_key]
                else:
                    try:
                        published = reader(context.project_id, normalized_recording_id)
                    except Exception:
                        # Source discovery must never fail because an optional
                        # publication record is unreadable.
                        published = None
                    else:
                        cache[cache_key] = published
                version_id = str(
                    getattr(published, "version_id", "") or ""
                ).strip()
                run_id = str(getattr(published, "mapping_run_id", "") or "").strip()
                if version_id and run_id:
                    return run_id, version_id
        run_ids = review_page.mapping_runs_for_recording(normalized_recording_id)
        if not run_ids and context is not None:
            reader = getattr(self.review_controller, "review_port", None)
            if reader and hasattr(reader, "list_mapping_runs"):
                try:
                    run_ids = tuple(
                        reader.list_mapping_runs(context.project_id, normalized_recording_id)
                    )
                except Exception:
                    run_ids = ()
        return (run_ids[-1], None) if run_ids else (None, None)

    def _load_page7_review_fixations(self, recording_id: str, *, after_history_wait: bool = False) -> None:
        """Load the complete fixation index for the current Review source."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not recording_id:
            return
        if (
            not after_history_wait
            and getattr(review_page, "review_version_context_loading", False)
        ):
            # The version history (normally ~0.1 s) decides which version to
            # read; loading now with an unknown version means a second full
            # read once it arrives. The history handler loads the fixations;
            # this fallback only covers a history that fails or never lands.
            QTimer.singleShot(
                1500,
                lambda rid=str(recording_id): self._load_page7_review_fixations_fallback(rid),
            )
            return
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if not run_ids:
            review_page.set_review_fixations(())
            return
        # Until the operator chooses another run or version, the default load
        # follows the published mapping record.
        published_run_id, _published_version_id = self._published_review_target(
            recording_id
        )
        run_id = run_ids[-1]
        selected_version_id = review_page.review_display_version_id
        if selected_version_id:
            history = self._page7_review_version_history_by_recording.get(recording_id)
            if history:
                for v in tuple(getattr(history, "versions", ()) or ()):
                    if getattr(v, "version_id", None) == selected_version_id:
                        v_run_id = getattr(v, "mapping_run_id", None)
                        if v_run_id:
                            run_id = v_run_id
                        break
        elif (
            published_run_id
            and published_run_id in run_ids
        ):
            run_id = published_run_id
        self.review_controller.load_review_fixations(
            context.project_id,
            recording_id,
            run_id,
            version_id=review_page.review_display_version_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(recording_id),
        )

    def _load_page7_review_fixations_fallback(self, recording_id: str) -> None:
        """Load fixations if the version-history path did not already do it."""
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "").strip() != recording_id:
            return
        requested = getattr(self.review_controller, "_review_fixation_request_key", None)
        if requested is not None and len(requested) > 1 and str(requested[1]) == recording_id:
            return
        self._load_page7_review_fixations(recording_id, after_history_wait=True)

    def _prefetch_page7_review_mapping_frames(
        self,
        review_page,
        project_id: str,
        recording_id: str,
        run_ids,
        frame_index: int,
    ) -> bool:
        """Warm fixation ranges once per source/version/fixation transition.

        This method is reached from the frame-ready path, but frame identity
        alone is not a prefetch trigger.  A long fixation therefore produces
        one bounded warm-up rather than one worker submission per decoded
        frame; a new fixation or a newly loaded snapshot advances the window.
        """
        prefetch_limit = 24
        fixations = tuple(getattr(review_page, "_review_fixations", ()) or ())
        if not fixations:
            review_page._review_mapping_prefetch_key = None
            return False
        normalized: list[tuple[int, int]] = []
        for fixation in fixations:
            try:
                start = int(
                    getattr(fixation, "start_frame", None)
                    if getattr(fixation, "start_frame", None) is not None
                    else getattr(fixation, "frame_start")
                )
                end = int(
                    getattr(fixation, "end_frame", None)
                    if getattr(fixation, "end_frame", None) is not None
                    else getattr(fixation, "frame_end")
                )
            except (AttributeError, TypeError, ValueError):
                continue
            normalized.append((max(0, start), max(max(0, start), end)))
        if not normalized:
            return False
        normalized.sort()
        current = int(frame_index)
        active = next(
            (item for item in normalized if item[0] <= current <= item[1]),
            None,
        )
        next_fixation = next((item for item in normalized if item[0] > current), None)
        ranges = tuple(dict.fromkeys(item for item in (active, next_fixation) if item))
        if not ranges:
            ranges = (min(normalized, key=lambda item: abs(item[0] - current)),)
        version_id = review_page.review_display_version_id
        source_resolver = getattr(review_page, "analysis_source_id_for_recording", None)
        source_id = str(
            source_resolver(recording_id) if callable(source_resolver) else "original_scene"
        ).strip() or "original_scene"
        fixation_ids: dict[tuple[int, int], str] = {}
        for fixation in fixations:
            try:
                fixation_range = (
                    max(0, int(getattr(fixation, "start_frame"))),
                    max(
                        max(0, int(getattr(fixation, "start_frame"))),
                        int(getattr(fixation, "end_frame")),
                    ),
                )
            except (AttributeError, TypeError, ValueError):
                continue
            fixation_ids[fixation_range] = str(
                getattr(fixation, "fixation_id", "") or ""
            ).strip()
        # Slide a long active window in bounded chunks.  This keeps the tail
        # of a fixation warm without turning every decoded frame into a new
        # range submission.
        window_ranges = tuple(
            (
                start
                + max(0, (max(start, current) - start) // prefetch_limit) * prefetch_limit
                if active == (start, end)
                else start,
                end,
            )
            for start, end in ranges
        )
        transition_key = (
            str(project_id),
            str(recording_id),
            source_id,
            str(version_id or ""),
            int(getattr(review_page, "_review_fixation_snapshot_generation", 0)),
            tuple(
                (fixation_ids.get(item, ""), *item, *window_range)
                for item, window_range in zip(ranges, window_ranges)
            ),
        )
        same_transition = transition_key == getattr(
            review_page, "_review_mapping_prefetch_key", None
        )
        if not same_transition:
            review_page._review_mapping_prefetch_key = transition_key
        batch_started = False
        for (start, end), (window_start, _window_end) in zip(ranges, window_ranges):
            # Once playback enters a long fixation, slide the active window
            # forward.  Otherwise the first 24 frames would remain the only
            # warmed portion and the tail would fall back to one-frame reads.
            prefetch_start = window_start if active == (start, end) else start
            # Only the active range may publish the exact frame currently
            # visible.  Look-ahead ranges warm the cache silently and must not
            # overwrite the latest desired-frame token.
            desired_frame_index = (
                int(frame_index) if active == (start, end) else None
            )
            if version_id:
                prefetch = (
                    self.review_controller.prefetch_mapping_frame_data_for_version_range_async
                )
                kwargs = {"max_frames": prefetch_limit}
                if source_id != "original_scene":
                    kwargs["analysis_source_id"] = source_id
                if desired_frame_index is not None:
                    kwargs["desired_frame_index"] = desired_frame_index
                batch_started = bool(prefetch(
                    project_id,
                    recording_id,
                    version_id,
                    prefetch_start,
                    end,
                    **kwargs,
                )) or batch_started
            else:
                prefetch = self.review_controller.prefetch_mapping_frame_data_range_async
                kwargs = {"max_frames": prefetch_limit}
                if source_id != "original_scene":
                    kwargs["analysis_source_id"] = source_id
                if desired_frame_index is not None:
                    kwargs["desired_frame_index"] = desired_frame_index
                batch_started = bool(prefetch(
                    project_id,
                    recording_id,
                    run_ids,
                    prefetch_start,
                    end,
                    **kwargs,
                )) or batch_started
        return batch_started

    def _load_aoi_review_frame_data(self, presentation=None) -> None:
        """Request only the current Review frame's persisted mapping payload."""
        # The shared frame controller is also used by Event Detection and AOI
        # Define.  A frame callback must not start a Review artifact read while
        # that page is hidden; those queued reads were able to compete with
        # the pause click and make playback feel delayed.
        if (
            presentation is not None
            and not (
                self.router.current_route is PrimaryRoute.ANALYSIS
                and self.analysis_workspace.stack.currentIndex() == 7
            )
        ):
            return
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not context.project_id:
            return

        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id or not review_page.review_recording_available(recording_id):
            return
        # The version-history callback establishes the immutable lineage used
        # by the frame read.  A first decoder frame can arrive earlier; keep
        # the request deferred and let the history/fixation callbacks replay
        # the latest paused frame once that context is ready.
        if review_page.review_version_context_loading:
            return
        if presentation is not None:
            frame_index = getattr(getattr(presentation, "frame", None), "frame_index", None)
        else:
            frame = review_page.video_canvas.current_frame
            frame_index = getattr(frame, "frame_index", None)
        if frame_index is None:
            return

        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if not run_ids:
            return
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        display_version_id = review_page.review_display_version_id
        playback = bool(self.aoi_frame_controller.is_playing)
        # A source-aware range reader warms the active fixation as one worker
        # task.  Do not also enqueue a latest-wins single-frame read for every
        # decoder tick while that range is in flight; the range callback will
        # publish identity-checked DTOs and the next frame callback reuses its
        # exact cache entry.  Ports without the range API retain the existing
        # single-frame fallback below.
        if playback:
            batch_started = self._prefetch_page7_review_mapping_frames(
                review_page,
                context.project_id,
                recording_id,
                run_ids,
                int(frame_index),
            )
            if batch_started:
                return
        if display_version_id:
            self.review_controller.load_mapping_frame_data_for_version_async(
                context.project_id,
                recording_id,
                display_version_id,
                int(frame_index),
                playback=playback,
                analysis_source_id=source_id,
            )
        else:
            self.review_controller.load_mapping_frame_data_async(
                context.project_id,
                recording_id,
                run_ids,
                int(frame_index),
                playback=playback,
                analysis_source_id=source_id,
            )

    def _begin_page7_sam_reselection(self, aoi_id: str) -> None:
        """Arm the existing SAM2 frame editor for a Review-only reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                "SAM2 重选不可用",
                "请确认已选择可审核 recording、AOI 和当前视频帧。",
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                "请先暂停视频",
                "SAM2 重选只允许从当前已冻结的视频帧开始。",
            )
            return
        # Keep the source context frozen in parallel with the editor.  The
        # adapter still validates the exact lineage when the reference is
        # accepted; this request only primes the asynchronous UI context.
        current_context = review_page.review_fixation_context
        selected_object_id = review_page.review_operation_panel.selected_object_id
        if (
            current_context is None
            or int(getattr(current_context, "frame_index", -1)) != int(frame_index)
            or str(getattr(current_context, "selected_aoi_id", "") or "")
                != normalized_aoi_id
        ):
            self.review_controller.load_review_fixation_context(
                context.project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                version_id=review_page.review_display_version_id,
                aoi_id=normalized_aoi_id,
                object_id=selected_object_id,
            )
        try:
            self.aoi_controller.begin_review_reference(normalized_aoi_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        # Invalidate a late response from a previous reference-save request
        # before exposing the new SAM2 session.  The next candidate must be
        # accepted as a new immutable reference, even for the same AOI card
        # and the same paused fixation.
        self.review_controller.invalidate_pending_review_reference()
        review_page.reset_review_reference_session()
        review_page.set_review_revision_status(
            "SAM2 重选中",
            "请在视频上点击目标区域；推理完成后点击“保存 reference”。",
        )

    def _cancel_page7_sam_reselection(self) -> None:
        """Discard the uncommitted Review SAM2 candidate and prompt points."""
        review_page = self.analysis_workspace.aoi_review_page
        self.aoi_controller.discard_aoi_edit()
        review_page.clear_review_reference()
        review_page.set_review_revision_status(
            "已取消 SAM2 重选",
            "未保存的点选和 mask 已丢弃，原始 mapping 未发生变化。",
        )

    def _save_page7_review_reference(self) -> None:
        """Persist the current SAM2 candidate as a Review-scoped reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        aoi_id = review_page.review_operation_panel.selected_aoi_id
        candidate = review_page.candidate
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not aoi_id
            or candidate is None
        ):
            review_page.set_review_revision_status(
                "无法保存 reference",
                "请先完成当前暂停帧的 SAM2 分割，并保持 AOI/recording 不变。",
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                "请先暂停视频",
                "Review reference 只能绑定当前冻结帧。",
            )
            return
        if bool(getattr(candidate, "is_fallback", False)) or not getattr(candidate, "mask_rle", None):
            review_page.set_review_revision_status(
                "reference 无法保存",
                "当前候选不是可接受的真实 SAM2 mask。",
            )
            return
        review_page.review_operation_panel.set_reference_save_pending(True)
        review_page.set_review_revision_status(
            "正在保存 reference",
            "正在写入带 source/video/model provenance 的 Review reference；不会修改 AOI Library。",
        )
        self.review_controller.accept_review_reference(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            aoi_id,
            candidate,
            version_id=review_page.review_display_version_id,
            scope_recording_ids=(recording_id,),
        )

    def _on_page7_review_reference_saved(self, reference) -> None:
        """Finish SAM2 editing after the Review reference is durably accepted."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id or reference is None:
            return
        self._page7_review_references[recording_id] = reference
        review_page.set_review_reference(reference)
        self.aoi_controller.finish_review_reference(keep_candidate=True)
        review_page.set_review_revision_status(
            "reference 已保存",
            f"已保存 {getattr(reference, 'reference_id', 'Review reference')}；现在可调整 fixation 帧段并点击“加入待处理”。",
        )

    def _select_page7_review_object(self, object_id: str) -> None:
        """Reload the frozen context for an explicitly selected object."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        current = review_page.review_fixation_context
        normalized_object_id = str(object_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or current is None
            or normalized_object_id not in tuple(getattr(current, "object_ids", ()) or ())
        ):
            return
        review_page.set_review_revision_status(
            "正在切换对象",
            f"已选择对象 {normalized_object_id}；正在重新核对当前 fixation 的 version lineage。",
        )
        self.review_controller.load_review_fixation_context(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            version_id=review_page.review_display_version_id,
            aoi_id=review_page.review_operation_panel.selected_aoi_id,
            object_id=normalized_object_id,
        )

    def _create_page7_rebuild_draft(self) -> None:
        """Create a versioned REBUILD draft from the accepted Review reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        aoi_id = review_page.review_operation_panel.selected_aoi_id
        reference = review_page.review_reference
        frozen_context = review_page.review_fixation_context
        object_id = str(
            getattr(frozen_context, "selected_object_id", "") or ""
        ).strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not aoi_id
            or reference is None
        ):
            review_page.set_review_revision_status(
                "无法暂存 AOI 重建",
                "请先选择 AOI、暂停到有效 fixation，并保存一个 Review reference。",
            )
            return
        if not object_id:
            review_page.set_review_revision_status(
                "请先选择对象",
                "当前 fixation 包含多个对象或尚未完成冻结，请先在对象选择器中明确选择一个对象。",
            )
            return
        if frozen_context is None or int(getattr(frozen_context, "frame_index", -1)) != int(frame_index):
            review_page.set_review_revision_status(
                "暂停上下文已过期",
                "当前视频帧已改变，请重新冻结 fixation 后再加入重建待处理项。",
            )
            return
        selection_ranges = tuple(
            getattr(review_page, "selected_frame_ranges", lambda: (review_page.selected_frame_range(),))()
        )
        if not selection_ranges:
            review_page.set_review_revision_status(
                "无法暂存 AOI 重建",
                "请至少选择一个 fixation 或帧范围。",
            )
            return
        review_page.set_review_revision_status(
            "正在暂存 AOI 重建",
            "REBUILD 只记录 reference、目标 AOI 和所选帧段；不会覆盖原始 mapping。",
        )
        self.review_controller.create_rebuild_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            aoi_id,
            str(getattr(reference, "reference_id", "") or ""),
            aoi_id=aoi_id,
            object_id=object_id,
            version_id=review_page.review_display_version_id,
            selection_ranges=selection_ranges,
            operator="reviewer",
        )

    def _prepare_page7_review_context(self, aoi_id: str) -> None:
        """Pause Page7 and resolve the source fixation before edits are enabled."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                "无法冻结 Review 上下文",
                "请确认已选择可审核 recording，并把视频定位到有效 fixation。",
            )
            return
        self.aoi_frame_controller.pause()
        review_page.set_review_revision_status(
            "正在冻结 fixation",
            f"当前帧 {frame_index} · 正在核对同源 event/mapping version。",
        )
        self.review_controller.load_review_fixation_context(
            context.project_id,
            recording_id,
            mapping_run_id,
            frame_index,
            version_id=review_page.review_display_version_id,
            aoi_id=normalized_aoi_id,
            object_id=review_page.review_operation_panel.selected_object_id,
        )

    def _create_page7_unassign_draft(self, aoi_id: str) -> None:
        """Create a current-fixation UNASSIGN draft through ReviewController."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        frozen_context = review_page.review_fixation_context
        object_id = str(
            getattr(frozen_context, "selected_object_id", "") or ""
        ).strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                "解除关联不可用",
                "请在已完成 mapping 的 recording 中暂停到有效 fixation。",
            )
            return
        if not object_id:
            review_page.set_review_revision_status(
                "请先选择对象",
                "当前 fixation 包含多个对象或尚未完成冻结，请在“当前 fixation / 对象”中明确选择一个对象。",
            )
            return
        if frozen_context is None or int(getattr(frozen_context, "frame_index", -1)) != int(frame_index):
            review_page.set_review_revision_status(
                "暂停上下文已过期",
                "当前视频帧已改变，请重新点击“编辑”冻结 fixation 后再解除关联。",
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                "请先暂停视频",
                "解除 AOI 关联只允许作用于已冻结的当前帧/fixation。",
            )
            return
        review_page.set_review_revision_status(
            "正在暂存解除关联",
            "保留 mask、语义和 fixation；当前 AOI assignment 将写入可撤回草稿。",
        )
        self.review_controller.create_unassign_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            frame_index,
            aoi_id=normalized_aoi_id,
            object_id=object_id,
            version_id=review_page.review_display_version_id,
            selection_ranges=tuple(review_page.selected_frame_ranges()),
            operator="reviewer",
        )

    def _create_page7_fixation_decision_draft(self, operation: str) -> None:
        """Queue one fixation keyed decision for the immutable Review parent."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "").strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        frame_index = review_page.review_frame_index
        normalized_operation = str(operation or "").strip().upper()
        allowed = {
            "ASSIGN_FIXATION_AOI",
            "UNASSIGN_FIXATION_AOI",
            "MARK_NON_FIXATION",
            "RESTORE_AUTO_DECISION",
        }
        if normalized_operation not in allowed:
            return
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not review_page.review_is_paused
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                "fixation 修订不可用",
                "请在可审核 recording 中暂停到一个唯一 fixation 后重试。",
            )
            return

        fixation = review_page._review_fixation_for_frame(int(frame_index))
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        if not fixation_id:
            review_page.set_review_revision_status(
                "需要明确选择 fixation",
                "当前帧没有唯一 fixation；请在时间轴或 fixation 条带中选择一个。",
            )
            return
        target_aoi_id = review_page.review_operation_panel.selected_aoi_id
        if normalized_operation == "ASSIGN_FIXATION_AOI" and not target_aoi_id:
            review_page.set_review_revision_status(
                "请先选择 AOI",
                "指定 fixation 前请先在 AOI Library 中选择一个已有 AOI。",
            )
            return
        action_name = {
            "ASSIGN_FIXATION_AOI": "指定当前 AOI",
            "MARK_NON_FIXATION": "标记为 NON_FIXATION",
            "RESTORE_AUTO_DECISION": "恢复自动判定",
        }[normalized_operation]
        review_page.set_review_revision_status(
            "正在暂存 fixation 修订",
            (
                f"正在暂存 {action_name}；原始 V3 fixation 与事件来源保持不变。"
                if normalized_operation != "MARK_NON_FIXATION"
                else "正在暂存移除 AOI 归因；源 fixation 计数/时长、原始事件和自动结果保持不变。"
            ),
        )
        self.review_controller.create_fixation_decision_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            fixation_id,
            normalized_operation,
            target_aoi_id if normalized_operation == "ASSIGN_FIXATION_AOI" else None,
            version_id=review_page.review_display_version_id,
            operator="reviewer",
        )

    def _page7_fixation_commit_scope(
        self,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> tuple[str, str, str, str]:
        """Identify the project/recording/run/source bound to one queued confirm."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        requested_run_id = str(
            mapping_run_id
            or review_page.review_version_history_mapping_run_id
            or review_page.review_mapping_run_id
            or ""
        ).strip()
        source_id = str(
            review_page.analysis_source_id_for_recording(recording_id)
            or "original_scene"
        ).strip()
        return (
            str(getattr(context, "project_id", "") or "").strip(),
            str(recording_id or "").strip(),
            requested_run_id,
            source_id,
        )

    def _commit_page7_fixation_review(
        self, operation: str, target_aoi_id: str, fixation_id: str
    ) -> None:
        """Run the L1 confirmation for one frozen fixation.

        The request carries the identity the operator confirmed; nothing is
        re-read from the widget later, and the commit never publishes.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        normalized_operation = str(operation or "").strip().upper()
        normalized_fixation_id = str(fixation_id or "").strip()
        normalized_target = str(target_aoi_id or "").strip() or None
        if context is None or not recording_id or not mapping_run_id:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                "fixation 修订不可用",
                "请先选择已完成 AOI mapping 的 recording 后重试。",
            )
            return
        if normalized_operation not in FIXATION_REVIEW_OPERATIONS:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                "fixation 修订不可用",
                "未知的修订操作，请重新点击确认。",
            )
            return
        if not normalized_fixation_id:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                "需要明确选择 fixation",
                "当前帧没有唯一 fixation；请在时间轴或 fixation 条带中选择一个后确认。",
            )
            return
        parent_version_id = str(
            review_page.review_display_version_id
            or review_page.review_head_version_id
            or ""
        ).strip()
        if not parent_version_id:
            # The fixation index and decoded frames routinely arrive before
            # the version lineage, so a confirm inside that window is a
            # timing race, not an operator mistake.  Queue the frozen
            # identity and replay it when the history lands.
            self._pending_page7_fixation_commit = (
                recording_id,
                normalized_operation,
                normalized_target or "",
                normalized_fixation_id,
            )
            self._pending_page7_fixation_commit_scope = (
                self._page7_fixation_commit_scope(recording_id)
            )
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                "正在加载 Mapping 版本",
                "版本历史加载完成后将自动提交这条确认；无需重新选择 AOI 或 fixation。",
            )
            if not review_page.review_version_context_loading:
                self._load_page7_review_version_history(recording_id)
                if self._pending_page7_fixation_commit is not None:
                    self._pending_page7_fixation_commit_scope = (
                        self._page7_fixation_commit_scope(recording_id)
                    )
            return
        request = FixationReviewCommitRequest(
            project_id=context.project_id,
            recording_id=recording_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(
                recording_id
            ),
            mapping_run_id=mapping_run_id,
            fixation_id=normalized_fixation_id,
            parent_version_id=parent_version_id,
            operation=normalized_operation,
            target_aoi_id=normalized_target,
            expected_branch_head_id=review_page.review_head_version_id,
            operator="reviewer",
        )
        # A queued confirmation releases its busy state while version history
        # loads. Restore it at dispatch so replay cannot accept a second click
        # against the same immutable head before this write completes.
        review_page.review_operation_panel.set_fixation_saving(True)
        self.review_controller.commit_fixation_review(request)

    def _load_page7_review_session_summary(self) -> None:
        """Read the recording-level Review progress for the settlement area."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        if context is None or not recording_id or not mapping_run_id:
            review_page.set_review_session_summary(None)
            return
        self.review_controller.load_review_session_summary(
            context.project_id,
            recording_id,
            mapping_run_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(
                recording_id
            ),
            version_id=review_page.review_head_version_id,
        )

    def _publish_page7_review_session(self, accept_auto_for_unreviewed: bool) -> None:
        """Publish the reviewed head as this recording's mapping record (L2)."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        head_version_id = str(review_page.review_head_version_id or "").strip()
        if (
            context is None
            or not recording_id
            or not mapping_run_id
            or not head_version_id
        ):
            review_page.set_review_publishing(False)
            review_page.set_review_revision_status(
                "无法发布 review 结果",
                "请先加载该 recording 的 mapping 版本历史后重试。",
            )
            return
        review_page.set_review_publishing(True)
        review_page.set_review_revision_status(
            "正在发布 review 结果",
            "正在把审核中的 head 固化为新的 mapping 记录；完成后 Epoch、"
            "统计与默认载入都会使用该版本。",
        )
        self.review_controller.publish_review_session(
            PublishReviewSessionRequest(
                project_id=context.project_id,
                recording_id=recording_id,
                analysis_source_id=review_page.analysis_source_id_for_recording(
                    recording_id
                ),
                mapping_run_id=mapping_run_id,
                head_version_id=head_version_id,
                accept_auto_for_unreviewed=bool(accept_auto_for_unreviewed),
                operator="reviewer",
            )
        )

    def _on_page7_review_settlement_error(self, error: object) -> None:
        """Release the settlement UI state when a commit/publish fails."""
        code = str(getattr(error, "code", "") or "")
        review_page = self.analysis_workspace.aoi_review_page
        if code.startswith("REVIEW_VERSION_HISTORY"):
            review_page.mark_review_version_history_failed()
            review_page.set_review_version_history(None)
            pending = self._pending_page7_fixation_commit
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            active_recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            ).strip()
            if active_recording_id:
                self._page7_review_version_history_by_recording.pop(
                    active_recording_id, None
                )
            if pending is not None and pending[0] == active_recording_id:
                review_page.clear_fixation_review_saving()
                title = str(
                    getattr(error, "title", "") or "无法读取 Mapping 版本历史"
                )
                detail = str(getattr(error, "message", "") or "").strip()
                review_page.set_review_revision_status(
                    title,
                    (
                        f"{detail} "
                        if detail
                        else ""
                    )
                    + "确认尚未提交。请再次点击确认重试，当前 AOI 与 fixation 仍保留。",
                )
            else:
                review_page.set_review_revision_status(
                    "读取 Mapping 版本历史失败",
                    "版本历史暂时不可用。请重新选择 recording 或在确认时重试。",
                )
            return
        if code.startswith("REVIEW_FIXATION_COMMIT"):
            review_page.clear_fixation_review_saving()
        if code.startswith("REVIEW_PUBLISH") or code.startswith(
            "REVIEW_SESSION_SUMMARY"
        ):
            review_page.set_review_publishing(False)

    def _on_page7_review_fixation_committed(self, result: object) -> None:
        """Apply one L1 confirmation to the review surfaces.

        A staged result (empty ``version_id``) leaves the version graph
        untouched: no display/head switch and no history reload.  The swim
        lane still shows the manual mark immediately because the fixation
        reload below re-reads the head with the staged decisions overlaid.
        A legacy result that already produced a child version keeps the old
        follow-the-child behaviour.
        """
        review_page = self.analysis_workspace.aoi_review_page
        review_page.apply_fixation_review_result(result)
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if not recording_id:
            return
        committed_version_id = str(getattr(result, "version_id", "") or "").strip()
        if not committed_version_id:
            # The staged decision lives in the draft store and is overlaid by
            # the head's fixation view; refreshing the lane is enough.
            self._load_page7_review_fixations(recording_id)
            return
        # The manual result only exists in the committed child version.  Follow
        # that new head before the history/fixation reloads below so the
        # timeline AOI lane shows the manual change immediately instead of
        # re-reading the still-selected parent version.
        review_page.set_review_display_version(committed_version_id)
        # The cached lineage reload below is asynchronous; advancing the
        # head now keeps the next confirmation's expected_branch_head_id
        # correct even if the operator confirms again before it lands.
        review_page.advance_review_head_version(committed_version_id)
        # The head moved to the committed child; the cached lineage would make
        # the next confirmation look like a stale-head conflict.
        self._page7_review_version_history_by_recording.pop(recording_id, None)
        self._load_page7_review_version_history(recording_id)

    def _on_page7_review_published(self, result: object) -> None:
        """Refresh the Review surfaces after the mapping record changed."""
        self.__dict__.get("_published_review_target_cache", {}).clear()
        review_page = self.analysis_workspace.aoi_review_page
        review_page.set_review_publishing(False)
        review_page.set_review_revision_status(
            "已发布为新的 mapping 记录",
            "后续 Epoch、统计与默认载入都会使用该版本。",
        )
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if recording_id:
            # The published pointer moved, so the cached lineage must be
            # re-read instead of serving the pre-publish graph.
            self._page7_review_version_history_by_recording.pop(recording_id, None)
            self._load_page7_review_version_history(recording_id)
        self._load_page7_review_session_summary()

    def _withdraw_page7_review_draft(self, draft_id: str) -> None:
        """Withdraw one draft without changing the effective mapping."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id or not str(draft_id or "").strip():
            return
        review_page.set_review_revision_status(
            "正在删除待处理修订",
            "正在从待处理队列移除；当前有效 mapping 不会改变。",
        )
        self.review_controller.withdraw_review_draft(
            context.project_id,
            recording_id,
            str(draft_id).strip(),
        )

    def _retry_page7_review_draft(self, draft_id: str) -> None:
        """Clear a failed/cancelled draft error and leave it executable."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id or not str(draft_id or "").strip():
            return
        review_page.set_review_revision_status(
            "正在准备重试",
            "正在清除上次失败/取消诊断；下一次执行仍会重新校验 parent head。",
        )
        self.review_controller.retry_review_draft(
            context.project_id,
            recording_id,
            str(draft_id).strip(),
        )

    def _on_page7_review_draft_created(self, draft) -> None:
        """Add a created draft to the visible Page7 pending queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        status = str(getattr(draft, "status", "") or "").lower()
        if (
            _is_page7_executable_review_draft(draft)
            and status in {"draft", "pending", "interrupted", "failed", "cancelled"}
            and draft_id not in pending
        ):
            pending.append(draft_id)
        draft_reference = getattr(draft, "reference", None)
        draft_reference_id = str(
            getattr(draft_reference, "reference_id", "") or ""
        ).strip()
        cached_reference = self._page7_review_references.get(recording_id)
        if (
            draft_reference_id
            and str(getattr(cached_reference, "reference_id", "") or "").strip()
            == draft_reference_id
        ):
            # The durable draft is now the source of truth for this reference;
            # never leave a recording-level singleton cache that can be
            # restored into a later fixation session.
            self._page7_review_references.pop(recording_id, None)
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            if not _is_page7_executable_review_draft(draft):
                # A staged fixation decision is settled by the recording-level
                # publish, so it never appears in the pending queue UI.
                review_page.set_review_revision_status(
                    "已记录人工确认（暂存）",
                    "该确认已暂存；点击“确认 review 完成”后统一生成一个新版本。",
                )
                return
            review_page.upsert_pending_review_draft(draft)
            current_reference = review_page.review_reference
            current_reference_id = str(
                getattr(current_reference, "reference_id", "") or ""
            ).strip()
            if draft_reference_id and current_reference_id == draft_reference_id:
                # The immutable reference is now owned by this durable draft.
                # Clear only the active UI/controller session so the same AOI
                # can immediately start another independent remapping.
                self._page7_review_references.pop(recording_id, None)
                self.aoi_controller.discard_aoi_edit()
                review_page.reset_review_reference_session()
            operation = str(getattr(draft, "operation", "") or "").strip().upper()
            if operation == "MARK_NON_FIXATION":
                hint = (
                    f"已加入 {len(pending)} 项修订；该项会移除 AOI 命中归因，"
                    "源 fixation 计数/时长仍保留。确认后点击“应用修订”生成新的 mapping version。"
                )
            else:
                hint = (
                    f"已加入 {len(pending)} 项修订；确认后点击“应用修订”生成新的 mapping version。"
                )
            review_page.set_review_revision_status("已暂存待处理修订", hint)

    def _on_page7_review_draft_withdrawn(self, draft) -> None:
        """Remove a withdrawn draft from the active Review queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.get(recording_id, [])
        self._page7_review_pending_draft_ids[recording_id] = [
            item for item in pending if item != draft_id
        ]
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page.remove_pending_review_drafts((draft_id,))
            review_page.set_review_revision_status(
                "已删除待处理修订",
                "该修订已从待处理队列移除，原始 mapping 与当前有效版本均未改变。",
            )

    def _on_page7_review_draft_retried(self, draft) -> None:
        """Put a retried draft back into the active Review queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        if _is_page7_executable_review_draft(draft) and draft_id not in pending:
            pending.append(draft_id)
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            if _is_page7_executable_review_draft(draft):
                review_page.upsert_pending_review_draft(draft)
            review_page.set_review_revision_status(
                "修订已回到待处理队列",
                "可以继续点击“执行待处理修订”；执行仍会再次校验当前 branch head。",
            )

    def _on_page7_review_drafts_loaded(self, drafts) -> None:
        """Restore pending Page7 drafts after entering a recording."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id:
            return
        self._on_page7_review_drafts_loaded_for_recording(recording_id, drafts)

    def _on_page7_review_drafts_loaded_for_recording(
        self,
        recording_id: str,
        drafts,
    ) -> None:
        """Cache one recording's drafts without changing the active recording."""
        recording_id = str(recording_id or "").strip()
        if not recording_id:
            return
        review_page = self.analysis_workspace.aoi_review_page
        all_drafts = tuple(drafts or ())
        self._page7_review_drafts_by_recording[recording_id] = {
            str(getattr(item, "draft_id", "") or ""): item
            for item in all_drafts
            if str(getattr(item, "draft_id", "") or "")
        }
        pending = [
            str(getattr(item, "draft_id", "") or "")
            for item in all_drafts
            if _is_page7_executable_review_draft(item)
            and str(getattr(item, "status", "") or "").lower()
            in {"draft", "pending", "interrupted", "failed", "cancelled"}
            and str(getattr(item, "draft_id", "") or "")
        ]
        self._page7_review_pending_draft_ids[recording_id] = list(dict.fromkeys(pending))
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page.set_pending_review_drafts(
                tuple(item for item in all_drafts if _is_page7_executable_review_draft(item))
            )
            review_page.set_pending_review_draft_count(len(pending))

    def _review_page_is_visible(self) -> bool:
        """Return whether the AOI Review page is the workspace's current page."""
        workspace = getattr(self, "analysis_workspace", None)
        stack = getattr(workspace, "stack", None)
        review_page = getattr(workspace, "aoi_review_page", None)
        if stack is None or review_page is None:
            return False
        return stack.currentWidget() is review_page

    def _on_page7_review_version_history_loaded(self, history) -> None:
        """Cache version history and refresh the active immutable view."""
        recording_id = str(getattr(history, "recording_id", "") or "").strip()
        if not recording_id:
            return
        self._page7_review_version_history_by_recording[recording_id] = history
        review_page = self.analysis_workspace.aoi_review_page
        active_recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "")
            or getattr(review_page, "_review_fixation_load_recording_id", "")
            or ""
        ).strip()
        if active_recording_id != recording_id:
            return
        versions = tuple(getattr(history, "versions", ()) or ())
        head_version_id = str(
            getattr(history, "current_version_id", "") or ""
        ).strip()
        requested_run_id = str(
            getattr(history, "mapping_run_id", "") or ""
        ).strip()
        head = next(
            (
                version
                for version in versions
                if str(getattr(version, "version_id", "") or "").strip()
                == head_version_id
            ),
            None,
        )
        if (
            head is None
            or str(getattr(head, "mapping_run_id", "") or "").strip()
            != requested_run_id
        ):
            # Aggregate history may include older runs, but none of them can
            # become the parent for a confirmation against the requested run.
            # Reject before the panel's compatibility fallback sees the list.
            review_page.set_review_version_history(None)
            review_page.mark_review_version_history_failed()
            self._page7_review_version_history_by_recording.pop(recording_id, None)
            pending = self._pending_page7_fixation_commit
            if pending is not None and pending[0] == recording_id:
                self._pending_page7_fixation_commit = None
                self._pending_page7_fixation_commit_scope = None
                review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                "没有可用的 Mapping 版本",
                "所选 Mapping run 没有可作为父版本的审核 head；确认尚未提交。请重新载入该 run 的版本历史后重试。",
            )
            return
        if not review_page.set_review_version_history(history):
            pinned_source_id = review_page.review_mapping_source_id(history)
            if pinned_source_id and not self._review_page_is_visible():
                # Selecting the pinned source switches the shared video source
                # and reloads the scene, so it must not run while Review is
                # hidden. The sub-page handler applies it on activation.
                self._pending_review_pinned_source[recording_id] = (
                    pinned_source_id,
                    history,
                )
                review_page.set_review_revision_status(
                    "Mapping 版本绑定其他数据源",
                    "该 Mapping 版本基于另一个数据源；打开审核页时将显示该版本对应的视频。",
                )
                log_event(
                    "aoi.review_mapping_source_deferred",
                    "Review deferred the mapping-pinned source until the Review page is visible",
                    level="INFO",
                    recording_id=recording_id,
                    mapping_run_id=getattr(history, "mapping_run_id", None),
                    analysis_source_id=pinned_source_id,
                )
                return
            self._apply_review_pinned_source(
                review_page,
                recording_id,
                history,
                pinned_source_id,
            )
            return
        review_page.set_review_revision_status(
            "可开始审核",
            "",
        )
        self._load_page7_review_fixations(recording_id)
        self._load_aoi_review_frame_data()
        self._flush_pending_page7_fixation_commit()

    def _apply_review_pinned_source(
        self,
        review_page,
        recording_id: str,
        history,
        pinned_source_id: str | None,
    ) -> None:
        """Select the mapping-pinned source or report that the version is queued."""
        if pinned_source_id and review_page.select_review_mapping_source(
            pinned_source_id
        ):
            log_event(
                "aoi.review_mapping_source_selected",
                "Review selected the immutable source pinned by its mapping version",
                level="INFO",
                recording_id=recording_id,
                mapping_run_id=getattr(history, "mapping_run_id", None),
                analysis_source_id=pinned_source_id,
            )
            return
        review_page.mark_review_version_history_failed()
        review_page.set_review_revision_status(
            "Mapping 版本与当前视频来源不匹配",
            "无法打开该版本绑定的视频来源；确认尚未提交。请切换回该版本来源后重试。",
        )
        log_event(
            "aoi.review_version_history_queued",
            "Review version history is waiting for its matching source",
            level="INFO",
            recording_id=recording_id,
            mapping_run_id=getattr(history, "mapping_run_id", None),
            analysis_source_id=pinned_source_id,
        )

    def _on_review_pinned_source_sub_page_changed(self, index: int) -> None:
        """Apply a deferred mapping-pinned Review source once Review is shown."""
        if index != 7:
            return
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        pending = self._pending_review_pinned_source.pop(recording_id, None)
        if pending is not None:
            pinned_source_id, history = pending
            self._apply_review_pinned_source(
                review_page,
                recording_id,
                history,
                pinned_source_id,
            )
            return
        # A history queued while Review was visible may still be waiting for
        # its source; retry it now that the page is the active one again.
        retry = getattr(review_page, "retry_pending_review_mapping_source", None)
        if callable(retry):
            retry()

    def _flush_pending_page7_fixation_commit(self) -> None:
        """Replay a confirm that was queued while the lineage was loading."""
        pending = self._pending_page7_fixation_commit
        if pending is None:
            return
        recording_id, operation, target_aoi_id, fixation_id = pending
        review_page = self.analysis_workspace.aoi_review_page
        active_recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if (
            active_recording_id != recording_id
            or not review_page.review_recording_available(recording_id)
        ):
            # The operator moved to another recording; the queued identity is
            # stale and dropping it is the safe outcome.
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            return
        pending_scope = self._pending_page7_fixation_commit_scope
        if pending_scope is not None:
            current_scope = self._page7_fixation_commit_scope(recording_id)
            selected_run_id = str(review_page.review_mapping_run_id or "").strip()
            if (
                current_scope != pending_scope
                or (
                    pending_scope[2]
                    and selected_run_id
                    and selected_run_id != pending_scope[2]
                )
            ):
                self._pending_page7_fixation_commit = None
                self._pending_page7_fixation_commit_scope = None
                review_page.set_review_revision_status(
                    "确认未提交",
                    "等待版本历史期间，项目、recording、Mapping run 或视频来源已变化。请确认当前 fixation 后重新提交。",
                )
                return
        if (
            not review_page.review_head_version_id
            or not review_page.review_display_version_id
        ):
            review_page.set_review_revision_status(
                "没有可用的 Mapping 版本",
                "版本历史没有返回可用的父版本；确认尚未提交。请重新载入版本历史后重试。",
            )
            return
        self._pending_page7_fixation_commit = None
        self._pending_page7_fixation_commit_scope = None
        self._commit_page7_fixation_review(operation, target_aoi_id, fixation_id)

    def _on_page7_review_source_loaded(self, source) -> None:
        """Finish queued Review initialization after source/recording selection."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(source, "recording_id", "") or "").strip()
        if not recording_id:
            return
        if str(getattr(review_page, "_page6_current_recording_id", "") or "").strip() != recording_id:
            return
        # A source can reuse the same recording/run/version identifiers while
        # pointing at a different immutable video package.  Discard any range
        # reads from the previous source before warming this one.
        self.review_controller.invalidate_mapping_frame_prefetch()
        review_page._review_mapping_prefetch_key = None
        if not self._review_page_is_visible():
            return
        if (
            not review_page.review_version_context_loading
            and recording_id in self._page7_review_version_history_by_recording
        ):
            if not review_page.review_version_context_loaded:
                self._on_page7_review_version_history_loaded(
                    self._page7_review_version_history_by_recording[recording_id]
                )
            elif review_page.review_head_version_id:
                self._load_page7_review_fixations(recording_id)
                self._load_aoi_review_frame_data()

    def _prefetch_page7_review_current_fixation(self, _fixation=None) -> None:
        """Warm Review ranges after a snapshot or fixation transition only."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        context = self.project_context.current_context
        frame = review_page.video_canvas.current_frame
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if context is None or frame is None or not recording_id or not run_ids:
            return
        if review_page.review_recording_available(recording_id):
            self._prefetch_page7_review_mapping_frames(
                review_page,
                context.project_id,
                recording_id,
                run_ids,
                int(frame.frame_index),
            )

    def _prefetch_page7_review_first_mapped_fixation(self, review_page) -> bool:
        """Warm the first source-mapped fixation before playback starts.

        Review can receive its fixation index before the first decoded frame
        (and the shared player may initially be positioned near the preview
        seek point).  Warming only the current playhead then leaves the first
        mapped interval cold, so the video reaches it before its mask DTO is
        available.  The first fixation range is bounded by the controller's
        normal prefetch limit and remains source/version pinned.
        """
        context = self.project_context.current_context
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if context is None or not recording_id or not run_ids:
            return False
        if not review_page.review_recording_available(recording_id):
            return False

        source_resolver = getattr(review_page, "analysis_source_id_for_recording", None)
        source_id = str(
            source_resolver(recording_id)
            if callable(source_resolver)
            else "original_scene"
        ).strip() or "original_scene"
        # Preserve the original-scene Review path.  This warm-up is needed for
        # source-pinned external mapping, where the first action frame can be
        # far from the shared video's initial decoder position.
        if source_id == "original_scene":
            return False

        fixations = tuple(getattr(review_page, "_review_fixations", ()) or ())
        normalized: list[tuple[int, int]] = []
        for fixation in fixations:
            try:
                start = int(getattr(fixation, "start_frame"))
                end = int(getattr(fixation, "end_frame"))
            except (AttributeError, TypeError, ValueError):
                continue
            start = max(0, start)
            normalized.append((start, max(start, end)))
        if not normalized:
            return False
        first_start, first_end = min(normalized, key=lambda item: (item[0], item[1]))
        max_frames = min(
            self.review_controller._MAPPING_PREFETCH_MAX_FRAMES,
            max(1, first_end - first_start + 1),
        )
        current_frame = getattr(
            getattr(review_page, "video_canvas", None), "current_frame", None
        )
        desired_frame = getattr(current_frame, "frame_index", None)
        if desired_frame is not None:
            try:
                desired_frame = int(desired_frame)
            except (TypeError, ValueError):
                desired_frame = None
        kwargs = {
            "max_frames": max_frames,
            "analysis_source_id": source_id,
        }
        if desired_frame is not None and first_start <= desired_frame <= first_end:
            kwargs["desired_frame_index"] = desired_frame
        version_id = review_page.review_display_version_id
        if version_id:
            return bool(
                self.review_controller.prefetch_mapping_frame_data_for_version_range_async(
                    context.project_id,
                    recording_id,
                    version_id,
                    first_start,
                    first_end,
                    **kwargs,
                )
            )
        return bool(
            self.review_controller.prefetch_mapping_frame_data_range_async(
                context.project_id,
                recording_id,
                run_ids,
                first_start,
                first_end,
                **kwargs,
            )
        )

    def _refresh_page7_review_overlay_after_fixations(self, _fixations) -> None:
        """Rebind the visible frame after a versioned fixation snapshot lands.

        A Review child keeps the same mapping run as its parent.  The video
        controller can therefore deliver a frame before the versioned
        fixation index finishes loading.  Re-requesting the current frame at
        this boundary prevents the old/empty payload from winning the paint
        race after a remapping batch completes.
        """
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if recording_id and review_page.review_recording_available(recording_id):
            self._load_aoi_review_frame_data()
            self._prefetch_page7_review_first_mapped_fixation(review_page)
            self._prefetch_page7_review_current_fixation()

    def _on_page7_review_version_selected(self, version_id: str) -> None:
        """Switch the displayed version without changing the published pointer."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "").strip()
        history = self._page7_review_version_history_by_recording.get(recording_id)
        normalized_version_id = str(version_id or "").strip()
        valid_ids = {
            str(getattr(version, "version_id", "") or "").strip()
            for version in tuple(getattr(history, "versions", ()) or ())
        }
        if not recording_id or normalized_version_id not in valid_ids:
            return
        review_page.set_review_display_version(normalized_version_id)
        self._load_page7_review_fixations(recording_id)
        self._load_aoi_review_frame_data()
        is_current = normalized_version_id == str(
            getattr(history, "current_version_id", "") or ""
        )
        review_page.set_review_revision_status(
            "当前版本" if is_current else "可修订历史版本",
            "已切换显示版本；该版本作为不可变父版本，新的 Review 修订会生成后续版本，不覆盖历史版本。"
            if not is_current
            else "当前有效 branch head，可继续在暂停 fixation 上创建 Review 修订。",
        )

    def _delete_page7_review_version(self, recording_id: str, version_id: str) -> None:
        context = self.project_context.current_context if self.project_context else None
        project_id = str(getattr(context, "project_id", "") or "default")
        self.review_controller.delete_mapping_version(project_id, recording_id, version_id)

    def _on_page7_mapping_version_deleted(self, recording_id: str, version_id: str) -> None:
        self.__dict__.get("_published_review_target_cache", {}).clear()
        self._page7_review_version_history_by_recording.pop(recording_id, None)
        review_page = self.analysis_workspace.aoi_review_page
        if hasattr(review_page, "on_mapping_version_deleted"):
            review_page.on_mapping_version_deleted(recording_id, version_id)
        context = self.project_context.current_context if self.project_context else None
        project_id = str(getattr(context, "project_id", "") or "default")
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        try:
            runs = self.review_controller.review_port.list_mapping_runs(project_id, recording_id, source_id)
            review_page.set_mapping_runs(recording_id, runs)
        except Exception:
            pass
        self._load_page7_review_version_history(recording_id)

    def _execute_page7_pending_reviews(self) -> None:
        """Execute pending edits in immutable parent-version/branch groups.

        A Review draft freezes the version and branch it was reviewed against.
        Combining drafts from two parents in one batch is intentionally
        rejected by V01, so the UI must preserve that boundary instead of
        treating a recording-wide pending list as one executable operation.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id:
            return
        # The pending queue is durable, while a SAM2 candidate/reference can
        # still be only page-local state.  Never let an older UNASSIGN draft
        # make the execute action silently discard the current REBUILD intent.
        # Keep this guard in Bootstrap as well as the button state so direct
        # signal calls and races with asynchronous SAM2 callbacks are safe.
        execution_block_reason = getattr(review_page, "review_execution_block_reason", None)
        if execution_block_reason:
            review_page.set_review_revision_status(
                "无法执行 Review 修订",
                f"{execution_block_reason} 已暂存的其他修订仍保留在队列中。",
            )
            return
        if self._page7_review_batch_creating_group is not None or self._page7_review_batch_queue:
            review_page.set_review_revision_status(
                "Review 批次执行中",
                "当前待处理修订正在创建或执行，请等待当前批次完成。",
            )
            return

        groups: dict[tuple[str, str, str], list[str]] = {}
        for current_recording_id, pending_ids in self._page7_review_pending_draft_ids.items():
            cached_drafts = self._page7_review_drafts_by_recording.get(
                current_recording_id, {}
            )
            for draft_id in pending_ids:
                draft = cached_drafts.get(draft_id)
                if draft is None:
                    continue
                # Older UNASSIGN/REBUILD rows can still be present in the
                # persisted cache for audit history, but Page7 must never
                # turn them into a new executable batch.
                if not _is_page7_executable_review_draft(draft):
                    continue
                parent_version_id = str(
                    getattr(draft, "parent_version_id", "") or ""
                ).strip()
                branch_id = str(getattr(draft, "branch_id", "") or "").strip()
                if not parent_version_id or not branch_id:
                    continue
                groups.setdefault(
                    (str(current_recording_id), parent_version_id, branch_id), []
                ).append(str(draft_id))
        if not groups:
            review_page.set_review_revision_status("没有待处理修订", "请先在暂停 fixation 上暂存一项 Review 决定。")
            return

        # Start with the version currently being inspected, then proceed in a
        # deterministic order.  Each group produces one child version and can
        # therefore report its own progress rather than failing before work
        # ever reaches the worker.
        selected_version_id = str(review_page.review_display_version_id or "")
        ordered_groups = sorted(
            groups.items(),
            key=lambda item: (
                item[0][0] != recording_id,
                item[0][1] != selected_version_id,
                item[0],
                item[0][1],
                item[0][2],
            ),
        )
        self._page7_review_batch_queue = [
            {
                "recording_id": group_key[0],
                "parent_version_id": group_key[1],
                "branch_id": group_key[2],
                "draft_ids": tuple(draft_ids),
            }
            for group_key, draft_ids in ordered_groups
        ]
        self._start_next_page7_review_batch()

    def _start_next_page7_review_batch(self) -> None:
        """Create the next compatible Review batch and show immediate feedback."""
        if self._page7_review_batch_creating_group is not None:
            return
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not self._page7_review_batch_queue:
            return
        group = self._page7_review_batch_queue[0]
        draft_ids = tuple(group["draft_ids"])
        if not draft_ids:
            self._page7_review_batch_queue.pop(0)
            self._start_next_page7_review_batch()
            return
        self._page7_review_batch_creating_group = group
        review_page.set_review_batch_running(True)
        review_page.set_review_revision_status(
            "正在创建 Review 批次",
            "正在冻结 "
            f"{group['recording_id']} 的 {len(draft_ids)} 项修订 "
            f"(父版本 {group['parent_version_id']})。",
        )
        self.review_controller.create_review_batch(
            context.project_id,
            draft_ids,
            publish_for_statistics=True,
            idempotency_key=(
                "page7-review:"
                f"{group['recording_id']}:{group['parent_version_id']}:"
                f"{group['branch_id']}:{','.join(draft_ids)}"
            ),
        )

    def _on_page7_review_batch_created(self, batch) -> None:
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        batch_id = str(getattr(batch, "batch_id", "") or "")
        group = self._page7_review_batch_creating_group
        if context is None or group is None or not batch_id:
            return
        if self._page7_review_batch_queue and self._page7_review_batch_queue[0] is group:
            self._page7_review_batch_queue.pop(0)
        self._page7_review_batch_creating_group = None
        recording_id = str(group["recording_id"])
        pending_recordings = {
            draft_id: recording_id for draft_id in tuple(group["draft_ids"])
        }
        self._page7_review_batch_draft_recordings[batch_id] = pending_recordings
        recording_order = tuple(dict.fromkeys(pending_recordings.values()))
        active_recording = (
            recording_id if recording_id in recording_order else recording_order[0]
        )
        self._page7_review_batch_active_recording[batch_id] = active_recording
        self._page7_review_batch_ids[active_recording] = batch_id
        review_page.set_review_batch_running(True)
        review_page.set_review_revision_status(
            "Review 批次执行中",
            f"正在处理 {active_recording}；每个 recording 都以自己的 branch head 为 parent，原始 mapping 不会覆盖。",
        )
        self.review_controller.execute_review_batch(
            context.project_id,
            active_recording,
            batch_id,
            created_by="reviewer",
        )

    def _on_page7_review_batch_creation_failed(self, error: object) -> None:
        """Release the optimistic progress card when synchronous creation fails."""
        if self._page7_review_batch_creating_group is None:
            return
        self._page7_review_batch_creating_group = None
        # Keep every persisted draft in its queue.  The user can correct or
        # delete the incompatible item and explicitly retry; silently moving
        # on would hide the failed group behind later child versions.
        self._page7_review_batch_queue.clear()
        review_page = self.analysis_workspace.aoi_review_page
        message = str(
            getattr(error, "message", "")
            or getattr(error, "title", "")
            or "请检查待处理修订后重试。"
        )
        review_page.set_review_batch_running(False)
        review_page.set_review_revision_status(
            "Review 批次创建失败",
            f"{message}；待处理项仍保留，可调整后重新执行。",
        )

    def _on_page7_review_batch_finished(self, result) -> None:
        review_page = self.analysis_workspace.aoi_review_page
        review_page.set_review_batch_running(False)
        batch = getattr(result, "batch", None)
        batch_id = str(getattr(batch, "batch_id", "") or "")
        recording_id = self._page7_review_batch_active_recording.get(batch_id) or str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        )
        status = str(getattr(batch, "status", "") or "").lower()
        draft_recordings = self._page7_review_batch_draft_recordings.get(batch_id, {})
        item_statuses = dict(getattr(batch, "item_statuses", ()) or ())
        committed = dict(getattr(batch, "committed_version_ids", ()) or ())
        for draft_id, draft_recording_id in draft_recordings.items():
            if item_statuses.get(draft_id) == "completed":
                pending = self._page7_review_pending_draft_ids.get(draft_recording_id, [])
                self._page7_review_pending_draft_ids[draft_recording_id] = [
                    item for item in pending if item != draft_id
                ]
                self._page7_review_drafts_by_recording.get(draft_recording_id, {}).pop(
                    draft_id, None
                )
                if str(
                    getattr(review_page, "_page6_current_recording_id", "") or ""
                ) == draft_recording_id:
                    review_page.remove_pending_review_drafts((draft_id,))

        remaining_recordings = tuple(
            current_recording_id
            for current_recording_id in dict.fromkeys(draft_recordings.values())
            if current_recording_id not in committed
        )
        if status == "partial" and remaining_recordings:
            next_recording = remaining_recordings[0]
            self._page7_review_batch_active_recording[batch_id] = next_recording
            self._page7_review_batch_ids[next_recording] = batch_id
            review_page.set_review_batch_running(True)
            review_page.set_review_revision_status(
                "Review 批次部分完成",
                f"{recording_id} 已提交；继续处理 {next_recording}，失败项可单独重试。",
            )
            context = self.project_context.current_context
            if context is not None:
                self.review_controller.execute_review_batch(
                    context.project_id,
                    next_recording,
                    batch_id,
                    created_by="reviewer",
                )
            return
        if status != "completed":
            context = self.project_context.current_context
            if context is not None:
                self._load_page7_review_drafts_for_project()
            review_page.set_review_revision_status(
                "Review 批次未完成",
                f"批次状态：{status or 'unknown'}；草稿仍保留，可检查日志后重试。",
            )
            return
        if recording_id:
            review_page.set_pending_review_draft_count(
                len(self._page7_review_pending_draft_ids.get(recording_id, ()))
            )
        versions = tuple(getattr(result, "versions", ()) or ())
        current_version = versions[-1] if versions else None
        page_is_active_recording = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ) == recording_id
        if current_version is not None and page_is_active_recording:
            review_page.set_review_display_version(current_version.version_id)
            self._load_page7_review_version_history(recording_id)
            # The child version may change assignment membership. Refresh the
            # complete fixation index before repainting the current frame so
            # the timeline cannot continue to show the parent AOI bars.
            self._load_page7_review_fixations(recording_id)
            version_label = f"{current_version.version_id} (v{current_version.version_number})"
        else:
            version_label = "新版本"
        review_page.set_review_revision_status(
            "Review 修订已提交",
            f"已生成 {version_label}；解除关联保留 mask/语义/fixation，当前画面将刷新为有效结果。",
        )
        if page_is_active_recording:
            self._load_aoi_review_frame_data()
        if self._page7_review_batch_queue:
            self._start_next_page7_review_batch()

    def _on_page7_review_batch_cancelled(self, _task_id: str) -> None:
        review_page = self.analysis_workspace.aoi_review_page
        review_page.set_review_batch_running(False)
        context = self.project_context.current_context
        if context is not None:
            self._load_page7_review_drafts_for_project()
        review_page.set_review_revision_status(
            "Review 修订已取消",
            "当前推理已停止；未提交 child version，待处理草稿保留，可稍后重试。",
        )

    def _load_event_scene_recording(self, recording_id: str) -> None:
        """Load the selected Event scene video through the shared AOI player."""
        context = self.project_context.current_context
        if context is None or not recording_id:
            return
        self._begin_recording_load_measurement(
            "event", context.project_id, recording_id, source_id="original_scene"
        )
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id="original_scene"
        )
        selected_run_id = getattr(
            self.analysis_workspace.event_detection_page,
            "_visual_event_run_id",
            None,
        )
        self._load_event_playback_artifacts(
            context.project_id,
            recording_id,
            selected_run_id or NATIVE_EVENT_RUN_ID,
        )
        self.analysis_controller.load_visual_event_runs(
            context.project_id,
            recording_id,
        )

    def _event_page_accepts_recording(self, recording_id: str | None) -> bool:
        page = self.analysis_workspace.event_detection_page
        expected = getattr(page, "_visual_recording_id", None) or getattr(
            page, "_current_recording_id", None
        )
        return bool(expected and recording_id and expected == recording_id)

    def _set_event_scene_source(self, source) -> None:
        if (
            source is not None
            and getattr(source, "analysis_source_id", "original_scene") != "original_scene"
        ):
            return
        if self._event_page_accepts_recording(getattr(source, "recording_id", None)):
            self.analysis_workspace.event_detection_page.set_scene_video_source(source)

    def _set_event_scene_playback_state(self, state) -> None:
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            self.analysis_workspace.event_detection_page.set_scene_playback_state(state)

    def _set_event_scene_frame(self, presentation) -> None:
        if not (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == 1
        ):
            return
        if getattr(self.aoi_frame_controller, "current_source_id", None) != "original_scene":
            return
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            page = self.analysis_workspace.event_detection_page
            page.set_scene_frame_presentation(presentation)
            self._request_event_gaze_window_at(presentation.frame_time_us)
            if self._recording_load_perf.enabled:
                self._record_recording_frame_milestone(
                    "event",
                    self.aoi_frame_controller.source,
                    presentation,
                    presented=True,
                )

    def _restore_active_aoi_player_snapshot(self, snapshot) -> None:
        """Repaint the visible video surface without restarting overlay reads."""
        source = getattr(snapshot, "source", None)
        if source is None:
            return
        context = self.project_context.current_context
        if context is None or str(getattr(source, "project_id", "")) != str(context.project_id):
            return

        presentation = getattr(snapshot, "presentation", None)
        state = getattr(snapshot, "playback_state", None)
        if self.router.current_route is PrimaryRoute.ANALYSIS:
            index = self.analysis_workspace.stack.currentIndex()
            if index == 1:
                page = self.analysis_workspace.event_detection_page
                source_id = str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                )
                if (
                    source_id != "original_scene"
                    or not self._event_page_accepts_recording(
                        getattr(source, "recording_id", None)
                    )
                ):
                    return
                self._record_recording_source_resolved("event", source)
                page_needs_gaze_restore = (
                    getattr(page, "_scene_source", None) != source
                    or not getattr(page, "_scene_gaze_samples", ())
                )
                if getattr(page, "_scene_source", None) != source:
                    page.set_scene_video_source(source)
                if state is not None:
                    page.set_scene_playback_state(state)
                if presentation is not None:
                    self._record_recording_frame_milestone(
                        "event", source, presentation, presented=False
                    )
                    page.set_scene_frame_presentation(presentation)
                    self._request_event_gaze_window_at(
                        presentation.frame_time_us,
                        force_publish=page_needs_gaze_restore,
                    )
                    self._record_recording_frame_milestone(
                        "event", source, presentation, presented=True
                    )
                return

            if index in {3, 7}:
                page = (
                    self.analysis_workspace.aoi_page
                    if index == 3
                    else self.analysis_workspace.aoi_review_page
                )
                recording_id = str(getattr(source, "recording_id", "") or "")
                expected_source_id = page.analysis_source_id_for_recording(recording_id)
                if str(getattr(source, "analysis_source_id", "original_scene")) != str(
                    expected_source_id
                ):
                    return
                page_name = "aoi_define" if index == 3 else "aoi_review"
                self._record_recording_source_resolved(page_name, source)
                if getattr(page, "_page6_source", None) != source:
                    # A same-pixel source revision can carry new overlay
                    # lineage.  Update the page's descriptor through the
                    # scoped snapshot path, then restore the cached frame
                    # below; do not replay source_loaded's broad consumers.
                    page.set_source(source)
                else:
                    page.ensure_page6_source(source)
                rate_combo = getattr(page, "frame_rate_combo", None)
                if rate_combo is not None:
                    rates = (0.25, 0.5, 1.0, 2.0)
                    playback_rate = float(getattr(snapshot, "playback_rate", 1.0) or 1.0)
                    nearest_index = min(
                        range(len(rates)),
                        key=lambda index: abs(rates[index] - playback_rate),
                    )
                    rate_combo.blockSignals(True)
                    rate_combo.setCurrentIndex(nearest_index)
                    rate_combo.blockSignals(False)
                page.restore_page6_playback_position(
                    getattr(snapshot, "current_frame_index", None)
                )
                if state is not None:
                    page.set_playback_state(state)
                if presentation is not None:
                    self._record_recording_frame_milestone(
                        page_name, source, presentation, presented=False
                    )
                    page.set_frame_presentation(presentation)
                    self._record_recording_frame_milestone(
                        page_name, source, presentation, presented=True
                    )
                return

        if self.router.current_route is PrimaryRoute.REVIEW:
            review_context = self.review_workspace.review_context_ids
            if review_context is None:
                return
            project_id, recording_id, _event_run_id = review_context
            if (
                str(project_id) != str(source.project_id)
                or str(recording_id) != str(source.recording_id)
            ):
                return
            expected_source_id = self._page_analysis_source_id(
                self.analysis_workspace.aoi_review_page,
                str(recording_id),
            )
            if str(getattr(source, "analysis_source_id", "original_scene")) != str(
                expected_source_id
            ):
                return
            self._record_recording_source_resolved("review", source)
            self.review_workspace.set_video_source(source)
            if presentation is not None:
                self._record_recording_frame_milestone(
                    "review", source, presentation, presented=False
                )
                self.review_workspace.set_frame_presentation(presentation)
                self._record_recording_frame_milestone(
                    "review", source, presentation, presented=True
                )

    def _on_aoi_source_overlay_scope_changed(self, old_source, new_source) -> None:
        """Refresh scoped overlays while retaining an identical decoded frame."""
        if old_source is None or new_source is None:
            return
        project_id = str(getattr(new_source, "project_id", "") or "")
        recording_id = str(getattr(new_source, "recording_id", "") or "")
        source_id = str(
            getattr(new_source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        if (
            not project_id
            or not recording_id
            or str(getattr(old_source, "project_id", "") or "") != project_id
            or str(getattr(old_source, "recording_id", "") or "") != recording_id
            or str(getattr(old_source, "analysis_source_id", "original_scene") or "original_scene")
            != source_id
        ):
            return
        active_context = self.project_context.current_context
        if active_context is None or str(active_context.project_id) != project_id:
            return

        source_key = (project_id, recording_id, source_id)
        self._analysis_source_gaze_samples.pop(source_key, None)

        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page._clear_review_mapping_data()
            review_page._review_mapping_prefetch_key = None
            review_page.set_review_fixations(())
            self.review_controller.invalidate_mapping_frame_prefetch()

        is_synced_source = (
            source_id.startswith("sync:")
            or str(getattr(new_source, "analysis_source_kind", "") or "")
            == "synced_external"
        )
        if is_synced_source:
            for page in (
                self.analysis_workspace.aoi_page,
                review_page,
            ):
                page.set_analysis_source_overlay(source_id, (), ())
            self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                source_id, (), replace=True
            )
            # The request key is intentionally superseded even when the source
            # id stays the same: the projection/alignment revision changed.
            self._analysis_source_overlay_generation += 1
            self._analysis_source_overlay_active_key = None
            self._analysis_source_overlay_inflight = None
            self._load_analysis_source_overlay(
                project_id,
                recording_id,
                source_id=source_id,
            )
        else:
            for page in (
                self.analysis_workspace.aoi_page,
                review_page,
            ):
                page.set_events(())
                page.set_gaze_samples(())
            self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                source_id, (), replace=True
            )
            event_page = self.analysis_workspace.event_detection_page
            if self._event_page_accepts_recording(recording_id):
                event_page.set_events(())
                event_page.set_gaze_samples(())
                self._event_playback_request_key = None
                selected_event_run_id = str(
                    getattr(new_source, "event_run_id", None)
                    or getattr(event_page, "_visual_event_run_id", None)
                    or NATIVE_EVENT_RUN_ID
                )
                self._load_event_playback_artifacts(
                    project_id,
                    recording_id,
                    selected_event_run_id,
                )
            selected_event_run_id = str(
                getattr(new_source, "event_run_id", None)
                or (
                    getattr(event_page, "_visual_event_run_id", None)
                    if self._event_page_accepts_recording(recording_id)
                    else None
                )
                or NATIVE_EVENT_RUN_ID
            )
            self.review_controller.load_events_async(
                project_id,
                recording_id,
                selected_event_run_id,
            )
            self.review_controller.load_gaze_batch_async(
                project_id,
                recording_id,
                offset=0,
                limit=5000,
            )

        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            self._load_page7_review_fixations(recording_id)
            if (
                self.router.current_route is PrimaryRoute.ANALYSIS
                and self.analysis_workspace.stack.currentIndex() == 7
            ):
                self._load_aoi_review_frame_data(
                    self.aoi_frame_controller.current_presentation
                )

        if self.router.current_route is PrimaryRoute.REVIEW:
            review_context = self.review_workspace.review_context_view
            context_ids = self.review_workspace.review_context_ids
            if (
                review_context is not None
                and context_ids is not None
                and str(context_ids[0]) == project_id
                and str(context_ids[1]) == recording_id
            ):
                # A cached mask can belong to the previous projection even
                # when the pixels and selected mapping version are unchanged.
                self.review_workspace.set_mapping_masks([])
                if is_synced_source:
                    self.review_workspace.set_events([])
                    self.review_workspace.set_gaze_samples([])
                version_id = (
                    self.review_workspace.display_version_id
                    or review_context.selected_version.version_id
                )
                self._load_review_frame_overlay_for_version(
                    version_id,
                    self.aoi_frame_controller.current_frame_index,
                )

    def _set_event_scene_error(self, error) -> None:
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            self.analysis_workspace.event_detection_page.set_scene_video_error(error)

    def _load_event_playback_artifacts(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> None:
        """Load Event-player artefacts once, without refreshing other pages."""
        page = self.analysis_workspace.event_detection_page
        source_id = str(
            getattr(self.aoi_frame_controller, "current_source_id", None)
            or "original_scene"
        )
        request_key = (project_id, recording_id, source_id, event_run_id)
        if self._event_playback_request_key == request_key:
            return
        self._event_playback_request_key = request_key
        self._event_gaze_published_bucket = None
        gaze_context = EventGazePlaybackContext(
            project_id=str(project_id),
            recording_id=str(recording_id),
            source_id=source_id,
            event_run_id=str(event_run_id),
        )
        self._event_gaze_window_buffer.activate(gaze_context)
        self._event_playback_load_generation = (
            getattr(self, "_event_playback_load_generation", 0) + 1
        )
        generation = self._event_playback_load_generation
        # Only the accepted request may clear the player; a deduplicated
        # request returns above and leaves the visible source untouched.
        page.begin_event_source_load(project_id, recording_id, event_run_id)

        def accepts_current_selection() -> bool:
            context = self.project_context.current_context
            return bool(
                generation == self._event_playback_load_generation
                and context is not None
                and context.project_id == project_id
                and self._event_page_accepts_recording(recording_id)
                and getattr(page, "_visual_event_run_id", None) == event_run_id
                and str(
                    getattr(self.aoi_frame_controller, "current_source_id", None)
                    or "original_scene"
                ) == source_id
                and self._event_gaze_window_buffer.context == gaze_context
                and self._event_gaze_window_buffer.generation
                == gaze_context_generation
            )

        gaze_context_generation = self._event_gaze_window_buffer.generation

        def gaze_loaded(_task_id: str, samples) -> None:
            if not accepts_current_selection():
                return
            self._event_gaze_window_buffer.add_seed(gaze_context, samples)
            target_time_ms = page._scene_frame_time_ms
            if target_time_ms is None:
                target_time_ms = 0.0
            self._publish_event_gaze_samples(
                gaze_context,
                target_time_ms,
                force=True,
            )
            self._request_event_gaze_window_at(int(round(target_time_ms * 1000.0)))

        def events_loaded(_task_id: str, events) -> None:
            if accepts_current_selection():
                self.analysis_workspace.event_detection_page.set_events(list(events))

        def playback_failed(_task_id: str, _error) -> None:
            # Allow a later explicit selection to retry a failed request, while
            # never clearing a newer recording/run request.
            if self._event_playback_request_key == request_key:
                self._event_playback_request_key = None
                page.set_event_playback_failed(project_id, recording_id, event_run_id)

        self.task_runner.submit(
            lambda: self.review_port.get_gaze_batch(
                project_id, recording_id, 0, 5000
            ),
            task_id=f"event_player_gaze_{uuid4().hex}",
            on_succeeded=gaze_loaded,
            on_failed=playback_failed,
        )
        self.task_runner.submit(
            lambda: self.review_port.get_events(
                project_id, recording_id, event_run_id
            ),
            task_id=f"event_player_events_{uuid4().hex}",
            on_succeeded=events_loaded,
            on_failed=playback_failed,
        )

    def _current_event_gaze_playback_context(self) -> EventGazePlaybackContext | None:
        context = self.project_context.current_context
        page = self.analysis_workspace.event_detection_page
        recording_id = str(
            getattr(self.aoi_frame_controller, "current_recording_id", None)
            or getattr(page, "_visual_recording_id", None)
            or ""
        )
        event_run_id = str(getattr(page, "_visual_event_run_id", None) or "")
        if (
            context is None
            or not context.project_id
            or not recording_id
            or not event_run_id
            or not self._event_page_accepts_recording(recording_id)
        ):
            return None
        source_id = str(
            getattr(self.aoi_frame_controller, "current_source_id", None)
            or "original_scene"
        )
        return EventGazePlaybackContext(
            project_id=str(context.project_id),
            recording_id=recording_id,
            source_id=source_id,
            event_run_id=event_run_id,
        )

    def _request_event_gaze_window_at(
        self,
        timestamp_us: int,
        *,
        force_publish: bool = False,
    ) -> None:
        """Queue a bounded Page5 gaze range from the accepted video PTS."""
        context = self._current_event_gaze_playback_context()
        if (
            context is None
            or context.source_id != "original_scene"
            or context != self._event_gaze_window_buffer.context
        ):
            return
        target_time_ms = int(timestamp_us) / 1000.0
        self._publish_event_gaze_samples(
            context,
            target_time_ms,
            force=force_publish,
        )
        request = self._event_gaze_window_buffer.request_for_time(
            target_time_ms
        )
        if request is not None:
            self._submit_event_gaze_window_request(request)

    def _publish_event_gaze_samples(
        self,
        context: EventGazePlaybackContext,
        timestamp_ms: float,
        *,
        force: bool = False,
    ) -> None:
        """Refresh the Page5 overlay when its cached playback bucket changes."""
        if (
            self._current_event_gaze_playback_context() != context
            or self._event_gaze_window_buffer.context != context
        ):
            return
        bucket_ms = int(np.floor(float(timestamp_ms) / EventGazeWindowBuffer.WINDOW_MS))
        published_key = (
            context,
            self._event_gaze_window_buffer.generation,
            bucket_ms,
        )
        if not force and published_key == self._event_gaze_published_bucket:
            return
        page = self.analysis_workspace.event_detection_page
        page.set_gaze_samples(
            list(self._event_gaze_window_buffer.samples_for_time(timestamp_ms)),
            has_gaze_data=self._event_gaze_window_buffer.has_gaze_samples(),
        )
        self._event_gaze_published_bucket = published_key

    def _submit_event_gaze_window_request(
        self,
        request: EventGazeWindowRequest,
    ) -> None:
        review_port = self.review_port

        def completed(_task_id: str, samples) -> None:
            if (
                self._current_event_gaze_playback_context() != request.context
                and self._event_gaze_window_buffer.context == request.context
            ):
                self._event_gaze_window_buffer.clear()
            try:
                accepted = self._event_gaze_window_buffer.finish(request, samples)
            except ValueError as exc:
                # The adapter also enforces this limit while paging. Treat an
                # oversized alternate-port result as a failed bounded read,
                # rather than allowing an exception to escape a Qt callback.
                log_event(
                    "event.gaze_window_rejected",
                    "An event gaze window exceeded its playback sample limit",
                    level="WARNING",
                    project_id=request.context.project_id,
                    recording_id=request.context.recording_id,
                    start_us=request.start_us,
                    end_us=request.end_us,
                    error=str(exc),
                )
                accepted = False
            if accepted and self._current_event_gaze_playback_context() == request.context:
                page = self.analysis_workspace.event_detection_page
                target_time_ms = page._scene_frame_time_ms
                if target_time_ms is None:
                    target_time_ms = request.target_time_ms
                self._publish_event_gaze_samples(
                    request.context,
                    target_time_ms,
                    force=True,
                )
            self._pump_event_gaze_window_requests()

        def failed(_task_id: str, _error) -> None:
            if (
                self._current_event_gaze_playback_context() != request.context
                and self._event_gaze_window_buffer.context == request.context
            ):
                self._event_gaze_window_buffer.clear()
            self._event_gaze_window_buffer.fail(request)
            self._pump_event_gaze_window_requests()

        self.task_runner.submit(
            lambda: review_port.get_gaze_window(
                request.context.project_id,
                request.context.recording_id,
                request.start_us,
                request.end_us,
            ),
            task_id=f"event_player_gaze_window_{uuid4().hex}",
            on_succeeded=completed,
            on_failed=failed,
            context={
                "project_id": request.context.project_id,
                "recording_id": request.context.recording_id,
                "analysis_source_id": request.context.source_id,
                "event_run_id": request.context.event_run_id,
                "start_us": request.start_us,
                "end_us": request.end_us,
                "prefetch": request.prefetch,
            },
        )

    def _pump_event_gaze_window_requests(self) -> None:
        request = self._event_gaze_window_buffer.take_next_request()
        if request is not None:
            self._submit_event_gaze_window_request(request)

    def _load_epoch_recording(self, recording_id: str) -> None:
        """Switch only the isolated Epoch playback and annotation context."""
        context = self.project_context.current_context
        if context is not None and recording_id:
            review_page = self.analysis_workspace.aoi_review_page
            run_ids = review_page.mapping_runs_for_recording(recording_id)
            if not run_ids:
                reader = getattr(self.review_controller, "review_port", None)
                if reader and hasattr(reader, "list_mapping_runs"):
                    try:
                        run_ids = tuple(
                            reader.list_mapping_runs(context.project_id, recording_id)
                        )
                    except Exception:
                        run_ids = ()
            self.epoch_labeling_controller.set_mapping_run_ids(run_ids)
            epoch_page = self.analysis_workspace.epoch_labeling_page
            # Avoid painting the previous recording's Review data while the
            # selected recording's asynchronous payload is loading.
            epoch_page.set_timeline_events(())
            epoch_page.set_timeline_fixations(())
            self._epoch_timeline_events_request = None
            self._begin_recording_load_measurement(
                "epoch", context.project_id, recording_id
            )
            self.epoch_labeling_controller.load_recording(context.project_id, recording_id)
            # Epoch always consumes the published mapping record when the
            # recording has one; without a record it keeps the latest run.
            run_id, version_id = self._published_review_target(recording_id)
            if run_id:
                self.review_controller.load_review_fixations(
                    context.project_id,
                    recording_id,
                    run_id,
                    version_id=version_id,
                )

    def _load_gps_epoch_recording(self, recording_id: str | None = None) -> None:
        """Load a recording into the isolated GPS Epoch context.

        An explicit id comes from the page's recording rail; without one the
        page inherits the Label Epoch context's current recording.  Repeat
        loads of the same resolved source are no-ops so page switches stay
        cheap.
        """
        context = self.project_context.current_context
        if context is None:
            return
        target = str(recording_id or "").strip() or str(
            getattr(self.epoch_labeling_controller, "current_recording_id", "")
            or getattr(context, "recording_id", "")
            or ""
        ).strip()
        if not target:
            return
        recording_id = target
        self.analysis_controller.load_aoi_event_runs(context.project_id, recording_id)
        controller = self.gps_epoch_controller
        gps_page = self.analysis_workspace.gps_epoch_page
        current_source = getattr(controller, "source", None)
        current_project_id = str(
            getattr(current_source, "project_id", "")
            or getattr(controller, "_project_id", "")
            or ""
        )
        current_recording_id = str(
            getattr(current_source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        )
        if (
            current_project_id == str(context.project_id)
            and current_recording_id == recording_id
            and current_source is not None
            and gps_page.gps_track_loaded
        ):
            # Same source already loaded: playback stays, but Label Epoch may
            # have changed (saved/deleted/finalized/reopened) its sections.
            controller.refresh_section_revision()
            self._load_gps_timeline_events(getattr(controller, "settings", None))
            return
        gps_page.set_gps_track(None)
        gps_page.set_timeline_fixations(())
        controller.load_recording(context.project_id, recording_id)
        self._load_gps_track(context.project_id, recording_id)
        run_id, version_id = self._published_review_target(recording_id)
        if run_id:
            self.review_controller.load_review_fixations(
                context.project_id,
                recording_id,
                run_id,
                version_id=version_id,
            )

    def _on_epoch_menu_event_source_selected(
        self, recording_id: str, source_id: str, event_run_id: str, *, gps: bool = False,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        project_id = str(context.project_id)
        recording_id = str(recording_id or "")
        source_id = str(source_id or "original_scene")
        event_run_id = str(event_run_id or NATIVE_EVENT_RUN_ID)
        controller = self.gps_epoch_controller if gps else self.epoch_labeling_controller
        if not recording_id or str(controller.current_recording_id or "") != recording_id:
            return
        if not hasattr(self, "_epoch_menu_event_preferences"):
            self._epoch_menu_event_preferences = {}
        key = (bool(gps), project_id, recording_id)
        self._epoch_menu_event_preferences[key] = (source_id, event_run_id)
        current_source_id = str(getattr(controller.source, "analysis_source_id", "original_scene") or "original_scene")
        if current_source_id != source_id:
            # Persistence success reloads the selected video. The eventual
            # event_runs_loaded signal applies the remembered event only to
            # that newly resolved source, never to the previous video.
            self._set_analysis_source(recording_id, source_id)
        else:
            self._apply_epoch_menu_event_preference(gps=gps)

    def _apply_epoch_menu_event_preference(self, _runs=None, *, gps: bool = False) -> None:
        controller = self.gps_epoch_controller if gps else self.epoch_labeling_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return
        project_id = str(getattr(source, "project_id", ""))
        recording_id = str(getattr(source, "recording_id", ""))
        if project_id != str(context.project_id):
            return
        preferred = getattr(self, "_epoch_menu_event_preferences", {}).get((bool(gps), project_id, recording_id))
        if preferred is None or preferred[0] != str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"):
            return
        if preferred[0] != "original_scene":
            return  # A synchronized video owns its immutable projected events.
        requested_run = None if preferred[1] == NATIVE_EVENT_RUN_ID else preferred[1]
        if requested_run is not None and requested_run not in {
            str(getattr(run, "event_run_id", "")) for run in controller.event_runs
        }:
            return
        if controller.selected_event_run_id != requested_run:
            controller.choose_event_run(requested_run)

    def _sync_gps_event_run_context(self, settings) -> None:
        source = self.gps_epoch_controller.source
        if source is not None:
            self.analysis_workspace.gps_epoch_page.set_event_run_context(
                str(getattr(source, "project_id", "")),
                str(getattr(source, "recording_id", "")),
                str(getattr(settings, "selected_event_run_id", "") or NATIVE_EVENT_RUN_ID),
            )

    @staticmethod
    def _analysis_source_display_name(source_id: str) -> str:
        source_id = str(source_id or "original_scene")
        if source_id == "original_scene":
            return "原始场景视频"
        if source_id.startswith("sync:"):
            return "同步外部视频"
        return source_id

    def _sync_gps_peer_source_notice(self) -> None:
        """Flag when GPS and Label Epoch show one recording via different sources."""
        page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        if page is None or not hasattr(page, "set_peer_source_notice"):
            return
        gps_source = self.gps_epoch_controller.source
        epoch_source = self.epoch_labeling_controller.source
        text, detail = "", ""
        if (
            gps_source is not None
            and epoch_source is not None
            and str(getattr(gps_source, "project_id", "")) == str(getattr(epoch_source, "project_id", ""))
            and str(getattr(gps_source, "recording_id", "")) == str(getattr(epoch_source, "recording_id", ""))
        ):
            gps_id = str(getattr(gps_source, "analysis_source_id", "original_scene") or "original_scene")
            epoch_id = str(getattr(epoch_source, "analysis_source_id", "original_scene") or "original_scene")
            if gps_id != epoch_id:
                gps_name = self._analysis_source_display_name(gps_id)
                epoch_name = self._analysis_source_display_name(epoch_id)
                text = f"视频源与 Label Epoch 不同（本页：{gps_name}）"
                detail = (
                    f"本页使用“{gps_name}”，Label Epoch 页使用“{epoch_name}”。\n"
                    "区间按视频源分别保存：在本页保存的区间不会出现在另一个视频源下，反之亦然。\n"
                    "如需两页共用区间，请在两页选择同一个视频源。"
                )
        page.set_peer_source_notice(text, detail)

    def _mark_epoch_revision_after_gps_save(self, state) -> None:
        """Invalidate only the matching standard Epoch context after a GPS commit."""
        if str(getattr(state, "value", state) or "").upper() != "SAVED":
            return
        context = self.project_context.current_context
        controller = self.gps_epoch_controller
        source = controller.source
        revision = self.analysis_workspace.gps_epoch_page._section_revision
        if context is None or source is None or revision is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        if (
            not project_id or project_id != str(context.project_id)
            or not recording_id or recording_id != str(controller.current_recording_id or "")
            or str(getattr(revision, "project_id", "")) != project_id
            or str(getattr(revision, "recording_id", "")) != recording_id
            or str(getattr(revision, "analysis_source_id", "original_scene") or "original_scene") != source_id
            or str(getattr(revision, "epoch_revision_id", "")) != str(controller.current_section_revision_id or "")
        ):
            return
        self._epoch_revision_refresh_scopes.add((project_id, recording_id, source_id))

    def _refresh_epoch_revision_after_gps_save(self) -> bool:
        """Read a committed GPS revision on Epoch entry, preserving unfinished drafts."""
        controller = self.epoch_labeling_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return False
        scope = (
            str(getattr(source, "project_id", "") or ""),
            str(getattr(source, "recording_id", "") or ""),
            str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"),
        )
        if (
            scope not in self._epoch_revision_refresh_scopes
            or scope[0] != str(context.project_id)
            or scope[1] != str(controller.current_recording_id or "")
        ):
            return False
        page = self.analysis_workspace.epoch_labeling_page
        draft = getattr(page, "draft_form_widget", None)
        if (
            bool(getattr(page, "_draft_dirty", False))
            or bool(getattr(page, "_draft_range_locked", False))
            or (draft is not None and draft.isVisible())
        ):
            page.set_error("GPS Epoch 已更新本记录的区间修订。请先保存或取消当前草稿，再重新进入本页读取最新结果。")
            return False
        self._epoch_revision_refresh_scopes.discard(scope)
        controller.load_recording(scope[0], scope[1])
        return True

    def _on_gps_epoch_source_loaded(self, source) -> None:
        """Read GPS fixation events after the page has reset its source lanes."""
        self._gps_timeline_events_request = None
        self._gps_timeline_events_generation = getattr(self, "_gps_timeline_events_generation", 0) + 1
        self.analysis_workspace.gps_epoch_page.set_timeline_events(())
        if source is not None:
            self._load_gps_timeline_events()
            source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
            if source_id != "original_scene":
                self._load_analysis_source_overlay(
                    str(source.project_id), str(source.recording_id), source_id=source_id
                )

    def _load_gps_timeline_events(self, settings=None) -> None:
        """Load vendor/computed fixation events independently of AOI mapping.

        Use the existing read-only port and task runner, not ReviewController's
        single shared request generation: changing a hidden Review source must
        not cancel the visible GPS timeline or overwrite another page.
        """
        controller = self.gps_epoch_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        if (project_id != str(context.project_id) or not recording_id
                or recording_id != str(controller.current_recording_id or "")):
            return
        event_run_id = str(getattr(settings, "selected_event_run_id", "") or NATIVE_EVENT_RUN_ID)
        request = (project_id, recording_id, source_id, event_run_id, self._analysis_context_generation)
        if getattr(self, "_gps_timeline_events_request", None) == request:
            return
        self._gps_timeline_events_request = request
        self._gps_timeline_events_generation = getattr(self, "_gps_timeline_events_generation", 0) + 1
        generation = self._gps_timeline_events_generation
        page = self.analysis_workspace.gps_epoch_page
        page.set_timeline_events(())
        review_port = self.review_port
        source_port = self.analysis_source_port
        external = source_id.startswith("sync:") or str(getattr(source, "kind", "")) == "synced_external"

        def work():
            if not external:
                return review_port.get_events(project_id, recording_id, event_run_id)
            # These immutable rows already contain V01's verified projection;
            # this bridge only converts units for the standard event DTO.
            rows = source_port.event_time_projection_rows(project_id, recording_id, source_id)
            events = []
            for row in rows:
                start = row.get("action_onset_us")
                end = row.get("action_offset_us")
                if start is None or end is None:
                    continue
                start, end = int(start), int(end)
                events.append(EventItemView(
                    event_id=str(row.get("event_id") or ""),
                    event_type=str(row.get("event_type") or "event"),
                    start_time_ms=start / 1000.0,
                    end_time_ms=end / 1000.0,
                    duration_ms=max(0, end - start) / 1000.0,
                    start_frame=(int(row["action_frame_start"]) if row.get("action_frame_start") not in (None, "") else None),
                    end_frame=(int(row["action_frame_end"]) if row.get("action_frame_end") not in (None, "") else None),
                    projected_interval=True,
                ))
            return events

        def matches():
            current = self.gps_epoch_controller.source
            context_now = self.project_context.current_context
            return (
                generation == getattr(self, "_gps_timeline_events_generation", None)
                and request == getattr(self, "_gps_timeline_events_request", None)
                and request[4] == self._analysis_context_generation
                and context_now is not None
                and str(context_now.project_id) == project_id
                and str(getattr(current, "project_id", "")) == project_id
                and str(getattr(current, "recording_id", "")) == recording_id
                and str(getattr(current, "analysis_source_id", "original_scene") or "original_scene") == source_id
            )

        def loaded(_task_id, events):
            if matches():
                page.set_timeline_events(events)

        def failed(_task_id, error):
            if matches():
                self._gps_timeline_events_request = None  # A later entry/settings refresh can retry.
                page.set_timeline_events(())
                log_event("gps_epoch.timeline_events_failed", "GPS timeline events could not be read",
                          level="WARNING", project_id=project_id, recording_id=recording_id,
                          error=str(error))

        self.task_runner.submit(work, task_id=f"gps_timeline_events_{uuid4().hex}",
                                on_succeeded=loaded, on_failed=failed)

    def _on_gps_review_fixations_loaded(self, fixations: list) -> None:
        context = self.project_context.current_context
        gps_page = self.analysis_workspace.gps_epoch_page
        controller = self.gps_epoch_controller
        current_source = getattr(controller, "source", None)
        current_recording_id = str(
            getattr(current_source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        )
        req_key = getattr(self.review_controller, "_review_fixation_request_key", None)
        if context is None or current_source is None or not req_key:
            return
        source_id = str(getattr(current_source, "analysis_source_id", "original_scene") or "original_scene")
        requested_source_id = str(req_key[4] or "original_scene")
        if (
            str(req_key[0]) != str(context.project_id)
            or str(getattr(current_source, "project_id", "")) != str(context.project_id)
            or str(req_key[1]) != current_recording_id
            or source_id != requested_source_id
        ):
            return
        gps_page.set_timeline_fixations(fixations)

    def _load_gps_track(self, project_id: str, recording_id: str) -> None:
        """Fetch the cached read-only GPS projection into the page."""
        gps_page = self.analysis_workspace.gps_epoch_page
        context = self.project_context.current_context
        if context is None or str(getattr(context, "project_id", "") or "") != str(project_id):
            return
        try:
            track = self.gps_port.get_gps_track(project_id, recording_id)
        except Exception as error:  # noqa: BLE001 - a port failure must not block entry
            if (
                self.project_context.current_context is not None
                and str(getattr(self.project_context.current_context, "project_id", "") or "") == str(project_id)
            ):
                gps_page.set_gps_track(None, error_message=str(error))
            return
        if (
            self.project_context.current_context is not None
            and str(getattr(self.project_context.current_context, "project_id", "") or "") == str(project_id)
        ):
            gps_page.set_gps_track(track)

    def _epoch_source_selection_matches(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        allow_source_unresolved: bool = False,
    ) -> bool:
        """Match an Epoch callback to its current project, recording, and source."""
        context = self.project_context.current_context
        if (
            context is None
            or str(getattr(context, "project_id", "") or "") != str(project_id)
        ):
            return False
        controller_project_id = str(
            getattr(self.epoch_labeling_controller, "_project_id", "") or ""
        ).strip()
        controller_recording_id = str(
            getattr(self.epoch_labeling_controller, "current_recording_id", "") or ""
        ).strip()
        if controller_project_id and controller_project_id != str(project_id):
            return False
        if controller_recording_id and controller_recording_id != str(recording_id):
            return False
        source = self.epoch_labeling_controller.source
        if source is None:
            return bool(allow_source_unresolved)
        return bool(
            str(getattr(source, "project_id", "") or "") == str(project_id)
            and str(getattr(source, "recording_id", "") or "") == str(recording_id)
            and str(
                getattr(source, "analysis_source_id", "original_scene")
                or "original_scene"
            ).strip()
            == str(source_id or "original_scene").strip()
        )

    def _on_epoch_source_loaded(self, source) -> None:
        scope = self._project_ready_scope
        if scope is not None:
            scope.run(self._apply_epoch_source_loaded, source)
        else:
            self._apply_epoch_source_loaded(source)

    def _apply_epoch_source_loaded(self, source) -> None:
        """Load timeline events after the matching source has reset its lanes."""
        if source is None:
            self._epoch_timeline_events_request = None
            pending = self._epoch_source_events_cache
            context = self.project_context.current_context
            project_id = str(getattr(context, "project_id", "") or "")
            recording_id = str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            if pending is not None and pending[:2] != (project_id, recording_id):
                self._epoch_source_events_cache = None
            return
        context = self.project_context.current_context
        project_id = str(getattr(context, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "").strip()
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if (
            not project_id
            or str(getattr(source, "project_id", "") or "") != project_id
            or not recording_id
            or str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            != recording_id
            or not self._epoch_source_selection_matches(
                project_id, recording_id, source_id
            )
        ):
            self._epoch_timeline_events_request = None
            cached = self._epoch_source_events_cache
            if cached is not None and cached[:3] != (
                project_id,
                recording_id,
                source_id,
            ):
                self._epoch_source_events_cache = None
            return

        # The source-loaded signal follows EpochLabelingPage.set_source in the
        # connection order. Starting the read here means a fast native-event
        # response cannot be erased by the later recording/source reset.
        self._load_epoch_timeline_events(None, recording_id)
        cached = self._epoch_source_events_cache
        if cached is not None:
            if cached[:3] == (project_id, recording_id, source_id):
                self.analysis_workspace.epoch_labeling_page.set_timeline_events(
                    cached[3]
                )
            else:
                self._epoch_source_events_cache = None
        if (
            str(getattr(source, "kind", "") or "") == "synced_external"
            or source_id.startswith("sync:")
        ):
            # Reuse an in-flight bootstrap overlay when available; otherwise
            # load the projection now for a user-selected recording/source.
            self._load_analysis_source_overlay(
                project_id, recording_id, source_id=source_id
            )
        # Seed/re-sync timeline AOIs and fixations for the active source
        aois = getattr(self.analysis_workspace.aoi_page, "_aois", ())
        if aois:
            self.analysis_workspace.epoch_labeling_page.set_timeline_aois(aois)
        run_id, version_id = self._published_review_target(recording_id)
        if run_id:
            self.review_controller.load_review_fixations(
                project_id,
                recording_id,
                run_id,
                version_id=version_id,
            )

    def _load_epoch_timeline_events(
        self,
        event_run_id: object | None,
        recording_id: str | None = None,
    ) -> None:
        """Load Epoch's lower ruler through AOI Review's event data path."""
        context = self.project_context.current_context
        source = self.epoch_labeling_controller.source
        target_recording_id = str(
            recording_id
            or getattr(self.epoch_labeling_controller, "current_recording_id", "")
            or getattr(source, "recording_id", "")
            or ""
        ).strip()
        if context is None or not context.project_id or not target_recording_id:
            self._epoch_timeline_events_request = None
            return
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        source_recording_id = str(getattr(source, "recording_id", "") or "").strip()
        if (
            source is None
            or source_recording_id != target_recording_id
            or not self._epoch_source_selection_matches(
                context.project_id, target_recording_id, source_id
            )
        ):
            self._epoch_timeline_events_request = None
            return
        selected_run_id = str(event_run_id or "").strip() or NATIVE_EVENT_RUN_ID
        request = (
            str(context.project_id),
            target_recording_id,
            selected_run_id,
            source_id,
        )
        self._epoch_timeline_events_request = request
        if (
            str(getattr(source, "kind", "") or "") == "synced_external"
            or source_id.startswith("sync:")
        ):
            return
        self.review_controller.load_events_async(*request[:3])

    def _on_epoch_review_events_loaded(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        events,
    ) -> None:
        """Apply only the currently selected original-scene event stream."""
        request = self._epoch_timeline_events_request
        if request is None or tuple(map(str, request[:3])) != (
            str(project_id),
            str(recording_id),
            str(event_run_id or ""),
        ):
            return
        context = self.project_context.current_context
        source = self.epoch_labeling_controller.source
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if (
            context is None
            or str(getattr(context, "project_id", "") or "") != str(project_id)
            or str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            != str(recording_id)
            or str(getattr(source, "project_id", "") or "") != str(project_id)
            or str(getattr(source, "recording_id", "") or "") != str(recording_id)
            or source_id != request[3]
            or source_id.startswith("sync:")
            or str(getattr(source, "kind", "") or "") == "synced_external"
            or not self._epoch_source_selection_matches(
                project_id, recording_id, source_id
            )
        ):
            return
        # An empty result is authoritative for the selected source/run and
        # must clear prior event bars just like a non-empty result replaces
        # them.
        self.analysis_workspace.epoch_labeling_page.set_timeline_events(events)

    def _on_epoch_source_events_loaded(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        events,
    ) -> None:
        """Cache one external result and apply it only to its matching source."""
        scope = (str(project_id), str(recording_id), str(source_id))
        if not self._epoch_source_selection_matches(
            *scope, allow_source_unresolved=True
        ):
            return
        source = self.epoch_labeling_controller.source
        event_rows = tuple(events or ())
        self._epoch_source_events_cache = (*scope, event_rows)
        if source is not None:
            self.analysis_workspace.epoch_labeling_page.set_timeline_events(
                event_rows
            )

    def _on_epoch_settings_loaded(self, settings) -> None:
        """Refresh the lower ruler when the persisted event run is resolved."""
        source = self.epoch_labeling_controller.source
        if source is None:
            return
        self._load_epoch_timeline_events(
            getattr(settings, "selected_event_run_id", None),
            str(getattr(source, "recording_id", "") or ""),
        )

    def _load_epoch_mapping_frame_data(self, presentation=None) -> None:
        """Reuse Review's run-aware, latest-frame-wins Mapping overlay loader."""
        epoch_page = self.analysis_workspace.epoch_labeling_page
        if not (
            epoch_page.show_mask_btn.isChecked()
            or epoch_page.show_semantic_btn.isChecked()
        ):
            return
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        source = self.epoch_labeling_controller.source
        if source is None:
            return
        frame = getattr(presentation, "frame", None) if presentation is not None else None
        frame_index = getattr(frame, "frame_index", None)
        if frame_index is None:
            frame_index = self.epoch_labeling_controller.current_frame_index
        target_frame = int(frame_index)
        if (
            presentation is not None
            and target_frame in self.epoch_labeling_controller._mapping_frame_cache
        ):
            return
        run_ids = self.analysis_workspace.aoi_review_page.mapping_runs_for_recording(
            source.recording_id
        )
        if run_ids:
            self.review_controller.load_mapping_frame_data_async(
                context.project_id,
                source.recording_id,
                run_ids,
                target_frame,
                playback=bool(self.epoch_labeling_controller.is_playing),
            )

    def _load_tracking_preflight(
        self,
        recording_ids: tuple[str, ...],
        aoi_ids: tuple[str, ...],
        tracker_id: str,
        range_mode: str,
        start_frame: int | None = None,
        end_frame: int | None = None,
        analysis_source_ids_by_recording: dict[str, str] | None = None,
    ) -> None:
        self._mapping_preflight_generation += 1
        request_generation = self._mapping_preflight_generation
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.run_monitor_page.readiness_status.setText(
                "Open a project before checking mapping conditions."
            )
            return

        page = self.analysis_workspace.run_monitor_page
        page.begin_preflight(
            "Preparing AOI initialization, then checking mapping conditions…"
        )

        source_map = analysis_source_ids_by_recording
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        if source_map is None and callable(source_selector):
            source_map = source_selector(recording_ids)

        def continue_preflight(_saved: tuple[tuple[str, str], ...]) -> None:
            if request_generation != self._mapping_preflight_generation:
                return
            current_context = self.project_context.current_context
            if current_context is None or current_context.project_id != context.project_id:
                return
            if source_map is None:
                self.aoi_tracking_controller.load_preflight(
                    context.project_id,
                    recording_ids,
                    aoi_ids,
                    tracker_id,
                    range_mode,
                    start_frame,
                    end_frame,
                )
            else:
                self.aoi_tracking_controller.load_preflight(
                    context.project_id,
                    recording_ids,
                    aoi_ids,
                    tracker_id,
                    range_mode,
                    start_frame,
                    end_frame,
                    analysis_source_ids_by_recording=source_map,
                )

        self.aoi_controller.auto_initialize_anchors(
            recording_ids,
            aoi_ids,
            analysis_source_ids_by_recording=source_map,
            on_finished=continue_preflight,
        )

    def _refresh_aoi_review_mapping_availability(self) -> None:
        """Re-read persisted mapping runs when the AOI Review page opens.

        Mapping artifacts are written by a long-running worker and can become
        visible just after the analysis context snapshot was read.  Review is
        therefore refreshed independently of AOI Define's controller state;
        this keeps the refresh read-only and avoids the Define dirty guard,
        library reload, and video reload side effects.
        """
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        review_port = self.review_port
        list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
        if not callable(list_mapping_runs):
            return

        choices = self._analysis_recording_choices
        if not choices:
            choices = tuple(
                getattr(
                    self.analysis_workspace.aoi_review_page,
                    "_recording_choices",
                    (),
                )
            )
        recording_ids = tuple(
            str(getattr(choice, "recording_id", "") or "").strip()
            for choice in choices
        )
        recording_ids = tuple(
            recording_id for recording_id in recording_ids if recording_id
        )
        if not recording_ids or self._review_mapping_refresh_task_id is not None:
            return

        project_id = str(context.project_id)
        context_generation = self._analysis_context_generation
        review_page = self.analysis_workspace.aoi_review_page
        self.analysis_workspace.aoi_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        review_page.set_mapping_availability_state(MappingAvailabilityState.LOADING)
        # Capture the immutable selector values on the Qt thread before the
        # read worker starts.  The worker then asks the Review port for only
        # mapping runs belonging to each selected source; it never falls back
        # to a mixed recording-level run list for an external video.
        def _get_page_source_id(rec_id: str) -> str:
            source = self._page_analysis_source_id(review_page, rec_id)
            if source == "original_scene":
                aoi_source = self._page_analysis_source_id(
                    self.analysis_workspace.aoi_page, rec_id
                )
                if aoi_source != "original_scene":
                    source = aoi_source
            return source

        source_ids_by_recording = {
            recording_id: _get_page_source_id(recording_id)
            for recording_id in recording_ids
        }
        self._review_mapping_refresh_generation += 1
        refresh_generation = self._review_mapping_refresh_generation
        task_id = f"aoi_review_mapping_refresh_{uuid4().hex}"
        self._review_mapping_refresh_task_id = task_id

        def _read_mapping_runs():
            mapping_runs_by_recording = {}
            failures = []
            for recording_id in recording_ids:
                try:
                    source_id = source_ids_by_recording.get(recording_id, "original_scene")
                    runs = ()
                    try:
                        runs = tuple(
                            list_mapping_runs(project_id, recording_id, source_id)
                        )
                    except TypeError as error:
                        if (
                            source_id != "original_scene"
                            or (
                                "analysis_source_id" not in str(error)
                                and "positional" not in str(error)
                            )
                        ):
                            raise
                        runs = tuple(
                            list_mapping_runs(project_id, recording_id)
                        )
                    if not runs:
                        try:
                            unscoped = tuple(
                                list_mapping_runs(project_id, recording_id, None)
                            )
                            if unscoped:
                                runs = unscoped
                        except Exception:
                            pass
                    mapping_runs_by_recording[recording_id] = runs
                except Exception as error:
                    failures.append((recording_id, error))
            return mapping_runs_by_recording, tuple(failures)

        def _is_current() -> bool:
            current = self.project_context.current_context
            return bool(
                refresh_generation == self._review_mapping_refresh_generation
                and context_generation == self._analysis_context_generation
                and current is not None
                and current.project_id == project_id
            )

        def _mapping_runs_loaded(_task_id: str, result) -> None:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            if not _is_current():
                return

            mapping_runs_by_recording, failures = result
            mapping_runs_by_recording = dict(mapping_runs_by_recording)
            review_page = self.analysis_workspace.aoi_review_page
            for failed_recording_id, error in failures:
                previous_runs = review_page.mapping_runs_for_recording(
                    failed_recording_id
                )
                if previous_runs:
                    mapping_runs_by_recording[failed_recording_id] = previous_runs
                log_event(
                    "analysis.mapping_runs_refresh_skipped",
                    "Mapping run refresh unavailable for recording",
                    level="WARNING",
                    project_id=project_id,
                    recording_id=failed_recording_id,
                    error=error,
                )

            # If every read failed, preserve the current Review state rather
            # than replacing it with an empty registry.
            if failures and not any(mapping_runs_by_recording.values()):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(MappingAvailabilityState.ERROR)
                return

            self.analysis_workspace.aoi_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            review_page.set_mapping_runs_by_recording(mapping_runs_by_recording)
            if failures and not any(mapping_runs_by_recording.values()):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
            current_recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            )
            # If Review was opened while its previous availability snapshot
            # was empty, the disabled-row guard may have cleared the page's
            # selection.  The project context is still the authoritative
            # active recording, so restore it once the fresh mapping snapshot
            # proves that it is eligible.
            active_recording_id = current_recording_id or str(
                getattr(context, "recording_id", "") or ""
            )
            self._load_page7_review_drafts_for_project(
                tuple(
                    recording_id
                    for recording_id, run_ids in mapping_runs_by_recording.items()
                    if run_ids
                )
            )
            if active_recording_id and review_page.review_recording_available(
                active_recording_id
            ):
                # A mapping can finish while Review is already open.  Refresh
                # the fixation index as well as the version history so the
                # timeline and paused-frame operation card become actionable
                # without requiring a second recording click.
                self._load_aoi_review_recording(active_recording_id)
            self._load_aoi_review_frame_data()
            log_event(
                "analysis.mapping_runs_refreshed",
                "AOI Review mapping availability refreshed",
                level="INFO",
                project_id=project_id,
                recording_count=len(recording_ids),
                mapped_recording_count=sum(
                    bool(run_ids) for run_ids in mapping_runs_by_recording.values()
                ),
                failed_recording_count=len(failures),
            )

        def _mapping_runs_refresh_failed(_task_id: str, error) -> None:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            if _is_current():
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(MappingAvailabilityState.ERROR)
                log_event(
                    "analysis.mapping_runs_refresh_failed",
                    "AOI Review mapping availability refresh failed",
                    level="WARNING",
                    project_id=project_id,
                    error=error,
                )

        try:
            self.task_runner.submit(
                _read_mapping_runs,
                task_id=task_id,
                on_succeeded=_mapping_runs_loaded,
                on_failed=_mapping_runs_refresh_failed,
            )
        except Exception:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            raise

    def _ensure_event_page_artifacts(self, recording_id: str | None) -> None:
        """Load Event-page playback artifacts + native QA on first entry.

        These are parquet-level reads (gaze batch, events, QA aggregation).
        Running them in the project-open burst froze the GUI thread while
        they fought the summary read for the GIL, so they start only when
        the Event page actually becomes visible — once per
        (project, recording); a run selection keeps its own reload path.
        """
        context = self.project_context.current_context
        target = str(recording_id or "").strip()
        if context is None or not target:
            return
        key = (str(context.project_id), target)
        if self._event_page_artifacts_key == key:
            return
        self._event_page_artifacts_key = key
        self._load_event_playback_artifacts(
            context.project_id, target, NATIVE_EVENT_RUN_ID
        )
        self.analysis_controller.load_event_qa_summary(
            context.project_id, target, NATIVE_EVENT_RUN_ID
        )

    def _schedule_sam_preload(self) -> None:
        """Warm SAM2 once the runner is idle, never during the open storm.

        The warm-up itself is deduplicated by the controller (ready /
        in-flight); this gate only delays its start until the project-open
        burst (summary, analysis snapshot, event loads) has drained, so its
        seconds of GIL-heavy model construction no longer freeze page
        switches on entry.
        """
        if self._sam_preload_scheduled:
            return
        self._sam_preload_scheduled = True

        def _maybe_preload(attempt: int = 0) -> None:
            runner = getattr(self, "task_runner", None)
            if runner is not None and runner.active_tasks and attempt < 20:
                QTimer.singleShot(500, lambda: _maybe_preload(attempt + 1))
                return
            self._sam_preload_scheduled = False
            self.aoi_controller.preload_sam_model()

        QTimer.singleShot(800, _maybe_preload)

    def _on_analysis_sub_page_changed(self, index: int) -> None:
        """Refresh Review provenance or prepare mapping when a page activates."""
        if index != 6:
            self.epoch_labeling_controller.deactivate()
        if index != 8:
            self.gps_epoch_controller.deactivate()
        if index != 7:
            # Review thumbnails are opportunistic UI work.  Forget their
            # remembered request as soon as the user leaves Page7 so pausing
            # another analysis page cannot start that decoder again.
            self.aoi_frame_controller.request_thumbnail_frames(())
        if index == 6:
            if self._refresh_epoch_revision_after_gps_save():
                return
            context = self.project_context.current_context
            target_recording_id = str(
                getattr(self.analysis_workspace, "_selected_recording_id", "")
                or self.aoi_frame_controller.current_recording_id
                or getattr(context, "recording_id", "")
                or self.epoch_labeling_controller.current_recording_id
                or ""
            ).strip()
            epoch_page = self.analysis_workspace.epoch_labeling_page
            if target_recording_id:
                if hasattr(epoch_page, "select_recording"):
                    epoch_page.select_recording(target_recording_id)
                current_epoch_rec = str(self.epoch_labeling_controller.current_recording_id or "").strip()
                if current_epoch_rec != target_recording_id or self.epoch_labeling_controller.source is None:
                    self._load_epoch_recording(target_recording_id)
                    return
            if context is not None and target_recording_id:
                self.analysis_controller.load_aoi_event_runs(context.project_id, target_recording_id)
            source = self.epoch_labeling_controller.source
            if source is not None:
                # ReviewController shares one async event-load generation
                # across callers. Re-request on activation so an Epoch load
                # superseded while the page was hidden cannot leave its ruler
                # blank after the source is already resolved.
                self._load_epoch_timeline_events(
                    self.epoch_labeling_controller.selected_event_run_id,
                    str(getattr(source, "recording_id", "") or ""),
                )
                source_id = str(
                    getattr(source, "analysis_source_id", "original_scene") or "original_scene"
                ).strip()
                if str(getattr(source, "kind", "") or "") == "synced_external" or source_id.startswith("sync:"):
                    self._load_analysis_source_overlay(context.project_id, target_recording_id, source_id=source_id)
                aois = getattr(self.analysis_workspace.aoi_page, "_aois", ())
                if aois:
                    epoch_page.set_timeline_aois(aois)
                run_id, version_id = self._published_review_target(target_recording_id)
                if run_id:
                    self.review_controller.load_review_fixations(
                        context.project_id,
                        target_recording_id,
                        run_id,
                        version_id=version_id,
                    )
            return
        if index == 1:
            context = self.project_context.current_context
            page = self.analysis_workspace.event_detection_page
            recording_id = (
                getattr(page, "_visual_recording_id", None)
                or getattr(page, "_current_recording_id", None)
                or self.aoi_frame_controller.current_recording_id
                or (context.recording_id if context else None)
            )
            # Playback artifacts + native QA load here on first entry instead
            # of in the project-open burst (see ``_ensure_event_page_artifacts``).
            self._ensure_event_page_artifacts(recording_id)
            if (
                context is not None
                and recording_id
                and (
                    self.aoi_frame_controller.current_recording_id != recording_id
                    or self.aoi_frame_controller.current_source_id != "original_scene"
                )
            ):
                self._load_event_scene_recording(recording_id)
            else:
                source = self.aoi_frame_controller.source
                if context is not None and recording_id:
                    self._begin_recording_load_measurement(
                        "event",
                        context.project_id,
                        recording_id,
                        source_id=getattr(source, "analysis_source_id", "original_scene"),
                    )
                self.aoi_frame_controller.replay_current_snapshot()
            return
        if index in {3, 7}:
            # Warm the shared SAM2 runtime as soon as an AOI surface becomes
            # visible so the first prompt click no longer pays the model
            # build — but behind the project-open task storm: building the
            # model is several seconds of GIL-heavy work that visibly froze
            # page switches when it ran concurrently with the open burst.
            self._schedule_sam_preload()
            context = self.project_context.current_context
            page = (
                self.analysis_workspace.aoi_page
                if index == 3
                else self.analysis_workspace.aoi_review_page
            )
            # The page's own recording is the catalog query identity; the
            # shared player and global context are only first-initialization
            # fallbacks for a page that has not selected a recording yet.
            recording_id = (
                str(getattr(page, "_page6_current_recording_id", "") or "").strip()
                or self.aoi_frame_controller.current_recording_id
                or (context.recording_id if context else None)
            )
            if context is not None and recording_id:
                # Refresh the completed event-run catalog for the page's
                # current recording off the GUI thread.  The identified
                # result is cached per recording and applied only while it is
                # still the visible one; the page keeps the operator's
                # selection and a repeat call shares an in-flight request.
                self.analysis_controller.load_aoi_event_runs(
                    context.project_id,
                    str(recording_id),
                )
                expected_source_id = page.analysis_source_id_for_recording(recording_id)
                if (
                    self.aoi_frame_controller.current_recording_id != recording_id
                    or self.aoi_frame_controller.current_source_id != expected_source_id
                ):
                    if index == 3:
                        self._load_aoi_recording(recording_id)
                    else:
                        self._load_aoi_review_recording(recording_id)
                self._begin_recording_load_measurement(
                    "aoi_define" if index == 3 else "aoi_review",
                    context.project_id,
                    recording_id,
                    source_id=expected_source_id,
                )
            # Emit only the scoped player snapshot.  Replaying source_loaded
            # or frame_ready here would restart source/version overlay reads.
            self.aoi_frame_controller.replay_current_snapshot()
        if index == 2:
            self._refresh_sync_preview_sources()
            return
        if index == 7:
            QTimer.singleShot(0, self._deferred_load_aoi_review)
            return
        if index == 8:
            # GPS Epoch resolves its recording context on entry; the page's
            # showEvent request and this hook converge in the same idempotent
            # loader.
            self._load_gps_epoch_recording()
            return
        if index != 5:
            return
        page = self.analysis_workspace.run_monitor_page
        if not page.selected_recording_ids() or not page.selected_aoi_ids():
            return
        frame_range = self._selected_tracking_frame_range(page)
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        if callable(source_selector):
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                str(page.tracker_combo.currentData() or "cutie"),
                str(page.range_combo.currentData() or "FULL_VIDEO"),
                *frame_range,
                analysis_source_ids_by_recording=source_selector(
                    page.selected_recording_ids()
                ),
            )
        else:
            # Keep the legacy AOI Tracking page contract intact for older
            # integrations; only the real Run Monitor exposes source pins.
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                str(page.tracker_combo.currentData() or "cutie"),
                str(page.range_combo.currentData() or "FULL_VIDEO"),
            )

    def _deferred_load_aoi_review(self) -> None:
        """Deferred load for Review page activation so the UI paints immediately."""
        self._refresh_aoi_review_mapping_availability()
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if (
            recording_id
            and review_page.review_recording_available(recording_id)
            and not review_page.review_version_context_loading
            and not review_page.review_version_context_loaded
        ):
            self._load_aoi_review_recording(recording_id)
        self._load_page7_review_drafts_for_project()
        self._load_aoi_review_frame_data()

    def _set_aoi_review_frame_presentation(self, presentation) -> None:
        """Paint AOI Review frames only while its analysis page is visible."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == 7
        ):
            review_page = self.analysis_workspace.aoi_review_page
            review_page.set_frame_presentation(presentation)
            if self._recording_load_perf.enabled:
                self._record_recording_frame_milestone(
                    "aoi_review",
                    self.aoi_frame_controller.source,
                    presentation,
                    presented=True,
                )
            # A warmed DTO is identity-checked against the active source,
            # version, recording and decoded frame and can therefore be
            # reapplied synchronously after the canvas reset in
            # ``set_frame_presentation``.  This closes the one-turn blank
            # overlay gap without retaining an older frame's mask.
            context = self.project_context.current_context
            frame = getattr(presentation, "frame", None)
            recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            ).strip()
            frame_index = getattr(frame, "frame_index", None)
            if context is not None and recording_id and frame_index is not None:
                source_id = review_page.analysis_source_id_for_recording(recording_id)
                run_ids = review_page.mapping_runs_for_recording(recording_id)
                version_id = review_page.review_display_version_id
                if version_id:
                    cached = self.review_controller.get_cached_mapping_frame_data_for_version(
                        context.project_id,
                        recording_id,
                        int(frame_index),
                        version_id=version_id,
                        analysis_source_id=source_id,
                    )
                else:
                    cached = self.review_controller.get_cached_mapping_frame_data_for_compat(
                        context.project_id,
                        recording_id,
                        run_ids,
                        int(frame_index),
                        analysis_source_id=source_id,
                    )
                if cached is not None:
                    review_page.set_mapping_frame_data(cached)

    def _request_aoi_review_thumbnails(self, frame_indices) -> None:
        """Keep Review filmstrip work scoped to the visible Review page."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == 7
        ):
            self.aoi_frame_controller.request_thumbnail_frames(frame_indices)
            return
        # Clearing the controller's remembered request prevents a later
        # Event Detection pause from unexpectedly restarting Review thumbnail
        # decoding after the user has left the Review page.
        self.aoi_frame_controller.request_thumbnail_frames(())

    def _set_aoi_review_thumbnail_frames(self, frames) -> None:
        """Do not repaint the hidden AOI Review filmstrip during playback."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == 7
        ):
            self.analysis_workspace.aoi_review_page.set_review_thumbnail_frames(
                frames
            )

    def _pause_event_playback(self) -> None:
        """Pause the shared player and clear any Review-only thumbnail work."""
        self.aoi_frame_controller.pause()
        # ``AoiFrameController.pause`` replays the last Review thumbnail
        # request when one exists.  Event Detection has no filmstrip, so clear
        # that UI-only request immediately after the pause.
        self.aoi_frame_controller.request_thumbnail_frames(())

    def _play_event_playback(self) -> None:
        """Start Event Detection playback without carrying Review thumbnails."""
        self.aoi_frame_controller.request_thumbnail_frames(())
        self.aoi_frame_controller.play()

    def _set_review_workspace_frame_presentation(self, presentation) -> None:
        """Keep the primary Review workspace out of the hidden-frame path."""
        if self.router.current_route is PrimaryRoute.REVIEW:
            self.review_workspace.set_frame_presentation(presentation)
            if self._recording_load_perf.enabled:
                self._record_recording_frame_milestone(
                    "review",
                    self.aoi_frame_controller.source,
                    presentation,
                    presented=True,
                )

    def _open_aoi_definition_from_run_monitor(self) -> None:
        """Return to the visible AOI definition tab from Run monitor."""
        self.analysis_workspace.aoi_page.show_aoi_definition()
        self.analysis_workspace.switch_sub_page(3)

    @staticmethod
    def _selected_tracking_frame_range(page) -> tuple[int | None, int | None] | tuple[()]:
        selector = getattr(page, "selected_frame_range", None)
        if not callable(selector):
            return ()
        return tuple(selector())

    def _run_monitor_preflight(self) -> None:
        """Read the Run monitor scope and start the real mapping preflight."""
        page = self.analysis_workspace.run_monitor_page
        frame_range = self._selected_tracking_frame_range(page)
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        if callable(source_selector):
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                str(page.tracker_combo.currentData() or "cutie"),
                str(page.range_combo.currentData() or "FULL_VIDEO"),
                *frame_range,
                analysis_source_ids_by_recording=source_selector(
                    page.selected_recording_ids()
                ),
            )
        else:
            # Keep the legacy AOI Tracking page contract intact for older
            # integrations; only the real Run Monitor exposes source pins.
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                str(page.tracker_combo.currentData() or "cutie"),
                str(page.range_combo.currentData() or "FULL_VIDEO"),
                *frame_range,
            )

    def _start_tracking_from_run_monitor(self) -> None:
        """Route the existing Run monitor Start run button to AOI mapping."""
        page = self.analysis_workspace.run_monitor_page
        frame_range = self._selected_tracking_frame_range(page)
        self._start_tracking(
            page.selected_recording_ids(),
            page.selected_aoi_ids(),
            str(page.tracker_combo.currentData() or ""),
            str(page.range_combo.currentData() or "FULL_VIDEO"),
            *frame_range,
            cutie_runtime_options=(
                page.cutie_runtime_options()
                if str(page.tracker_combo.currentData() or "") == "cutie"
                else None
            ),
            analysis_source_ids_by_recording=page.analysis_source_ids_by_recording(
                page.selected_recording_ids()
            ),
        )

    def _start_tracking(
        self,
        recording_ids: tuple[str, ...],
        aoi_ids: tuple[str, ...],
        tracker_id: str,
        range_mode: str,
        start_frame: int | None = None,
        end_frame: int | None = None,
        cutie_runtime_options: object | None = None,
        analysis_source_ids_by_recording: dict[str, str] | None = None,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            log_event(
                "aoi.mapping_rejected",
                "AOI mapping request ignored because project context is unavailable",
                level="WARNING",
                recording_count=len(recording_ids),
                aoi_count=len(aoi_ids),
            )
            self.analysis_workspace.run_monitor_page.readiness_status.setText(
                "Open a project before starting mapping."
            )
            return
        log_event(
            "aoi.mapping_requested",
            "AOI mapping requested from the Run monitor",
            level="INFO",
            project_id=context.project_id,
            recording_count=len(recording_ids),
            aoi_count=len(aoi_ids),
            tracker_id=tracker_id,
            range_mode=range_mode,
            start_frame=start_frame,
            end_frame=end_frame,
            analysis_source_ids_by_recording=analysis_source_ids_by_recording or {},
        )
        self.aoi_tracking_controller.start_tracking(
            context.project_id,
            recording_ids,
            aoi_ids,
            tracker_id,
            range_mode,
            start_frame,
            end_frame,
            cutie_runtime_options=cutie_runtime_options,
            analysis_source_ids_by_recording=analysis_source_ids_by_recording,
        )

    def _confirm_delete_aoi(self, aoi_id: str) -> None:
        page = self.analysis_workspace.aoi_page
        answer = QMessageBox.question(
            page,
            "Delete AOI",
            f"Delete AOI '{aoi_id}' from the library?\nExisting mapping and review artifacts are retained, but this library definition cannot be restored automatically.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.aoi_controller.delete_aoi(aoi_id)

    def _begin_new_aoi(self) -> None:
        # Keep the controller boundary defensive as well as the visible page:
        # any legacy/integration caller entering frame AOI creation must use
        # the same paused frame before SAM2 is armed.
        if self.aoi_frame_controller.is_playing:
            log_event("aoi.frame_editor_auto_pause", "AOI frame editor paused before editing", level="INFO")
            self.aoi_frame_controller.pause()
        try:
            log_event("aoi.frame_editor_requested", "New frame AOI requested", level="INFO")
            self.aoi_controller.begin_new_aoi()
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _begin_aoi_group_reference(self, aoi_id: str, variant_id: str) -> None:
        try:
            self.aoi_controller.begin_group_reference(aoi_id, variant_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _begin_aoi_override(self, aoi_id: str) -> None:
        resolution = getattr(self.analysis_workspace.aoi_page.library, "_resolution", None)
        variant_id = getattr(resolution, "variant_id", None)
        if not variant_id:
            self.aoi_controller.error_occurred.emit(UserError(
                code="REFERENCE_RESOLUTION_FAILED",
                title="No recording group reference",
                message="Select an AOI with a resolved recording group before creating an override.",
                retryable=False,
            ))
            return
        try:
            self.aoi_controller.begin_override(aoi_id, variant_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _open_tracking_anchor_editor(self, recording_id: str, aoi_id: str) -> None:
        """Open the paused AOI frame editor for a missing local anchor."""
        context = self.project_context.current_context
        page = self.analysis_workspace.aoi_page
        tracking_page = self.analysis_workspace.run_monitor_page
        if context is None:
            tracking_page.readiness_status.setText(
                "Open a project before defining a mapping anchor."
            )
            return

        self._pending_tracking_anchor = (str(recording_id), str(aoi_id))
        page.show_frame_editor()
        page.set_tracking_anchor_target(aoi_id)
        self.analysis_workspace.switch_sub_page(3)

        if self.aoi_frame_controller.current_recording_id != recording_id:
            self._load_aoi_recording(recording_id)
            return

        if self.aoi_frame_controller.is_playing:
            self.aoi_frame_controller.pause()
        self._begin_pending_tracking_anchor()

    def _begin_pending_tracking_anchor(self) -> None:
        """Start the local-anchor edit once the requested recording is paused."""
        pending = self._pending_tracking_anchor
        if pending is None:
            return
        recording_id, aoi_id = pending
        if self.aoi_frame_controller.current_recording_id != recording_id:
            return
        if self.aoi_frame_controller.is_playing:
            return
        if getattr(self.aoi_controller.editor_state, "value", "") != "PAUSED":
            return
        try:
            self.aoi_controller.begin_tracking_anchor(aoi_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            self._pending_tracking_anchor = None
        else:
            self._pending_tracking_anchor = None

    def _edit_aoi_scope(self, aoi_id: str, variant_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        aois = getattr(self.analysis_workspace.aoi_page.library, "_aois", ())
        aoi = next((item for item in aois if item.aoi_id == aoi_id), None)
        variant = next((item for item in getattr(aoi, "variants", ()) if item.variant_id == variant_id), None)
        if variant is None:
            return
        try:
            recordings = self.aoi_port.list_recording_choices(context.project_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        source_recording_id = str(
            getattr(variant, "canonical_recording_id", "")
            or getattr(self.aoi_frame_controller, "current_recording_id", "")
            or (variant.recording_ids[0] if variant.recording_ids else "")
        ).strip()
        try:
            analysis_sources = (
                tuple(
                    self.analysis_source_port.list_sources(
                        context.project_id,
                        source_recording_id,
                    )
                )
                if source_recording_id
                else ()
            )
        except UserError:
            analysis_sources = ()
        dialog = AoiScopeDialog(
            recordings,
            selected_ids=variant.recording_ids,
            scope_mode=variant.scope_mode,
            parent=self.analysis_workspace.aoi_page,
            analysis_sources=analysis_sources,
            selected_source_id=getattr(variant, "analysis_source_id", "original_scene"),
            color_hex=getattr(aoi, "color_hex", "#3B82F6"),
        )
        self._aoi_scope_dialog = dialog

        def apply_scope() -> None:
            payload = dialog.payload()
            self.aoi_controller.update_variant_scope(
                aoi_id,
                variant_id,
                payload["scope_mode"],
                payload["recording_ids"],
                payload["analysis_source_id"],
            )
            new_color = payload.get("color_hex")
            if new_color and new_color != getattr(aoi, "color_hex", ""):
                self.aoi_controller.update_aoi(aoi_id, color_hex=new_color)

        if dialog.exec() == dialog.DialogCode.Accepted:
            apply_scope()

    def _create_aoi_group(self, aoi_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        try:
            recordings = self.aoi_port.list_recording_choices(context.project_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        aois = getattr(self.analysis_workspace.aoi_page.library, "_aois", ())
        aoi = next((item for item in aois if item.aoi_id == aoi_id), None)
        color_hex = getattr(aoi, "color_hex", "#3B82F6") if aoi else "#3B82F6"
        dialog = AoiScopeDialog(recordings, parent=self.analysis_workspace.aoi_page, color_hex=color_hex)
        self._aoi_scope_dialog = dialog
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        payload = dialog.payload()
        selected_ids = payload["recording_ids"]
        canonical = (
            self.aoi_frame_controller.current_recording_id
            or (selected_ids[0] if selected_ids else (recordings[0].recording_id if recordings else ""))
        )
        self.aoi_controller.create_variant(
            aoi_id,
            payload["scope_mode"],
            selected_ids,
            canonical,
        )
        new_color = payload.get("color_hex")
        if new_color and new_color != color_hex:
            self.aoi_controller.update_aoi(aoi_id, color_hex=new_color)

    def _save_aoi_candidate(self, payload) -> None:
        if payload:
            # The recording-card selector is the source of truth for the
            # paused frame.  Pass its immutable source pin into the AOI port;
            # the widget never opens a manifest or derives this ID itself.
            payload = dict(payload)
            page = self.analysis_workspace.aoi_page
            source_for_recording = getattr(page, "analysis_source_id_for_recording", None)
            if callable(source_for_recording):
                payload.setdefault(
                    "analysis_source_id",
                    source_for_recording(getattr(page, "_page6_current_recording_id", None)),
                )
            self.aoi_controller.save_aoi_edit(**payload)

    def _on_aoi_frame_ready(self, presentation) -> None:
        self._last_aoi_frame_presentation = presentation
        # Event Detection and the primary Review route use their own visible
        # presentation surfaces.  Do not push every decoded frame through the
        # hidden AOI Define canvas or image-context conversion.  Review still
        # receives the shared presentation through its dedicated connection;
        # this callback is only the AOI Define bridge.
        if not (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == 3
        ):
            return
        page = self.analysis_workspace.aoi_page
        page.set_frame_presentation(presentation)
        if self._recording_load_perf.enabled:
            self._record_recording_frame_milestone(
                "aoi_define",
                self.aoi_frame_controller.source,
                presentation,
                presented=True,
            )
        # The decoder resolves the persisted source descriptor before the
        # first frame.  Mirror that immutable pin into AOI Controller without
        # reloading anchors on every frame; source selection itself already
        # triggered the filtered recording-state reload.
        source = self.aoi_frame_controller.source
        if source is not None:
            self.aoi_controller.set_analysis_source(
                getattr(source, "analysis_source_id", "original_scene"),
                reload_recording_state=False,
            )
        frame = presentation.frame
        if (
            frame.width_px <= 0
            or frame.height_px <= 0
            or frame.bytes_per_line < frame.width_px * 4
            or frame.bytes_per_line % 4 != 0
            or len(frame.bgra_bytes) < frame.height_px * frame.bytes_per_line
        ):
            return
        self.aoi_controller.set_frame_context(
            frame_idx=frame.frame_index,
            frame_time_us=presentation.frame_time_us,
            image_rgb=None,
            paused=not self.aoi_frame_controller.is_playing,
            frame_generation=frame.generation,
            decoded_frame=frame,
        )
        self._begin_pending_tracking_anchor()

    def _record_aoi_frame_decoded(self, presentation) -> None:
        """Record decode completion for the currently visible shared-player page."""
        page_name = self._active_aoi_playback_page_name()
        if page_name is not None:
            self._record_recording_frame_milestone(
                page_name,
                self.aoi_frame_controller.source,
                presentation,
                presented=False,
            )

    def _active_aoi_playback_page_name(self) -> str | None:
        if self.router.current_route is PrimaryRoute.REVIEW:
            return "review"
        if self.router.current_route is PrimaryRoute.ANALYSIS:
            return {
                1: "event",
                3: "aoi_define",
                7: "aoi_review",
            }.get(self.analysis_workspace.stack.currentIndex())
        return None

    def _refresh_sync_preview_sources(self, *, force: bool = False) -> None:
        """Scan sync and mapping artifacts for all recordings without blocking UI or queuing.

        The filesystem scan runs in the shared TaskRunner pool (same pattern as
        the project-context preload in :meth:`_sync_project_context`); only the
        small result application happens on the UI side.  A project-context
        generation guard drops stale scans so a slow scan can never republish
        a previous project's recording list.
        """
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        project_id = context.project_id
        context_generation = self._analysis_context_generation
        active_recording_id = (
            getattr(self.sync_preview_controller, "_active_recording_id", None)
            or context.recording_id
        )
        sync_port = self.sync_preview_port
        if sync_port is None:
            return

        refresh_key = (project_id, context_generation, active_recording_id)
        if not force and self._sync_sources_inflight_key == refresh_key:
            return

        self._sync_sources_refresh_seq += 1
        refresh_seq = self._sync_sources_refresh_seq
        self._sync_sources_inflight_key = refresh_key

        def _scan():
            return tuple(sync_port.list_recording_choices(project_id))

        def _applied(_task_id: str, choices) -> None:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            current = self.project_context.current_context
            if (
                refresh_seq != self._sync_sources_refresh_seq
                or context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
            ):
                return
            choices = tuple(choices or ())
            statuses = {
                c.recording_id: {
                    "has_external": bool(getattr(c, "has_external_video", False)),
                    "has_mapping": bool(getattr(c, "mapping_available", False)),
                }
                for c in choices
            }
            signature = (
                project_id,
                context_generation,
                active_recording_id,
                choices,
                tuple(
                    (rec_id, info["has_external"], info["has_mapping"])
                    for rec_id, info in sorted(statuses.items())
                ),
            )
            if not force and self._sync_sources_last_signature == signature:
                return
            self._sync_sources_last_signature = signature
            if choices:
                self.sync_preview_controller.set_recording_choices(
                    project_id, choices, active_recording_id
                )
            if statuses:
                self.analysis_workspace.sync_preview_page.set_sync_statuses(statuses)

        def _failed(_task_id: str, error) -> None:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            log_event(
                "sync.refresh_sources_failed",
                "Fast scan of sync sources failed",
                level="WARNING",
                error=str(getattr(error, "message", error)),
            )

        try:
            self.task_runner.submit(
                _scan,
                task_id=f"sync_recording_scan_{uuid4().hex}",
                on_succeeded=_applied,
                on_failed=_failed,
            )
        except Exception as err:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            log_event(
                "sync.refresh_sources_failed",
                "Fast scan of sync sources failed",
                level="WARNING",
                error=err,
            )

    def _refresh_sync_after_analysis_task(self, task_id: str, state: TaskState) -> None:
        if state is TaskState.SUCCEEDED and task_id.startswith("batch_evt_"):
            self._refresh_sync_preview_sources(force=True)

    def _on_project_workspace_back_requested(self) -> None:
        """Leave the create/edit form toward wherever the operator started it."""
        if self.project_workspace.consume_creation_return_to_selection():
            # Cancel from the selection page's New Project entry returns to
            # the recent-project list; the Welcome entry keeps returning to
            # the Welcome page.
            self.show_project_selection()
            return
        self.router.navigate(PrimaryRoute.WELCOME)

    def show_project_selection(self) -> None:
        """Load the V01 project list for the primary Project workspace."""
        self.router.navigate(PrimaryRoute.PROJECT)
        cached = self.project_controller.cached_projects
        if cached is not None:
            self.project_workspace.show_project_selection(
                cached, active_project_id=self.state.active_project_id
            )
            self.project_controller.list_projects_async()
            return
        # Switch the inner workspace immediately so a slow/erroring list
        # request can never leave the user looking at the create form.
        self.project_workspace.show_project_selection(
            [], active_project_id=self.state.active_project_id
        )
        self.project_controller.list_projects()

    def _show_project_selection(self, projects) -> None:
        self.project_workspace.show_project_selection(
            projects,
            active_project_id=self.state.active_project_id,
        )

    def switch_project(self, project_id: str) -> None:
        """Switch context and return to the selected project's Analysis summary."""
        self._start_project_open(project_id)

    def _show_project_task_error(self, task_id: str, error) -> None:
        if task_id.startswith(("inspect_", "import_")):
            self.project_workspace.import_page.set_error(error)

    def _setup_analysis_flow(self) -> None:
        workspace = self.analysis_workspace
        controller = self.analysis_controller
        self._wire_processing_defaults()
        workspace.event_detection_page.pipeline_requested.connect(
            self._start_pipeline
        )
        workspace.event_detection_page.save_draft_requested.connect(
            self._save_preprocessing_draft
        )
        workspace.event_detection_page.load_draft_requested.connect(
            self._load_preprocessing_draft
        )
        workspace.event_detection_page.cancel_requested.connect(controller.cancel_task)
        controller.step_states_updated.connect(workspace.update_step_states)
        controller.detectors_updated.connect(
            workspace.event_detection_page.set_detectors
        )
        controller.runs_updated.connect(workspace.event_detection_page.set_event_runs)
        controller.visual_event_runs_updated.connect(
            workspace.event_detection_page.set_visual_event_runs
        )
        controller.visual_event_runs_failed.connect(
            workspace.event_detection_page.set_visual_event_runs_failed
        )
        # AOI/Review key their event-run catalog by recording.  The
        # identity-less ``runs_updated`` stream (emitted empty on every
        # context change) must not own their selector; the identity-scoped
        # signals below deliver per-recording catalogs instead.
        controller.analysis_event_runs_updated.connect(
            self._on_analysis_event_runs_updated
        )
        controller.analysis_event_runs_failed.connect(
            self._on_analysis_event_runs_failed
        )
        # Detection/batch completions refresh each affected recording's
        # catalog through the identity-carrying visual stream; seed the AOI
        # caches from it too (a directed per-recording update, not a
        # page-global refresh).
        controller.visual_event_runs_updated.connect(
            self._on_visual_event_runs_updated_for_aoi_catalog
        )
        controller.preprocessing_config_loaded.connect(
            workspace.event_detection_page.set_config_from_draft
        )
        controller.preprocessing_config_saved.connect(
            workspace.event_detection_page.set_draft_saved
        )
        controller.event_completed.connect(
            lambda run: self._reload_event_runs(getattr(run, "event_run_id", None))
        )
        controller.event_completed.connect(
            lambda _run: self._refresh_sync_preview_sources()
        )
        controller.progress_changed.connect(workspace.event_detection_page.set_progress)
        controller.task_state_changed.connect(
            workspace.event_detection_page.set_task_state
        )
        controller.error_occurred.connect(
            workspace.event_detection_page.set_error
        )
        controller.eligibility_loaded.connect(
            workspace.set_recordings
        )

        controller.group_qa_loaded.connect(
            workspace.event_detection_page.set_group_qa
        )
        controller.group_qa_loaded.connect(
            lambda _summary: self._refresh_sync_preview_sources()
        )
        controller.task_state_changed.connect(self._refresh_sync_after_analysis_task)
        page = workspace.event_detection_page
        page.run_selected.connect(controller.select_event_run)
        page.run_selected.connect(self._load_event_playback_artifacts)
        page.event_overlay_requested.connect(self._load_event_playback_artifacts)

        page.preview_requested.connect(controller.load_event_preview)
        page.qa_requested.connect(controller.load_event_qa_summary)
        page.artifact_availability_requested.connect(controller.load_event_artifact_availability)
        page.note_load_requested.connect(controller.load_run_note)
        page.note_save_requested.connect(controller.save_run_note)
        page.export_requested.connect(controller.export_event_artifacts)
        page.review_requested.connect(self._open_review_for_run)
        page.inspect_recording_requested.connect(controller.load_event_runs)
        page.continue_to_preview_requested.connect(
            lambda: self.analysis_workspace.switch_sub_page(2)
        )
        controller.event_preview_loaded.connect(page.set_preview)
        controller.event_qa_loaded.connect(page.set_qa_summary)
        controller.artifact_availability_loaded.connect(page.set_artifact_availability)
        controller.note_loaded.connect(page.set_run_note)
        controller.note_saved.connect(page.set_run_note)
        controller.event_query_state_changed.connect(page.set_event_query_state)
        controller.event_query_failed.connect(page.set_event_query_failed)
        controller.export_completed.connect(page.set_export_completed)
        controller.export_failed.connect(page.set_export_failed)

        # Review reads the selected run's real gaze and event artefacts.
        self.review_controller.gaze_batch_loaded.connect(
            self.review_workspace.set_gaze_samples
        )
        self.review_controller.events_loaded.connect(
            self.review_workspace.set_events
        )
        self.review_controller.gaze_batch_loaded.connect(
            workspace.aoi_page.set_gaze_samples
        )
        self.review_controller.gaze_batch_loaded.connect(
            workspace.aoi_review_page.set_gaze_samples
        )
        # AOI Page6 swim lanes follow the operator-selected (source × run)
        # pair.  The context-carrying variant lets the bootstrap drop
        # foreign-run responses; Page7 keeps its existing unfiltered
        # consumer, while Epoch uses the context-carrying variant below.
        self.review_controller.events_loaded_with_context.connect(
            self._forward_review_events_to_aoi_page
        )
        self.review_controller.events_loaded.connect(
            workspace.aoi_review_page.set_events
        )
        self.review_controller.events_loaded_with_context.connect(
            self._on_epoch_review_events_loaded
        )
        self.aoi_frame_controller.frame_ready.connect(
            self._set_review_workspace_frame_presentation
        )
        self.aoi_frame_controller.frame_ready.connect(
            self._load_review_frame_overlay
        )
        self.aoi_frame_controller.source_loaded.connect(
            self.review_workspace.set_video_source
        )
        self.review_workspace.cursor_changed.connect(
            self.aoi_frame_controller.seek_frame
        )
        self.review_controller.mapping_runs_loaded.connect(
            self.review_workspace.set_mapping_runs
        )
        self.review_controller.review_context_loaded.connect(
            self.review_workspace.set_review_context_data
        )
        self.review_controller.review_context_loaded.connect(
            self._load_initial_review_frame_overlay
        )
        self.review_controller.mapping_masks_loaded.connect(
            self.review_workspace.set_mapping_masks
        )
        self.review_controller.mapping_frame_data_loaded.connect(
            workspace.aoi_review_page.set_mapping_frame_data
        )
        self.review_controller.mapping_frame_data_loaded.connect(
            self.epoch_labeling_controller.set_mapping_frame_data
        )
        self.review_controller.review_fixation_context_loaded.connect(
            workspace.aoi_review_page.set_review_fixation_context
        )
        self.review_controller.review_fixations_loaded.connect(
            workspace.aoi_review_page.set_review_fixations
        )
        self.review_controller.review_fixations_loaded.connect(
            workspace.epoch_labeling_page.set_timeline_fixations
        )
        self.review_controller.review_fixations_loaded.connect(
            self._on_gps_review_fixations_loaded
        )
        self.review_controller.review_fixations_loaded.connect(
            self._refresh_page7_review_overlay_after_fixations
        )
        workspace.aoi_review_page.review_current_fixation_changed.connect(
            self._prefetch_page7_review_current_fixation
        )
        self.review_controller.review_version_history_loaded.connect(
            self._on_page7_review_version_history_loaded
        )
        # A version history worker can finish before the source descriptor.
        # AOIReviewPage queues that source-mismatched DTO and emits this
        # signal after the matching source is installed, allowing the normal
        # fixation/frame initialization path to run exactly once.
        workspace.aoi_review_page.review_version_history_replayed.connect(
            self._on_page7_review_version_history_loaded
        )
        self.review_controller.review_drafts_loaded.connect(
            self._on_page7_review_drafts_loaded
        )
        self.review_controller.review_drafts_loaded_for_recording.connect(
            self._on_page7_review_drafts_loaded_for_recording
        )
        self.review_controller.review_reference_saved.connect(
            self._on_page7_review_reference_saved
        )
        self.review_controller.review_draft_created.connect(
            self._on_page7_review_draft_created
        )
        self.review_controller.review_draft_withdrawn.connect(
            self._on_page7_review_draft_withdrawn
        )
        self.review_controller.review_draft_retried.connect(
            self._on_page7_review_draft_retried
        )
        self.review_controller.review_batch_created.connect(
            self._on_page7_review_batch_created
        )
        self.review_controller.review_batch_creation_failed.connect(
            self._on_page7_review_batch_creation_failed
        )
        self.review_controller.review_batch_finished.connect(
            self._on_page7_review_batch_finished
        )
        self.review_controller.review_batch_progress.connect(
            workspace.aoi_review_page.set_review_batch_progress
        )
        self.review_controller.review_batch_cancelled.connect(
            self._on_page7_review_batch_cancelled
        )
        self.review_controller.review_fixation_commit_finished.connect(
            self._on_page7_review_fixation_committed
        )
        self.review_controller.review_session_summary_loaded.connect(
            lambda summary: self.analysis_workspace.aoi_review_page.set_review_session_summary(
                summary
            )
        )
        self.review_controller.review_session_published.connect(
            self._on_page7_review_published
        )
        self.review_controller.error_occurred.connect(
            self._on_page7_review_settlement_error
        )
        self.review_controller.issue_updated.connect(
            self.review_workspace.set_issue_updated
        )
        self.review_controller.correction_created.connect(
            self._reload_review_after_correction
        )
        self.review_controller.correction_deleted.connect(
            lambda _correction_id: self._reload_review_context()
        )
        self.review_controller.seed_preview_loaded.connect(
            self.review_workspace.set_seed_preview
        )
        self.review_controller.seed_accepted.connect(
            self.review_workspace.set_seed_accepted
        )
        self.review_controller.version_approved.connect(
            self.review_workspace.set_version_approved
        )
        self.review_controller.recompute_progress.connect(
            self.review_workspace.set_recompute_progress
        )
        self.review_controller.recompute_finished.connect(
            self.review_workspace.set_recompute_finished
        )
        self.review_controller.recompute_finished.connect(
            self._reload_review_after_recompute
        )
        self.review_workspace.mapping_run_selected.connect(
            self._load_selected_review_mapping_run
        )
        self.review_workspace.subject_changed.connect(
            self._on_mapping_review_subject_changed
        )
        self.review_workspace.version_selected.connect(
            self._load_selected_review_version
        )
        self.review_workspace.comparison_version_selected.connect(
            self._load_selected_review_comparison
        )
        self.review_workspace.confirm_requested.connect(
            lambda: self._decide_current_review_issue("confirmed_ok")
        )
        self.review_workspace.follow_up_requested.connect(
            lambda: self._decide_current_review_issue("follow_up")
        )
        self.review_workspace.run_revisions_requested.connect(
            self._run_selected_review_revisions
        )
        self.review_workspace.approve_version_requested.connect(
            self._approve_selected_review_version
        )
        self.review_workspace.manual_issue_requested.connect(
            self._create_selected_review_issue
        )
        self.review_workspace.create_revision_requested.connect(
            self._create_selected_review_revision
        )
        self.review_workspace.mask_preview_requested.connect(
            self._preview_selected_review_mask
        )
        self.review_workspace.mask_accept_requested.connect(
            self._accept_selected_review_mask
        )

        # Wire SYN: Video Preview & Sync Page
        sync_page = workspace.sync_preview_page
        sync_ctrl = self.sync_preview_controller

        sync_ctrl.recordings_loaded.connect(sync_page.set_recordings)
        sync_ctrl.source_loaded.connect(sync_page.set_source)
        sync_ctrl.source_loaded.connect(
            lambda source: self._record_recording_source_resolved("sync", source)
        )
        sync_ctrl.sync_pair_loaded.connect(sync_page.set_sync_pair)
        sync_ctrl.event_runs_loaded.connect(sync_page.set_event_runs)
        sync_ctrl.event_sources_loaded.connect(
            lambda recording_id, sources: sync_page.set_event_sources(
                sources, recording_id=recording_id
            )
        )
        sync_ctrl.settings_loaded.connect(sync_page.set_settings)
        sync_ctrl.playback_state_changed.connect(sync_page.set_playback_state)
        sync_ctrl.playback_state_changed.connect(
            lambda state: self._finish_load_on_playback_error(
                "sync",
                getattr(sync_ctrl, "_active_project_id", None),
                getattr(sync_ctrl, "_active_recording_id", None),
                state,
            )
        )
        if self._recording_load_perf.enabled:
            sync_ctrl.frame_ready.connect(
                lambda presentation: self._record_recording_frame_milestone(
                    "sync", getattr(sync_ctrl, "_current_source", None), presentation,
                    presented=False,
                )
            )
        sync_ctrl.frame_ready.connect(sync_page.set_presentation)
        if self._recording_load_perf.enabled:
            sync_ctrl.frame_ready.connect(
                lambda presentation: self._record_recording_frame_milestone(
                    "sync", getattr(sync_ctrl, "_current_source", None), presentation,
                    presented=True,
                )
            )
        sync_ctrl.external_playback_state_changed.connect(sync_page.set_external_playback_state)
        sync_ctrl.external_frame_ready.connect(sync_page.set_external_presentation)
        sync_ctrl.gaze_transfer_state_changed.connect(sync_page.set_gaze_transfer_state)
        sync_ctrl.external_error.connect(sync_page.set_external_error)

        sync_page.play_requested.connect(sync_ctrl.play)
        sync_page.pause_requested.connect(sync_ctrl.pause)
        sync_page.seek_frame_requested.connect(sync_ctrl.seek_frame)
        sync_page.step_frames_requested.connect(sync_ctrl.step_frames)
        sync_page.external_play_requested.connect(sync_ctrl.play_external)
        sync_page.external_pause_requested.connect(sync_ctrl.pause_external)
        sync_page.external_seek_frame_requested.connect(sync_ctrl.seek_external_frame)
        sync_page.external_step_frames_requested.connect(sync_ctrl.step_external_frames)
        sync_page.speed_changed.connect(sync_ctrl.set_speed)
        sync_page.event_run_selected.connect(sync_ctrl.choose_event_run)
        sync_page.event_source_selected.connect(sync_ctrl.choose_event_source)
        sync_page.settings_changed.connect(sync_ctrl.save_settings)
        sync_page.source_identity_verification_requested.connect(
            sync_ctrl.verify_active_source_identity
        )
        sync_page.source_identity_verification_cancel_requested.connect(
            sync_ctrl.cancel_source_identity_verification
        )
        sync_ctrl.source_identity_verification_started.connect(
            sync_page.set_source_identity_verification_started
        )
        sync_ctrl.source_identity_verification_progress.connect(
            sync_page.set_source_identity_verification_progress
        )
        sync_ctrl.source_identity_verification_finished.connect(
            sync_page.set_source_identity_verification_finished
        )
        sync_ctrl.source_identity_verification_error.connect(
            sync_page.set_source_identity_verification_error
        )
        sync_ctrl.source_identity_verification_cancelled.connect(
            sync_page.set_source_identity_verification_cancelled
        )
        sync_page.alignment_requested.connect(sync_ctrl.run_alignment)
        sync_page.alignment_confirmed.connect(sync_ctrl.set_alignment_confirmed)
        sync_ctrl.alignment_confirmation_finished.connect(
            sync_page.set_alignment_confirmation_finished
        )
        sync_ctrl.alignment_confirmation_error.connect(
            sync_page.set_alignment_confirmation_error
        )
        sync_page.mapping_requested.connect(
            lambda: sync_ctrl.run_gaze_transfer(
                recording_ids=sync_page.selected_recording_ids()
            )
        )
        sync_page.mapping_cancel_requested.connect(sync_ctrl.cancel_gaze_transfer)
        sync_page.save_dataset_requested.connect(
            lambda: sync_ctrl.save_materialized_action_dataset()
        )
        sync_ctrl.action_dataset_saved.connect(
            self._on_sync_dataset_saved
        )
        sync_ctrl.action_dataset_save_error.connect(
            sync_page.set_dataset_save_error
        )
        sync_ctrl.action_dataset_save_progress.connect(
            sync_page.set_dataset_save_progress
        )
        sync_ctrl.alignment_started.connect(sync_page.set_alignment_started)
        sync_ctrl.alignment_progress.connect(sync_page.set_alignment_progress)
        sync_ctrl.alignment_finished.connect(sync_page.set_alignment_finished)
        sync_ctrl.alignment_batch_finished.connect(sync_page.set_alignment_batch_finished)
        sync_ctrl.alignment_error.connect(sync_page.set_alignment_error)
        sync_ctrl.alignment_cancelled.connect(sync_page.set_alignment_cancelled)
        sync_ctrl.gaze_transfer_started.connect(sync_page.set_mapping_started)
        sync_ctrl.gaze_transfer_progress.connect(sync_page.set_mapping_progress)
        sync_ctrl.gaze_transfer_finished.connect(sync_page.set_mapping_finished)
        sync_ctrl.gaze_transfer_error.connect(sync_page.set_mapping_error)
        sync_ctrl.gaze_transfer_cancelled.connect(sync_page.set_mapping_cancelled)
        sync_page.subject_selected.connect(self._load_sync_recording)
        sync_page.refresh_subjects_btn.clicked.connect(
            lambda: self.project_context.current_context and sync_ctrl.load_project_recordings(
                self.project_context.current_context.project_id,
                self.project_context.current_context.recording_id,
            )
        )

        # Wire AOI & Visual Recognition Page
        aoi_page = workspace.aoi_page
        review_page = workspace.aoi_review_page
        aoi_ctrl = self.aoi_controller
        run_page = workspace.run_monitor_page
        tracking_ctrl = self.aoi_tracking_controller
        aoi_frame_ctrl = self.aoi_frame_controller

        workspace.sub_page_changed.connect(self._on_analysis_sub_page_changed)
        workspace.sub_page_changed.connect(self._on_review_pinned_source_sub_page_changed)

        aoi_ctrl.aois_loaded.connect(aoi_page.set_aois)
        aoi_ctrl.fixation_attribution_preflight_started.connect(
            aoi_page.set_mapping_preflight_started
        )
        aoi_ctrl.fixation_attribution_preflight_completed.connect(
            aoi_page.set_mapping_preflight_result
        )
        aoi_ctrl.fixation_attribution_preflight_failed.connect(
            aoi_page.set_mapping_preflight_error
        )
        aoi_ctrl.aois_loaded.connect(workspace.epoch_labeling_page.set_timeline_aois)
        aoi_ctrl.aois_loaded.connect(
            lambda aois: run_page.set_aois(tuple(item.aoi_id for item in aois))
        )
        # Page7 uses the same Page6 AOI Library surface.  Keep the full
        # backend DTOs intact so names, references, variants, and previews
        # are rendered from the same source as AOI Define.
        aoi_ctrl.aois_loaded.connect(review_page.set_aois)
        aoi_page.new_aoi_requested.connect(
            lambda: aoi_ctrl.create_aoi("New AOI", "Custom AOI definition")
        )

        # Page7 inherits the Page6 AOI workspace.  Its recording selection and
        # library actions therefore use the same controller boundary as the
        # definition page; no page-local file or DTO lookup is introduced.
        review_page.recording_selected.connect(self._load_aoi_review_recording)
        review_page.sam2_reselect_requested.connect(
            self._begin_page7_sam_reselection
        )
        review_page.sam2_cancel_requested.connect(self._cancel_page7_sam_reselection)
        review_page.sam2_undo_requested.connect(aoi_ctrl.undo_last_point)
        review_page.sam2_clear_requested.connect(aoi_ctrl.clear_points)
        review_page.save_reference_requested.connect(
            self._save_page7_review_reference
        )
        review_page.rebuild_requested.connect(self._create_page7_rebuild_draft)
        # Resolve the real fixation/object context as soon as a mapped Review
        # recording is paused.  This keeps the two primary actions usable
        # without requiring a separate hidden "编辑" bootstrap step.
        review_page.review_context_requested.connect(
            self._prepare_page7_review_context
        )
        review_page.manual_inspection_requested.connect(
            self._prepare_page7_review_context
        )
        review_page.review_object_selected.connect(
            self._select_page7_review_object
        )
        review_page.review_version_selected.connect(
            self._on_page7_review_version_selected
        )
        review_page.review_version_delete_requested.connect(
            self._delete_page7_review_version
        )
        self.review_controller.mapping_version_deleted.connect(
            self._on_page7_mapping_version_deleted
        )
        review_page.unassign_requested.connect(self._create_page7_unassign_draft)
        review_page.fixation_decision_requested.connect(
            self._create_page7_fixation_decision_draft
        )
        # Two-tier confirmation: L1 commits one fixation immediately, L2
        # publishes the reviewed head as the recording's mapping record.
        review_page.fixation_review_commit_requested.connect(
            self._commit_page7_fixation_review
        )
        review_page.review_session_summary_requested.connect(
            self._load_page7_review_session_summary
        )
        review_page.review_session_publish_requested.connect(
            self._publish_page7_review_session
        )
        # Only enable the two confirmation entries when the port really
        # provides them; otherwise the operation area keeps its explicit
        # "entry not wired" state instead of offering a dead button.
        review_port = getattr(self.review_controller, "review_port", None)
        if callable(getattr(review_port, "commit_fixation_review", None)):
            review_page.set_fixation_commit_available(True)
        if callable(getattr(review_port, "publish_review_session", None)):
            review_page.set_review_publish_available(True)
        review_page.withdraw_review_draft_requested.connect(
            self._withdraw_page7_review_draft
        )
        review_page.retry_review_draft_requested.connect(
            self._retry_page7_review_draft
        )
        review_page.execute_pending_requested.connect(self._execute_page7_pending_reviews)
        review_page.cancel_pending_requested.connect(
            self.review_controller.cancel_review_batch
        )
        review_page.play_requested.connect(aoi_frame_ctrl.play)
        review_page.pause_requested.connect(aoi_frame_ctrl.pause)
        review_page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        review_page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        review_page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)
        review_page.new_frame_aoi_requested.connect(self._begin_new_aoi)
        review_page.aoi_selected.connect(
            lambda aoi_id: aoi_ctrl.load_resolution(
                aoi_id,
                getattr(review_page, "_page6_current_recording_id", None),
                review_page.analysis_source_id_for_recording(
                    getattr(review_page, "_page6_current_recording_id", None)
                ),
            )
        )
        review_page.edit_group_requested.connect(self._begin_aoi_group_reference)
        review_page.edit_scope_requested.connect(self._edit_aoi_scope)
        review_page.create_override_requested.connect(self._begin_aoi_override)
        review_page.create_group_requested.connect(self._create_aoi_group)
        review_page.delete_aoi_requested.connect(self._confirm_delete_aoi)
        review_page.sam_cancel_requested.connect(aoi_ctrl.cancel_segmentation)

        aoi_frame_ctrl.recordings_loaded.connect(aoi_page.set_recordings)
        aoi_frame_ctrl.recordings_loaded.connect(run_page.set_recordings)
        aoi_frame_ctrl.recordings_loaded.connect(review_page.set_recordings)
        aoi_frame_ctrl.current_snapshot_reused.connect(
            self._restore_active_aoi_player_snapshot
        )
        aoi_frame_ctrl.source_overlay_scope_changed.connect(
            self._on_aoi_source_overlay_scope_changed
        )
        aoi_frame_ctrl.source_loaded.connect(aoi_page.set_source)
        aoi_frame_ctrl.source_loaded.connect(review_page.set_source)
        aoi_frame_ctrl.frame_timeline_loaded.connect(aoi_page.set_frame_timeline)
        aoi_frame_ctrl.frame_timeline_loaded.connect(review_page.set_frame_timeline)
        aoi_frame_ctrl.source_loaded.connect(
            lambda source: source is not None
            and aoi_page.set_current_recording(source.recording_id)
        )
        aoi_frame_ctrl.source_loaded.connect(
            lambda source: source is not None
            and review_page.set_current_recording(source.recording_id)
        )
        aoi_frame_ctrl.source_loaded.connect(self._on_page7_review_source_loaded)
        if self._recording_load_perf.enabled:
            for page_name in ("aoi_define", "aoi_review", "event", "review"):
                aoi_frame_ctrl.source_loaded.connect(
                    lambda source, name=page_name: self._record_recording_source_resolved(
                        name, source
                    )
                )
        aoi_frame_ctrl.thumbnail_frames_ready.connect(
            self._set_aoi_review_thumbnail_frames
        )
        review_page.thumbnail_frames_requested.connect(
            self._request_aoi_review_thumbnails
        )
        aoi_frame_ctrl.playback_state_changed.connect(aoi_page.set_playback_state)
        aoi_frame_ctrl.playback_state_changed.connect(review_page.set_playback_state)
        aoi_frame_ctrl.playback_state_changed.connect(
            lambda state: self._finish_load_on_playback_error(
                self._active_aoi_playback_page_name(),
                getattr(self.project_context.current_context, "project_id", None),
                aoi_frame_ctrl.current_recording_id,
                state,
            )
        )
        aoi_frame_ctrl.playback_state_changed.connect(
            lambda _state: aoi_ctrl.set_playback_state(not aoi_frame_ctrl.is_playing)
        )
        if self._recording_load_perf.enabled:
            aoi_frame_ctrl.frame_ready.connect(self._record_aoi_frame_decoded)
        aoi_frame_ctrl.frame_ready.connect(self._on_aoi_frame_ready)
        # Resolve the exact visible mapping read before the Review canvas is
        # presented; the following callback can then synchronously reapply a
        # cache hit and start only the bounded lookahead warm-up.
        aoi_frame_ctrl.frame_ready.connect(self._load_aoi_review_frame_data)
        aoi_frame_ctrl.frame_ready.connect(
            self._set_aoi_review_frame_presentation
        )
        aoi_frame_ctrl.error_occurred.connect(aoi_page.set_error)
        aoi_frame_ctrl.error_occurred.connect(review_page.set_error)
        self.review_controller.error_occurred.connect(review_page.set_error)
        aoi_frame_ctrl.source_loaded.connect(self._set_event_scene_source)
        aoi_frame_ctrl.frame_timeline_loaded.connect(
            self.analysis_workspace.event_detection_page.set_scene_frame_timeline
        )
        aoi_frame_ctrl.playback_state_changed.connect(self._set_event_scene_playback_state)
        aoi_frame_ctrl.frame_ready.connect(self._set_event_scene_frame)
        aoi_frame_ctrl.error_occurred.connect(self._set_event_scene_error)
        aoi_ctrl.state_changed.connect(aoi_page.set_editor_state)
        aoi_ctrl.sam_prompt_activation_requested.connect(aoi_page.activate_sam_prompt)
        aoi_ctrl.sam_progress_changed.connect(aoi_page.set_sam_progress)
        # Preload owns a dedicated tri-state channel so the hidden
        # segmentation dialog (minimumDuration=0) can never pop for a
        # background warm-up event.
        aoi_ctrl.sam_preload_state_changed.connect(aoi_page.set_sam_preload_status)
        aoi_ctrl.fixation_attribution_progress_changed.connect(
            aoi_page.set_fixation_attribution_progress
        )
        aoi_ctrl.fixation_attribution_started.connect(
            aoi_page.set_fixation_attribution_started
        )
        aoi_ctrl.fixation_attribution_completed.connect(
            self._on_aoi_mapping_completed
        )
        # Batch runs report per-item failures only through these signals; the
        # run card would otherwise stay "running" forever when an item fails.
        aoi_ctrl.fixation_attribution_batch_item_completed.connect(
            aoi_page.set_fixation_attribution_batch_item_result
        )
        aoi_ctrl.fixation_attribution_batch_finished.connect(
            aoi_page.set_fixation_attribution_batch_finished
        )
        aoi_ctrl.candidate_changed.connect(aoi_page.set_candidate)
        aoi_ctrl.anchor_saved.connect(aoi_page.set_tracking_anchor_saved)
        aoi_ctrl.error_occurred.connect(aoi_page.set_error)
        aoi_ctrl.resolution_changed.connect(review_page.set_resolution)
        aoi_ctrl.state_changed.connect(review_page.set_editor_state)
        aoi_ctrl.sam_prompt_activation_requested.connect(review_page.activate_sam_prompt)
        aoi_ctrl.sam_progress_changed.connect(review_page.set_sam_progress)
        aoi_ctrl.candidate_changed.connect(review_page.set_candidate)
        aoi_ctrl.anchor_saved.connect(review_page.set_tracking_anchor_saved)
        aoi_ctrl.error_occurred.connect(review_page.set_error)
        aoi_ctrl.fixation_attribution_failed.connect(
            lambda _task_id, error: aoi_page.set_fixation_attribution_error(error)
        )
        aoi_page.sam_cancel_requested.connect(aoi_ctrl.cancel_segmentation)
        aoi_page.cancel_new_frame_aoi_requested.connect(aoi_ctrl.discard_aoi_edit)
        # The operator-selected (source × run) pair drives the swim lanes:
        # a local run loads its review events with that explicit run id,
        # the native sentinel keeps the vendor stream, and a source-level
        # external selection stays on the immutable overlay.
        aoi_page.event_source_selected.connect(
            self._on_aoi_page_event_source_selected
        )
        review_page.sam_point_requested.connect(aoi_ctrl.add_positive_point)
        review_page.undo_point_requested.connect(aoi_ctrl.undo_last_point)
        review_page.clear_points_requested.connect(aoi_ctrl.clear_points)

        # Epoch Labeling has independent frame playback and immutable saves.
        epoch_page = workspace.epoch_labeling_page
        epoch_ctrl = self.epoch_labeling_controller
        # Source selection is a recording-level action shared by all
        # post-Sync analysis surfaces.  Persist it through the application
        # port, then reload active decoders so no frame/overlay cache can be
        # reused across source identities.
        aoi_page.analysis_source_changed.connect(self._set_analysis_source)
        review_page.analysis_source_changed.connect(self._set_analysis_source)
        epoch_page.event_source_selected.connect(self._on_epoch_menu_event_source_selected)
        run_page.analysis_source_changed.connect(self._set_analysis_source)
        epoch_ctrl.recordings_loaded.connect(epoch_page.set_recordings)
        epoch_ctrl.source_loaded.connect(epoch_page.set_source)
        epoch_ctrl.frame_timeline_loaded.connect(epoch_page.set_frame_timeline)
        epoch_ctrl.source_loaded.connect(self._on_epoch_source_loaded)
        epoch_ctrl.initial_load_finished.connect(self._on_project_epoch_initial_ready)
        epoch_ctrl.source_loaded.connect(
            lambda source: self._record_recording_source_resolved("epoch", source)
        )
        epoch_ctrl.annotation_context_ready_changed.connect(
            epoch_page.set_annotation_context_ready
        )
        epoch_ctrl.labels_loaded.connect(epoch_page.set_labels)
        epoch_ctrl.revision_loaded.connect(epoch_page.set_revision)
        epoch_ctrl.design_loaded.connect(epoch_page.set_experiment_design)
        epoch_ctrl.section_revision_loaded.connect(epoch_page.set_section_revision)
        epoch_ctrl.export_result_loaded.connect(epoch_page.set_export_result)
        if self._recording_load_perf.enabled:
            epoch_ctrl.frame_ready.connect(
                lambda presentation: self._record_recording_frame_milestone(
                    "epoch", epoch_ctrl.source, presentation, presented=False
                )
            )
        epoch_ctrl.frame_ready.connect(epoch_page.set_presentation)
        if self._recording_load_perf.enabled:
            epoch_ctrl.frame_ready.connect(
                lambda presentation: self._record_recording_frame_milestone(
                    "epoch", epoch_ctrl.source, presentation, presented=True
                )
            )
        epoch_ctrl.frame_ready.connect(self._load_epoch_mapping_frame_data)
        epoch_ctrl.playback_state_changed.connect(epoch_page.set_playback_state)
        epoch_ctrl.playback_state_changed.connect(
            lambda state: self._finish_load_on_playback_error(
                "epoch",
                getattr(epoch_ctrl, "_project_id", None),
                epoch_ctrl.current_recording_id,
                state,
            )
        )
        epoch_ctrl.save_state_changed.connect(epoch_page.set_save_state)
        epoch_ctrl.import_capability_loaded.connect(epoch_page.set_import_capability)
        epoch_ctrl.event_runs_loaded.connect(epoch_page.set_event_runs)
        epoch_ctrl.event_runs_loaded.connect(self._apply_epoch_menu_event_preference)
        epoch_ctrl.settings_loaded.connect(epoch_page.set_settings)
        epoch_ctrl.settings_loaded.connect(self._on_epoch_settings_loaded)
        epoch_ctrl.overlay_window_loaded.connect(epoch_page.set_overlay_window)
        epoch_ctrl.error_occurred.connect(epoch_page.set_error)
        epoch_page.recording_selected.connect(self._load_epoch_recording)
        epoch_page.play_requested.connect(epoch_ctrl.play)
        epoch_page.pause_requested.connect(epoch_ctrl.pause)
        epoch_page.seek_frame_requested.connect(epoch_ctrl.seek_frame)
        epoch_page.seek_and_play_requested.connect(epoch_ctrl.seek_and_play)
        epoch_page.step_frames_requested.connect(epoch_ctrl.step_frames)
        epoch_page.save_design_requested.connect(epoch_ctrl.save_experiment_design)
        epoch_page.save_section_requested.connect(epoch_ctrl.save_condition_section)
        epoch_page.delete_section_requested.connect(epoch_ctrl.delete_condition_section)
        epoch_page.finalize_sections_requested.connect(epoch_ctrl.finalize_condition_sections)
        epoch_page.reopen_sections_requested.connect(epoch_ctrl.reopen_condition_sections)
        epoch_page.export_sections_requested.connect(epoch_ctrl.export_current_sections)
        epoch_page.event_run_selected.connect(epoch_ctrl.choose_event_run)
        epoch_page.event_run_selected.connect(self._load_epoch_timeline_events)
        epoch_page.overlay_options_changed.connect(
            lambda settings: epoch_ctrl.set_overlay_options(settings, persist=True)
        )
        epoch_page.mapping_overlay_options_changed.connect(
            epoch_ctrl.set_mapping_overlay_options
        )
        epoch_page.mapping_overlay_options_changed.connect(
            lambda _show_mask, _show_semantic: self._load_epoch_mapping_frame_data()
        )
        epoch_page.playback_rate_changed.connect(epoch_ctrl.set_speed)
        epoch_page.page_deactivated.connect(epoch_ctrl.deactivate)
        # Marker-driven segmentation: the page dialog acts only through the
        # controller's marker port; state returns via controller signals.
        epoch_ctrl._batch_controller = self.recording_batch_controller
        epoch_page.bind_marker_controller(epoch_ctrl)

        # GPS Epoch page: same controller contract, isolated playback context.
        # Presentation layers arrive with milestones M2a-M4; the wiring below
        # already mirrors the Label Epoch signal surface so later milestones
        # only extend the page itself.
        gps_page = workspace.gps_epoch_page
        gps_ctrl = self.gps_epoch_controller
        gps_ctrl.source_loaded.connect(gps_page.set_source)
        gps_ctrl.source_loaded.connect(self._on_gps_epoch_source_loaded)
        gps_ctrl.settings_loaded.connect(self._load_gps_timeline_events)
        gps_ctrl.settings_loaded.connect(self._sync_gps_event_run_context)
        gps_ctrl.event_runs_loaded.connect(
            lambda runs: self._apply_epoch_menu_event_preference(runs, gps=True)
        )
        gps_ctrl.frame_timeline_loaded.connect(gps_page.set_frame_timeline)
        gps_ctrl.annotation_context_ready_changed.connect(
            gps_page.set_annotation_context_ready
        )
        gps_ctrl.design_loaded.connect(gps_page.set_experiment_design)
        gps_ctrl.section_revision_loaded.connect(gps_page.set_section_revision)
        gps_ctrl.frame_ready.connect(gps_page.set_presentation)
        gps_ctrl.playback_state_changed.connect(gps_page.set_playback_state)
        gps_ctrl.save_state_changed.connect(gps_page.set_save_state)
        gps_ctrl.save_state_changed.connect(self._mark_epoch_revision_after_gps_save)
        gps_ctrl.error_occurred.connect(gps_page.set_error)
        # The entry button on the Label Epoch page is gated on a saved V2
        # design with at least one active factor; factor management stays
        # exclusively on that page.  The gating must follow the *Epoch*
        # controller's design_loaded: the GPS controller only loads after the
        # page is entered, so gating on it would deadlock the entry button.
        epoch_ctrl.design_loaded.connect(
            lambda design: epoch_page.set_gps_entry_available(
                design is not None
                and any(factor.active for factor in getattr(design, "factors", ()))
            )
        )
        gps_ctrl.design_loaded.connect(
            lambda design: epoch_page.set_gps_entry_available(
                design is not None
                and any(factor.active for factor in getattr(design, "factors", ()))
            )
        )
        gps_ctrl.recordings_loaded.connect(gps_page.set_recordings)
        gps_page.recording_context_requested.connect(self._load_gps_epoch_recording)
        gps_page.recording_selected.connect(self._load_gps_epoch_recording)
        gps_page.analysis_source_changed.connect(self._set_analysis_source)
        gps_page.event_source_selected.connect(
            lambda recording_id, source_id, event_run_id: self._on_epoch_menu_event_source_selected(
                recording_id, source_id, event_run_id, gps=True
            )
        )
        # Keep the rail's highlighted row aligned with the loaded context.
        gps_ctrl.source_loaded.connect(
            lambda source: gps_page.select_recording(
                str(getattr(source, "recording_id", "") or "")
            )
        )
        gps_page.play_requested.connect(gps_ctrl.play)
        gps_page.pause_requested.connect(gps_ctrl.pause)
        gps_page.seek_frame_requested.connect(gps_ctrl.seek_frame)
        gps_page.seek_and_play_requested.connect(gps_ctrl.seek_and_play)
        gps_page.step_frames_requested.connect(gps_ctrl.step_frames)
        gps_page.playback_rate_changed.connect(gps_ctrl.set_speed)
        gps_page.save_section_requested.connect(gps_ctrl.save_condition_section)
        gps_page.delete_section_requested.connect(gps_ctrl.delete_condition_section)
        gps_page.finalize_sections_requested.connect(gps_ctrl.finalize_condition_sections)
        gps_page.reopen_sections_requested.connect(gps_ctrl.reopen_condition_sections)
        gps_page.statistics_navigation_requested.connect(self._navigate_to_statistics_from_epoch)
        gps_page.page_deactivated.connect(gps_ctrl.deactivate)
        # In/Out capture follows the controller (an in-flight seek/step
        # target, otherwise the presented frame), not a possibly stale paint.
        gps_page.set_frame_index_provider(lambda: gps_ctrl.capture_frame_index)
        # Warn on the GPS card when both Epoch pages show the same recording
        # through different analysis sources (their sections are separate).
        gps_ctrl.source_loaded.connect(lambda _source: self._sync_gps_peer_source_notice())
        epoch_ctrl.source_loaded.connect(lambda _source: self._sync_gps_peer_source_notice())

        def _gps_basemap_root_provider() -> str:
            return getattr(self.app_preferences.general, "gps_basemap_root", "")

        gps_page.set_basemap_root_provider(_gps_basemap_root_provider)

        aoi_page.recording_selected.connect(self._load_aoi_recording)

        def _prepare_page6_mapping_inputs() -> None:
            aoi_ctrl.prepare_weighted_fixation_mapping_v3(
                aoi_ids=aoi_page.mapping_aoi_ids(aoi_ctrl.active_recording_id or None),
                config=aoi_page.mapping_v3_settings(),
            )

        aoi_page.recording_selected.connect(
            lambda _recording_id: QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        )
        aoi_ctrl.aois_loaded.connect(
            lambda _aois: QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        )
        if aoi_ctrl.active_recording_id:
            QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        aoi_page.define_tracking_anchor_requested.connect(
            self._open_tracking_anchor_editor
        )
        aoi_page.track_full_video_btn.clicked.connect(lambda: workspace.switch_sub_page(5))
        aoi_page.open_tracking_button.clicked.connect(lambda: workspace.switch_sub_page(5))

        def _start_aoi_fixation_attribution() -> None:
            dispatch_page6_aoi_mapping(
                aoi_ctrl,
                aoi_page,
                batch_controller=self.recording_batch_controller,
            )

        aoi_page.matching_requested.connect(_start_aoi_fixation_attribution)
        # Event Detection still owns the visible event selector for review and
        # overlay context.  Mapping itself is source-pinned by AOI Library
        # definitions and does not consume that manual selection.
        page.event_overlay_requested.connect(aoi_page.set_event_run_context)
        page.run_selected.connect(
            lambda project_id, recording_id, event_run_id: aoi_page.set_event_run_context(
                project_id,
                recording_id,
                (
                    NATIVE_EVENT_RUN_ID
                    if getattr(page, "_visual_event_run_id", None) == NATIVE_EVENT_RUN_ID
                    else event_run_id
                ),
            )
        )
        aoi_page.play_requested.connect(aoi_frame_ctrl.play)
        aoi_page.pause_requested.connect(aoi_frame_ctrl.pause)
        aoi_page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        aoi_page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        aoi_page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)
        page.scene_recording_selected.connect(self._load_event_scene_recording)
        page.play_requested.connect(self._play_event_playback)
        page.pause_requested.connect(self._pause_event_playback)
        page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)
        aoi_page.new_frame_aoi_requested.connect(self._begin_new_aoi)
        aoi_page.sam_point_requested.connect(aoi_ctrl.add_positive_point)
        aoi_page.undo_point_requested.connect(aoi_ctrl.undo_last_point)
        aoi_page.clear_points_requested.connect(aoi_ctrl.clear_points)
        aoi_page.save_aoi_requested.connect(self._save_aoi_candidate)
        aoi_page.semantic_save_requested.connect(aoi_ctrl.save_semantic_aoi)
        aoi_page.tracking_anchor_requested.connect(
            lambda aoi_id, frame_idx, mask_rle: aoi_ctrl.set_anchor(
                aoi_id,
                frame_idx,
                mask_rle,
                analysis_source_id=aoi_page.analysis_source_id_for_recording(
                    aoi_frame_ctrl.current_recording_id
                ),
            )
        )
        aoi_page.aoi_selected.connect(
            lambda aoi_id: aoi_ctrl.load_resolution(
                aoi_id,
                aoi_frame_ctrl.current_recording_id,
                aoi_page.analysis_source_id_for_recording(
                    aoi_frame_ctrl.current_recording_id
                ),
            )
        )
        aoi_ctrl.resolution_changed.connect(aoi_page.set_resolution)
        aoi_page.edit_group_requested.connect(self._begin_aoi_group_reference)
        aoi_page.edit_scope_requested.connect(self._edit_aoi_scope)
        aoi_page.create_override_requested.connect(self._begin_aoi_override)
        aoi_page.create_group_requested.connect(self._create_aoi_group)
        aoi_page.delete_aoi_requested.connect(self._confirm_delete_aoi)
        tracking_ctrl.capabilities_loaded.connect(run_page.set_tracker_capabilities)
        tracking_ctrl.tracking_started.connect(run_page.set_tracking_started)
        tracking_ctrl.progress_changed.connect(run_page.set_tracking_progress)
        tracking_ctrl.batch_finished.connect(run_page.set_tracking_finished)
        tracking_ctrl.batch_finished.connect(self._on_mapping_batch_finished)
        tracking_ctrl.tracking_cancelled.connect(run_page.set_tracking_cancelled)
        tracking_ctrl.preflight_loaded.connect(run_page.set_preflight_result)
        tracking_ctrl.error_occurred.connect(run_page.set_tracking_error)
        run_page.preflight_requested.connect(self._run_monitor_preflight)
        run_page.scope_changed.connect(self._run_monitor_preflight)
        run_page.start_requested.connect(self._start_tracking_from_run_monitor)
        run_page.aoi_definition_requested.connect(
            self._open_aoi_definition_from_run_monitor
        )
        run_page.review_requested.connect(self._open_mapping_review)
        run_page.cancel_requested.connect(self.task_runner.cancel)
        run_page.mapping_cancel_requested.connect(tracking_ctrl.cancel_tracking)
        tracking_ctrl.load_capabilities()

        self.project_context.context_changed.connect(self._refresh_analysis_context)




    def _open_review_for_run(self, project_id: str, recording_id: str, event_run_id: str) -> None:
        """Navigate to Review carrying the selected event run context."""
        context = self.project_context.current_context
        if context is None or context.project_id != project_id or context.recording_id != recording_id:
            return
        self.review_workspace.set_review_context(project_id, recording_id, event_run_id)
        source_id = self._page_analysis_source_id(
            self.analysis_workspace.aoi_review_page,
            recording_id,
        )
        if not str(source_id).startswith("sync:"):
            self.review_controller.load_gaze_batch_async(
                project_id, recording_id, offset=0, limit=5000
            )
            self.review_controller.load_events_async(project_id, recording_id, event_run_id)
        self.review_controller.load_mapping_runs(
            project_id,
            recording_id,
            source_id,
        )
        self.router.navigate(PrimaryRoute.REVIEW)

    def _on_mapping_batch_finished(self, result: object) -> None:
        """Bridge a completed AOI batch into the Review subject queue."""
        context = self.project_context.current_context
        runs = (
            tuple(result.get("runs", ()))
            if isinstance(result, dict)
            else tuple(getattr(result, "runs", ()))
        )
        if context is None or not context.project_id:
            self._mapping_review_context = None
            self.analysis_workspace.run_monitor_page.set_review_available(False)
            return

        identities: list[tuple[str, str]] = []
        seen_recordings: set[str] = set()
        for run in runs:
            if isinstance(run, dict):
                recording_id = str(run.get("recording_id") or "")
                run_id = str(run.get("run_id") or "")
            else:
                recording_id = str(getattr(run, "recording_id", "") or "")
                run_id = str(getattr(run, "run_id", "") or "")
            if recording_id and run_id and recording_id not in seen_recordings:
                identities.append((recording_id, run_id))
                seen_recordings.add(recording_id)

        if not identities:
            self._mapping_review_context = None
            self.analysis_workspace.run_monitor_page.set_review_available(False)
            return

        batch_id = str(
            result.get("batch_id", "")
            if isinstance(result, dict)
            else getattr(result, "batch_id", "")
        )
        self._mapping_review_context = (
            context.project_id,
            batch_id,
            tuple(identities),
        )
        self.review_workspace.set_mapping_batch_context(
            context.project_id,
            batch_id,
            runs,
        )
        self.analysis_workspace.run_monitor_page.set_review_available(True)

    def _open_mapping_review(self, *, navigate: bool = True) -> None:
        """Open the first completed recording in the mapping Review batch."""
        context = self._mapping_review_context
        if context is None or not context[2]:
            return
        project_id, _batch_id, identities = context
        recording_id, run_id = identities[0]
        self._begin_recording_load_measurement(
            "review",
            project_id,
            recording_id,
            source_id=self._page_analysis_source_id(
                self.analysis_workspace.aoi_review_page, recording_id
            ),
        )
        self.review_workspace.set_mapping_recording_context(
            project_id,
            recording_id,
        )
        self.review_workspace.set_preferred_mapping_run(run_id)
        self.aoi_frame_controller.load_recording(project_id, recording_id)
        self.review_controller.load_mapping_runs(
            project_id,
            recording_id,
            self._page_analysis_source_id(
                self.analysis_workspace.aoi_review_page,
                recording_id,
            ),
        )
        if navigate:
            self.router.navigate(PrimaryRoute.REVIEW)

    def _on_mapping_review_subject_changed(self, subject_id: str) -> None:
        """Load the mapping run belonging to the newly selected subject."""
        context = self._mapping_review_context
        if context is None:
            return
        project_id, _batch_id, identities = context
        mapping_runs = dict(identities)
        run_id = mapping_runs.get(str(subject_id))
        if run_id is None:
            return
        self.review_workspace.set_mapping_recording_context(
            project_id,
            str(subject_id),
        )
        self.review_workspace.set_preferred_mapping_run(run_id)
        self._begin_recording_load_measurement(
            "review",
            project_id,
            str(subject_id),
            source_id=self._page_analysis_source_id(
                self.analysis_workspace.aoi_review_page, str(subject_id)
            ),
        )
        self.aoi_frame_controller.load_recording(project_id, str(subject_id))
        self.review_controller.load_mapping_runs(
            project_id,
            str(subject_id),
            self._page_analysis_source_id(
                self.analysis_workspace.aoi_review_page,
                str(subject_id),
            ),
        )

    def _on_mapping_review_route_changed(self, _old_route: str, new_route: str) -> None:
        """Support entering Review manually after a mapping batch completes."""
        if new_route != PrimaryRoute.ANALYSIS.value:
            self.epoch_labeling_controller.deactivate()
        if (
            new_route == PrimaryRoute.REVIEW.value
            and self._mapping_review_context is not None
            and self.review_workspace.review_context_ids is None
        ):
            self._open_mapping_review(navigate=False)
        if new_route == PrimaryRoute.REVIEW.value:
            self.aoi_frame_controller.replay_current_snapshot()

    def _load_selected_review_mapping_run(self, mapping_run_id: str) -> None:
        context = self.review_workspace.review_context_ids
        if context is None:
            return
        project_id, recording_id, _event_run_id = context
        self.review_controller.load_review_context(project_id, recording_id, mapping_run_id)

    def _load_selected_review_version(self, version_id: str) -> None:
        context = self.review_workspace.review_context_ids
        if context is None or not self.review_workspace.mapping_run_combo.currentText():
            return
        project_id, recording_id, _event_run_id = context
        self.review_controller.load_review_context(
            project_id,
            recording_id,
            self.review_workspace.mapping_run_combo.currentText(),
            version_id=version_id,
        )

    def _load_initial_review_frame_overlay(self, context) -> None:
        """Refresh the current frame using the selected version after context load."""
        if self.aoi_frame_controller.current_recording_id != context.recording_id:
            return
        self._load_review_frame_overlay_for_version(
            context.selected_version.version_id,
            self.aoi_frame_controller.current_frame_index,
        )

    def _load_review_frame_overlay(self, presentation) -> None:
        if self.router.current_route is not PrimaryRoute.REVIEW:
            return
        context = self.review_workspace.review_context_view
        if context is None:
            return
        version_id = self.review_workspace.display_version_id or context.selected_version.version_id
        self._load_review_frame_overlay_for_version(version_id, presentation.frame.frame_index)

    def _load_review_frame_overlay_for_version(self, version_id: str, frame_index: int) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.load_mapping_frame_masks(
            project_id,
            recording_id,
            version_id,
            frame_index,
        )

    def _load_selected_review_comparison(self, version_id: str) -> None:
        self._load_review_frame_overlay_for_version(
            version_id,
            self.aoi_frame_controller.current_frame_index,
        )

    def _decide_current_review_issue(self, status: str) -> None:
        context = self.review_workspace.review_context_ids
        issue = self.review_workspace.current_issue
        if context is None or issue is None:
            return
        project_id, recording_id, _event_run_id = context
        self.review_controller.update_issue(project_id, recording_id, issue.issue_id, status)

    def _create_selected_review_revision(self, draft: dict) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.create_correction_request(
            project_id,
            recording_id,
            draft,
        )

    def _approve_selected_review_version(self, version_id: str) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.approve_version(project_id, recording_id, version_id)

    def _create_selected_review_issue(self, draft: dict) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.create_manual_issue(
            project_id,
            recording_id,
            draft["review_session_id"],
            draft["start_frame"],
            draft["end_frame"],
            draft.get("aoi_id"),
            draft.get("note"),
        )

    def _preview_selected_review_mask(self, request: dict) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.preview_mask(project_id, recording_id, request)

    def _accept_selected_review_mask(self, seed) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.accept_mask(project_id, recording_id, seed)

    def _reload_review_after_correction(self, request) -> None:
        context_ids = self.review_workspace.review_context_ids
        if context_ids is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.load_review_context(
            project_id,
            recording_id,
            request.mapping_run_id,
            version_id=request.base_version_id,
        )

    def _reload_review_context(self) -> None:
        context_ids = self.review_workspace.review_context_ids
        context = self.review_workspace.review_context_view
        if context_ids is None or context is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.load_review_context(
            project_id,
            recording_id,
            context.mapping_run_id,
            version_id=context.selected_version.version_id,
        )

    def _run_selected_review_revisions(self) -> None:
        context_ids = self.review_workspace.review_context_ids
        context = self.review_workspace.review_context_view
        if context_ids is None or context is None or not self.review_workspace.pending_correction_ids:
            return
        branch = next(
            (
                item
                for item in context.branches
                if item.branch_id
                == (
                    context.selected_branch.branch_id
                    if context.selected_branch is not None
                    else ""
                )
            ),
            None,
        )
        branch = branch or next(
            (
                item
                for item in context.branches
                if item.name == context.selected_version.branch_name
            ),
            None,
        )
        if branch is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.run_revisions(
            project_id,
            recording_id,
            branch.branch_id,
            context.selected_version.version_id,
            self.review_workspace.pending_correction_ids,
        )

    def _reload_review_after_recompute(self, result) -> None:
        context_ids = self.review_workspace.review_context_ids
        context = self.review_workspace.review_context_view
        if context_ids is None or context is None:
            return
        project_id, recording_id, _event_run_id = context_ids
        self.review_controller.load_review_context(
            project_id,
            recording_id,
            context.selected_version.mapping_run_id,
            version_id=result.child_version_id,
        )

    def _refresh_analysis_context(self, context) -> None:
        workspace = self.analysis_workspace
        self._analysis_context_generation += 1
        context_generation = self._analysis_context_generation
        self._sync_sources_refresh_seq += 1
        self._sync_sources_inflight_key = None
        self._sync_sources_last_signature = None
        # A new analysis context supersedes every source overlay worker from
        # the previous project/recording snapshot.  The worker itself is not
        # forcibly cancelled, but its callbacks must fail the generation gate
        # and the next loader call must be allowed to create one fresh pair.
        self._analysis_source_overlay_generation += 1
        self._analysis_source_overlay_active_key = None
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_inflight = None
        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        catalog_project_id = (
            str(context.project_id) if getattr(context, "project_id", None) else None
        )
        if catalog_project_id != self._aoi_event_catalog_project_id:
            self._aoi_event_catalog_project_id = catalog_project_id
            workspace.aoi_page.clear_event_run_catalog()
            workspace.aoi_review_page.clear_event_run_catalog()
            workspace.epoch_labeling_page.clear_event_run_catalog()
            workspace.gps_epoch_page.clear_event_run_catalog()
            self._epoch_menu_event_preferences = {}
            self._epoch_revision_refresh_scopes.clear()
        if context is None:
            # A held heavy snapshot belongs to the project being left.
            self._deferred_heavy_snapshot = None
            # Invalidate project-scoped views and stop streams before the
            # next project can be selected. No backend loaders should run for
            # an empty project context.
            workspace.aoi_page.set_mapping_availability_state(
                MappingAvailabilityState.NO_MAPPING
            )
            workspace.aoi_review_page.set_mapping_availability_state(
                MappingAvailabilityState.NO_MAPPING
            )
            workspace.aoi_page.set_library_asset_root(None)
            workspace.aoi_review_page.set_current_recording(None)
            workspace.event_detection_page.reset_task_view()
            workspace.event_detection_page.set_context(None, data_ready=False)
            workspace.event_detection_page.set_project_context(None, None)
            workspace.event_detection_page.set_detectors([])
            workspace.event_detection_page.set_event_runs([])
            workspace.run_monitor_page.set_recordings(())
            self.aoi_controller.clear_context()
            self.sync_preview_controller.pause()
            self.sync_preview_controller.pause_external()
            self.aoi_frame_controller.pause()
            self.epoch_labeling_controller.pause()
            return
        # Recording choices and persisted mapping provenance are loaded by
        # separate workers.  Mark both AOI surfaces LOADING before the fast
        # recording callback can be clicked; an empty registry at this point
        # is not evidence that mapping was never run.
        workspace.aoi_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        workspace.aoi_review_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        asset_root = None
        if context.project_id:
            try:
                asset_root = self.engine.store.project_path(context.project_id)
            except HeadGazeError:
                # Some controller/page tests use a lightweight placeholder
                # project id. Missing preview assets must never prevent the
                # analysis workspace from refreshing its real data views.
                asset_root = None
        workspace.aoi_page.set_library_asset_root(asset_root)
        workspace.aoi_review_page.set_library_asset_root(asset_root)
        workspace.aoi_review_page.set_current_recording(context.recording_id)
        workspace.event_detection_page.reset_task_view()
        workspace.event_detection_page.set_context(
            context.recording_id,
            data_ready=context.recording_id is not None,
        )
        workspace.event_detection_page.set_project_context(
            context.project_id, context.recording_id
        )
        workspace.run_monitor_page.set_context(context)
        workspace.update_step_states(self.analysis_controller.step_states)

        # Stop the old stream immediately.  FFmpeg process reaping is
        # asynchronous, so changing project/recording no longer waits on the
        # previous raw-video pipe.
        self.sync_preview_controller.pause()
        self.sync_preview_controller.pause_external()
        self.aoi_frame_controller.pause()
        self.epoch_labeling_controller.pause()
        self.aoi_controller.set_context(
            context.project_id,
            context.recording_id,
        )
        if context.recording_id is None:
            workspace.event_detection_page.set_detectors([])
            workspace.event_detection_page.set_event_runs([])
            self.sync_preview_controller.set_recording_choices(
                context.project_id, (), None
            )
            self.aoi_frame_controller.set_recording_choices(
                context.project_id, (), None
            )
            self.epoch_labeling_controller.set_recording_choices(
                context.project_id, (), None
            )
            return

        project_id = context.project_id
        recording_id = context.recording_id
        event_port = self.event_port
        sync_port = self.sync_preview_port
        review_port = self.review_port

        # Recording metadata is independent of mapping provenance, gaze
        # batches, and detector metadata.  Publish this small payload as soon
        # as it is available so Event can paint its left browser and begin the
        # existing scene-video decode without waiting for the heavier snapshot
        # below.  The full snapshot still owns eligibility and event results.
        def _read_epoch_recording_choices():
            return tuple(sync_port.list_recording_choices(project_id))

        def _epoch_recording_choices_loaded(_task_id: str, choices) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return
            self._analysis_recording_choices = tuple(choices)
            workspace.event_detection_page.set_recording_choices(
                self._analysis_recording_choices, recording_id
            )
            self.aoi_frame_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            self.sync_preview_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            # Event-page playback artifacts and the native QA summary are
            # parquet-level reads (gaze, events) whose open-time preheat
            # collided with the summary read and froze the GUI thread for
            # seconds; they now load on the Event page's first entry per
            # (project, recording) via ``_ensure_event_page_artifacts``.
            scope = self._project_ready_scope
            if scope is not None and self._analysis_recording_choices:
                scope.hold("epoch_initial")
            self.epoch_labeling_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            if scope is not None and self._analysis_recording_choices:
                self._project_ready_epoch_generation = self.epoch_labeling_controller._generation

        self.task_runner.submit(
            _read_epoch_recording_choices,
            task_id=f"epoch_recording_choices_{uuid4().hex}",
            on_succeeded=_epoch_recording_choices_loaded,
            on_failed=self._on_background_refresh_failed,
        )

        # Fast catalog tier: detectors and the event-run directory are small
        # manifest reads.  Delivering them ahead of the heavier snapshot lets
        # the Event/AOI selectors populate without waiting for gaze, mapping
        # provenance and analysis-source discovery to finish.
        def _read_catalog():
            errors: list[tuple[str, Exception]] = []

            def catalog_read(label, fn, default):
                try:
                    return fn()
                except Exception as error:
                    errors.append((label, error))
                    return default

            return {
                "detectors": catalog_read(
                    "detectors",
                    lambda: event_port.list_detectors(
                        project_id=project_id,
                        recording_id=recording_id,
                    ),
                    [],
                ),
                "event_runs": catalog_read(
                    "event_runs",
                    lambda: event_port.list_event_runs(project_id, recording_id),
                    [],
                ),
                "errors": errors,
            }

        def _catalog_loaded(_task_id: str, catalog) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return
            for label, error in catalog["errors"]:
                user_error = error if isinstance(error, UserError) else UserError(
                    code=f"{label.upper()}_LOAD_FAILED",
                    title="Analysis data load failed",
                    message=str(error),
                    retryable=True,
                )
                self.analysis_controller.error_occurred.emit(user_error)
            self._publish_event_catalog(
                project_id,
                recording_id,
                catalog["detectors"],
                catalog["event_runs"],
            )

        self.task_runner.submit(
            _read_catalog,
            task_id=f"analysis_catalog_{uuid4().hex}",
            on_succeeded=_catalog_loaded,
            on_failed=self._on_background_refresh_failed,
        )

        def _read_snapshot():
            errors = []

            def read_or_default(label, fn, default):
                try:
                    return fn()
                except Exception as error:
                    errors.append((label, error))
                    return default

            recording_choices = tuple(
                read_or_default(
                    "recording_choices",
                    lambda: tuple(sync_port.list_recording_choices(project_id)),
                    (),
                )
            )
            analysis_sources = tuple(
                read_or_default(
                    "analysis_sources",
                    lambda: tuple(self.analysis_source_port.list_sources(project_id)),
                    (),
                )
            )
            analysis_sources_by_recording: dict[str, list[object]] = {}
            selected_source_by_recording: dict[str, str] = {}
            for source in analysis_sources:
                source_recording_id = str(getattr(source, "recording_id", "") or "")
                if source_recording_id:
                    analysis_sources_by_recording.setdefault(
                        source_recording_id, []
                    ).append(source)
                    if bool(getattr(source, "selected", False)):
                        selected_source_by_recording[source_recording_id] = str(
                            getattr(source, "source_id", "") or "original_scene"
                        )
            mapping_runs_by_recording = {}
            mapping_runs_load_failures = []
            list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
            if callable(list_mapping_runs):
                for choice in recording_choices:
                    recording_id_value = str(getattr(choice, "recording_id", "") or "")
                    if not recording_id_value:
                        continue
                    try:
                        source_id = selected_source_by_recording.get(
                            recording_id_value,
                            "original_scene",
                        )
                        runs = tuple(
                            list_mapping_runs(
                                project_id,
                                recording_id_value,
                                source_id,
                            )
                        )
                        if not runs:
                            try:
                                unscoped = tuple(
                                    list_mapping_runs(project_id, recording_id_value, None)
                                )
                                if unscoped:
                                    runs = unscoped
                            except Exception:
                                pass
                        mapping_runs_by_recording[recording_id_value] = runs
                    except TypeError as error:
                        source_id = selected_source_by_recording.get(
                            recording_id_value,
                            "original_scene",
                        )
                        if (
                            source_id != "original_scene"
                            or (
                                "analysis_source_id" not in str(error)
                                and "positional" not in str(error)
                            )
                        ):
                            errors.append(("mapping_runs", error))
                            mapping_runs_load_failures.append(recording_id_value)
                            continue
                        try:
                            mapping_runs_by_recording[recording_id_value] = tuple(
                                list_mapping_runs(project_id, recording_id_value)
                            )
                        except Exception as retry_error:
                            errors.append(("mapping_runs", retry_error))
                            mapping_runs_load_failures.append(recording_id_value)
                    except Exception as error:
                        # Mapping provenance is optional decoration for the
                        # AOI recording list; a metadata read failure must not
                        # block the rest of the analysis context.
                        log_event(
                            "analysis.mapping_runs_load_skipped",
                            "Mapping run metadata unavailable for recording",
                            level="WARNING",
                            project_id=project_id,
                            recording_id=recording_id_value,
                            error=error,
                        )
                        mapping_runs_load_failures.append(recording_id_value)

            # The choice flags are computed by the same strict scene-path and
            # external-resolver probes that get_video_pair uses, but as pure
            # file-existence checks that never run ffprobe or a full-file
            # hash.  Deriving the flag from the already-loaded choices keeps
            # first analysis open off the per-recording video descriptor;
            # full descriptors are only built when an external preview is
            # actually opened (active recording first).
            external_videos_by_recording: dict[str, bool] = {
                str(getattr(choice, "recording_id", "") or ""): bool(
                    getattr(choice, "video_available", False)
                    and getattr(choice, "has_external_video", False)
                )
                for choice in recording_choices
                if str(getattr(choice, "recording_id", "") or "")
            }

            return {
                # Detectors and event runs moved to the fast catalog task
                # (``_read_catalog``) so the selectors paint before this
                # heavier batch returns.
                "recording_choices": recording_choices,
                "analysis_sources_by_recording": analysis_sources_by_recording,
                "mapped_source_ids_by_recording": self._mapped_source_ids_by_recording(
                    project_id, analysis_sources_by_recording
                ),
                "external_videos_by_recording": external_videos_by_recording,
                "mapping_runs_by_recording": mapping_runs_by_recording,
                "mapping_runs_load_failures": tuple(mapping_runs_load_failures),
                "gaze_samples": read_or_default(
                    "gaze_samples",
                    lambda: review_port.get_gaze_batch(
                        project_id,
                        recording_id,
                        0,
                        5000,
                    ),
                    [],
                ),
                "eligibility": read_or_default(
                    "eligibility",
                    lambda: event_port.get_recordings_eligibility(project_id),
                    [],
                ),
                "errors": errors,
            }

        def _snapshot_loaded(_task_id: str, snapshot) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return

            for label, error in snapshot["errors"]:
                user_error = error if isinstance(error, UserError) else UserError(
                    code=f"{label.upper()}_LOAD_FAILED",
                    title="Analysis data load failed",
                    message=str(error),
                    retryable=True,
                )
                self.analysis_controller.error_occurred.emit(user_error)

            # Detectors and the event-run catalog are delivered by the fast
            # catalog task (``_catalog_loaded``); this batch owns the heavier
            # context payloads below.
            self.analysis_controller.eligibility_loaded.emit(
                list(snapshot["eligibility"])
            )
            self.review_controller.gaze_batch_loaded.emit(
                list(snapshot["gaze_samples"])
            )

            choices = tuple(snapshot["recording_choices"])
            previous_choices = tuple(self._analysis_recording_choices)
            self._analysis_recording_choices = choices
            if not (
                previous_choices == choices
                and getattr(self.sync_preview_controller, "_active_project_id", None)
                == project_id
                and getattr(self.sync_preview_controller, "_active_recording_id", None)
                == recording_id
            ):
                self.sync_preview_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
            # The fast recording-choice task normally already owns this
            # selection and has started the decoder.  Avoid invalidating that
            # in-flight first-frame request when the slower metadata snapshot
            # finishes; retain the original path as a fallback if it raced or
            # failed.
            if not (
                previous_choices == choices
                and self.aoi_frame_controller.current_recording_id == recording_id
            ):
                self.aoi_frame_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
            analysis_sources_by_recording = dict(
                snapshot.get("analysis_sources_by_recording", {})
            )
            external_videos_by_recording = dict(
                snapshot.get("external_videos_by_recording", {})
            )
            project_context = self.project_context.current_context
            project_name = (
                getattr(project_context, "name", "") if project_context else ""
            )
            if hasattr(self.analysis_workspace.aoi_page, "set_project_context"):
                self.analysis_workspace.aoi_page.set_project_context(
                    project_id, project_name
                )
            if hasattr(
                self.analysis_workspace.aoi_page, "set_external_videos_by_recording"
            ):
                self.analysis_workspace.aoi_page.set_external_videos_by_recording(
                    external_videos_by_recording
                )
            self.analysis_workspace.aoi_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.aoi_review_page.set_mapped_source_ids_by_recording(
                snapshot.get("mapped_source_ids_by_recording", {})
            )
            self.analysis_workspace.aoi_review_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.epoch_labeling_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.gps_epoch_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.run_monitor_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            if hasattr(self.analysis_workspace.event_detection_page, "set_analysis_sources_by_recording"):
                self.analysis_workspace.event_detection_page.set_analysis_sources_by_recording(
                    analysis_sources_by_recording
                )
            self._load_analysis_source_overlay(project_id, recording_id)
            mapping_runs_by_recording = dict(snapshot["mapping_runs_by_recording"])
            # A transient read failure must not turn a previously discovered
            # completed mapping into an unavailable Review row.  Keep the
            # last known value for failed recordings while still replacing
            # successful/empty reads from the current project snapshot.
            for failed_recording_id in snapshot.get("mapping_runs_load_failures", ()):
                for page in (
                    self.analysis_workspace.aoi_page,
                    self.analysis_workspace.aoi_review_page,
                ):
                    previous_runs = page.mapping_runs_for_recording(
                        failed_recording_id
                    )
                    if previous_runs:
                        mapping_runs_by_recording[failed_recording_id] = previous_runs
                        break
            self.analysis_workspace.aoi_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            self.analysis_workspace.aoi_review_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            if (
                choices
                and snapshot.get("mapping_runs_load_failures")
                and not mapping_runs_by_recording
            ):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                self.analysis_workspace.aoi_review_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
            self.analysis_workspace.sync_preview_page.set_external_videos_by_recording(
                snapshot.get("external_videos_by_recording", {})
            )
            self.analysis_workspace.sync_preview_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            self.epoch_labeling_controller.set_mapping_run_ids(
                self.analysis_workspace.aoi_review_page.mapping_runs_for_recording(
                    recording_id
                )
            )
            # ``set_recording_choices`` selects the active video row, but it
            # deliberately does not emit the user-only ``recording_selected``
            # signal.  Without this initialization path the first Review
            # screen can show the mapped recording and its video while the
            # fixation index is still empty, which makes the AOI lane and the
            # operation card look like there is no mapping.  Reuse the normal
            # Review loader; it detects an already-loaded video and does not
            # reload the decoder or trigger the Define dirty guard.
            review_page = self.analysis_workspace.aoi_review_page
            if (
                self._review_page_is_visible()
                and recording_id
                and review_page.review_recording_available(recording_id)
            ):
                self._load_aoi_review_recording(recording_id)
                self._load_aoi_review_frame_data()
            log_event(
                "analysis.mapping_runs_loaded",
                "AOI mapping availability loaded for analysis recordings",
                level="INFO",
                project_id=project_id,
                recording_id=recording_id,
                recording_count=len(choices),
                mapped_recording_count=sum(
                    bool(run_ids) for run_ids in mapping_runs_by_recording.values()
                ),
                failed_recording_count=len(
                    snapshot.get("mapping_runs_load_failures", ())
                ),
            )
            self.review_controller.load_events_async(
                project_id,
                recording_id,
                NATIVE_EVENT_RUN_ID,
            )
            # The Epoch browser normally received the choices from the fast
            # task above.  Retain this fallback for a failed/racing fast task
            # without resetting the page and restarting its source load.
            if tuple(self._analysis_recording_choices) != choices:
                scope = self._project_ready_scope
                if scope is not None and choices:
                    scope.hold("epoch_initial")
                self.epoch_labeling_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
                if scope is not None and choices:
                    self._project_ready_epoch_generation = self.epoch_labeling_controller._generation

        def _snapshot_failed(_task_id: str, error) -> None:
            if context_generation != self._analysis_context_generation:
                return
            user_error = error if isinstance(error, UserError) else UserError(
                code="ANALYSIS_CONTEXT_LOAD_FAILED",
                title="Analysis context load failed",
                message=str(error),
                retryable=True,
            )
            self.analysis_controller.error_occurred.emit(user_error)

        task_id = f"analysis_context_{uuid4().hex}"
        self._analysis_context_task_id = task_id

        def _submit_heavy_snapshot() -> None:
            self.task_runner.submit(
                _read_snapshot,
                task_id=task_id,
                on_succeeded=_snapshot_loaded,
                on_failed=_snapshot_failed,
            )

        if self._pending_project_open_id is not None:
            # During the staged open the summary read (the home-ready
            # boundary) is already saturating the GIL; submitting the heavy
            # context tier in parallel froze the GUI thread for seconds
            # exactly when the user starts switching pages.  Hold it until
            # the summary lands (or the fallback timer fires); recording
            # switches outside an open are unaffected.
            scope = self._project_ready_scope
            if scope is not None:
                scope.hold("analysis_snapshot_deferred")
                def submit_scoped_snapshot() -> None:
                    try:
                        scope.run(_submit_heavy_snapshot)
                    finally:
                        scope.release("analysis_snapshot_deferred")
                self._deferred_heavy_snapshot = submit_scoped_snapshot
            else:
                self._deferred_heavy_snapshot = _submit_heavy_snapshot
            # Summary readiness explicitly submits this tier; no timer races
            # work into the interaction window after project completion.
        else:
            _submit_heavy_snapshot()

    def _flush_deferred_heavy_snapshot(self) -> None:
        """Submit the held heavy snapshot tier exactly once."""
        pending = self._deferred_heavy_snapshot
        self._deferred_heavy_snapshot = None
        if pending is not None:
            pending()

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
            self.aoi_tracking_controller,
            self.sync_preview_controller,
            self.aoi_frame_controller,
            self.epoch_labeling_controller,
        ):
            shutdown = getattr(controller, "shutdown", None)
            if callable(shutdown):
                shutdown()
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

    def _reload_event_runs(self, preferred_run_id: str | None = None) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.load_event_runs(
                context.project_id,
                context.recording_id,
                preferred_run_id=preferred_run_id,
            )

    def _publish_event_catalog(
        self,
        project_id: str,
        recording_id: str,
        detectors,
        event_runs,
    ) -> None:
        """Deliver the fast event-catalog tier: detectors + run directory."""
        controller = self.analysis_controller
        controller.detectors_updated.emit(list(detectors))
        if event_runs:
            controller.set_step_state("event_detection", StepState.COMPLETED)
        controller.runs_updated.emit(list(event_runs), "")
        # Identity-scoped seeding so the AOI/Review per-recording catalogs are
        # populated by the same read (Phase 1 recovery contract).
        controller.analysis_event_runs_updated.emit(
            project_id, recording_id, list(event_runs), ""
        )

    def _apply_event_run_catalog_to_aoi_pages(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str | None = None,
    ) -> None:
        """Deliver an identified catalog to both AOI surfaces.

        The controller signal already carries the query identity; this gate
        adds the project boundary so a result from a closed or switched-away
        project can never reach the current pages.
        """
        context = self.project_context.current_context
        if context is None or str(context.project_id) != str(project_id):
            return
        workspace = self.analysis_workspace
        for page in (workspace.aoi_page, workspace.aoi_review_page, workspace.epoch_labeling_page, workspace.gps_epoch_page):
            page.set_event_run_options_for_recording(
                project_id, recording_id, runs, preferred_run_id
            )

    def _on_analysis_event_runs_updated(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str,
    ) -> None:
        self._apply_event_run_catalog_to_aoi_pages(
            project_id,
            recording_id,
            runs,
            str(preferred_run_id or "").strip() or None,
        )

    def _on_analysis_event_runs_failed(
        self,
        project_id: str,
        recording_id: str,
        error,
    ) -> None:
        context = self.project_context.current_context
        if context is None or str(context.project_id) != str(project_id):
            return
        workspace = self.analysis_workspace
        for page in (workspace.aoi_page, workspace.aoi_review_page, workspace.epoch_labeling_page, workspace.gps_epoch_page):
            page.set_event_run_catalog_error(project_id, recording_id, error)

    def _on_visual_event_runs_updated_for_aoi_catalog(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str,
    ) -> None:
        """Detection/batch completion refresh: update the matching catalogs.

        The preferred run id in this stream belongs to the Event page's
        player; AOI keeps its own remembered selection rule, so the catalog
        is applied without a preference.
        """
        del preferred_run_id
        self._apply_event_run_catalog_to_aoi_pages(
            project_id,
            recording_id,
            runs,
            None,
        )

    def _on_aoi_mapping_completed(self, result: object) -> None:
        """Propagate completed mapping runs to Review and Epoch pages."""
        self.__dict__.get("_published_review_target_cache", {}).clear()
        aoi_page = self.analysis_workspace.aoi_page
        review_page = self.analysis_workspace.aoi_review_page
        aoi_page.set_fixation_attribution_result(result)

        run_id = str(getattr(result, "run_id", "") or "").strip()
        recording_id = str(
            getattr(result, "recording_id", "")
            or ""
        ).strip()
        source_id = str(
            getattr(result, "analysis_source_id", "")
            or aoi_page.analysis_source_id_for_recording(recording_id)
            or "original_scene"
        ).strip() or "original_scene"

        if recording_id and run_id:
            context = self.project_context.current_context
            if context is not None:
                try:
                    self.engine.mapping_version_service.ensure_original_version(
                        context.project_id,
                        recording_id,
                        run_id,
                        source="legacy_mapping",
                        analysis_source_id=source_id,
                    )
                except Exception:
                    pass
            existing_runs = aoi_page.mapping_runs_for_recording(recording_id)
            combined_runs = (*[r for r in existing_runs if r != run_id], run_id)
            aoi_page.set_mapping_runs(recording_id, combined_runs)
            review_page.set_mapping_runs(recording_id, combined_runs)
            if hasattr(review_page, "set_mapped_source_ids_by_recording"):
                # A finished run makes its source reviewable straight away.
                mapped = dict(getattr(review_page, "_mapped_source_ids_by_recording", {}))
                mapped[recording_id] = frozenset(
                    set(mapped.get(recording_id, ())) | {source_id}
                )
                review_page.set_mapped_source_ids_by_recording(mapped)
            if hasattr(review_page, "_selected_source_by_recording"):
                review_page._selected_source_by_recording[recording_id] = source_id
            if hasattr(self.epoch_labeling_controller, "set_mapping_run_ids"):
                self.epoch_labeling_controller.set_mapping_run_ids(combined_runs)

        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        self._refresh_aoi_review_mapping_availability()

    def _on_aoi_page_event_source_selected(
        self,
        recording_id: str,
        source_kind: str,
        event_run_id: str,
    ) -> None:
        """Load the swim-lane events for the AOI page's selected (source × run).

        A concrete local run (or the device-native sentinel) loads through
        the review controller with that explicit run id; a source-level
        external selection is intentionally ignored here because the
        immutable Sync overlay owns the lanes in that mode.
        """
        context = self.project_context.current_context
        if context is None:
            return
        recording_id = str(recording_id or "").strip()
        run_id = str(event_run_id or "").strip()
        if not recording_id:
            return
        if not run_id or run_id.startswith("sync:"):
            # Source-level external event pin: overlay authority, no
            # review-events load.
            return
        self.review_controller.load_events_async(
            context.project_id,
            recording_id,
            NATIVE_EVENT_RUN_ID if run_id == NATIVE_EVENT_RUN_ID else run_id,
        )

    def _forward_review_events_to_aoi_page(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        events,
    ) -> None:
        """Apply review events to AOI Page6 lanes only when they still match.

        The page records the (recording × run) pair it currently expects; a
        response from a foreign run or recording — e.g. a late Page5 load —
        is dropped here so it can never overwrite the operator's selection.
        Page7/Epoch keep their own unfiltered ``events_loaded`` consumers.
        """
        del project_id  # the page scopes its expectation per recording
        page = self.analysis_workspace.aoi_page
        expected = page.expected_events_context()
        if expected is None:
            return
        if str(recording_id or "") != expected[0] or str(event_run_id or "") != expected[1]:
            return
        page.set_events(events)

    def _save_preprocessing_draft(self, config) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.save_preprocessing_config(
                context.project_id,
                context.recording_id,
                config,
            )

    def _load_preprocessing_draft(self) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.load_preprocessing_config(
                context.project_id,
                context.recording_id,
            )

    def _start_pipeline(self, command) -> None:
        context = self.project_context.current_context
        project_id = getattr(command, "project_id", "") or (context.project_id if context else "")
        if not project_id:
            return
        from dataclasses import replace
        full_command = replace(command, project_id=project_id) if command.project_id != project_id else command
        self.analysis_controller.start_scoped_pipeline(full_command)


def _format_batch_errors(summary: BatchImportSummaryView) -> str:
    """Format per-item batch import failures for the finished dialog."""
    lines: list[str] = []
    for result in summary.results:
        if result.state == TaskState.FAILED and result.error is not None:
            err = result.error
            retry = " (can retry)" if err.retryable else ""
            action = (
                f"；处理建议：{err.suggested_action}"
                if err.suggested_action
                else ""
            )
            lines.append(
                f"• {result.group_name}: {err.title} — {err.message}{action}{retry}"
            )
    return "\n".join(lines)
