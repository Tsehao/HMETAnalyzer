"""Primary Main Window of HMET Analyzer."""

from __future__ import annotations

import time

from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.application_icon import application_icon
from hmet_analyzer.app.bootstrap import ApplicationBootstrap
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.workspace_activity_bar import WorkspaceActivityBar
from hmet_analyzer.application.dto.current_results_export import (
    CurrentResultExportContext,
    CurrentResultKind,
)
from hmet_analyzer.infrastructure.v01.cancellation_adapter import V01CancellationBridge
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.infrastructure.logging.qt import install_ui_action_audit
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from hmet_analyzer.app.shell import (
    MainWindowShellAdapter,
    ShellController,
    ShellView,
)
from hmet_analyzer.app.shell.guide_controller import GuideController
from hmet_analyzer.infrastructure.qsettings_onboarding_store import QSettingsOnboardingStore
from hmet_analyzer.app.run_progress_text import (
    RemainingTimeEstimator,
    parse_progress,
    progress_summary,
)
from hmet_analyzer.app.shell.shell_controller import (
    AUTO_COLLAPSE_BELOW_WIDTH,
    activity_task_rows,
    register_page_motion,
)
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP


# Gate names + operator guidance for V3 Mapping preflight failures, keyed by
# the backend error code families emitted by ``weighted_service_v3``:
# - Event 输入门控: SOURCE_NOT_FOUND/SOURCE_SCHEMA_UNSUPPORTED for the pinned
#   event run (fixations.csv / labeled parquet missing) or an empty scope.
# - Source 视频门控: SOURCE_NOT_FOUND/SOURCE_NOT_READABLE on the analysis
#   source or its video.
# - AOI Reference 门控: SOURCE_NOT_FOUND/INVALID_ARGUMENT/SOURCE_NOT_READABLE
#   raised from AOI reference resolution/snapshot.
# - CUDA 门控: FIXATION_ATTRIBUTION_UNAVAILABLE from the device preflight.
_AOI_MAPPING_GATE_DEFAULT_GUIDANCE: dict[str, str] = {
    "resources": QT_TRANSLATE_NOOP("MainWindow", "Make sure the recording's vendor/local events, video and AOI reference files exist; vendor events do not need an IVT recompute first."),
    "event": QT_TRANSLATE_NOOP("MainWindow", "Run event detection for this recording on the Events page, or select a finished result as the event source"),
    "source": QT_TRANSLATE_NOOP("MainWindow", "Check that the recording's video is readable, or republish the matching result on the Sync page"),
    "aoi_reference": QT_TRANSLATE_NOOP("MainWindow", "Create a visual reference for the selected AOI in the AOI library and save an anchor"),
    "cuda": QT_TRANSLATE_NOOP("MainWindow", "Check the GPU/CUDA environment, or adjust the decoding and inference device in Settings"),
}
_AOI_MAPPING_GATE_LABELS: dict[str, str] = {
    "resources": QT_TRANSLATE_NOOP("MainWindow", "Resource gate"),
    "event": QT_TRANSLATE_NOOP("MainWindow", "Event input gate"),
    "source": QT_TRANSLATE_NOOP("MainWindow", "Source video gate"),
    "aoi_reference": QT_TRANSLATE_NOOP("MainWindow", "AOI reference gate"),
    "cuda": QT_TRANSLATE_NOOP("MainWindow", "CUDA gate"),
}



def _aoi_mapping_error_text(error: object, name: str) -> str:
    value = getattr(error, name, "")
    value = getattr(value, "value", value)
    return str(value or "").strip()


def aoi_mapping_preflight_gate(error: object) -> tuple[str, str]:
    """Resolve the blocking gate name and its operator guidance.

    Returns ``(gate_label, guidance)``.  ``guidance`` prefers the backend's
    ``suggested_action`` verbatim and falls back to the gate's default
    Chinese remediation; unknown codes map to a generic gate line.
    """
    code = _aoi_mapping_error_text(error, "code").upper()
    message = _aoi_mapping_error_text(error, "message")
    lowered_message = message.casefold()
    suggested = _aoi_mapping_error_text(error, "suggested_action")

    def gate(key: str) -> tuple[str, str]:
        # Module tables are QT_TRANSLATE_NOOP-marked under this context.
        ctx = "MainWindow"
        default = _AOI_MAPPING_GATE_DEFAULT_GUIDANCE.get(key, "")
        guidance = suggested or (QCoreApplication.translate(ctx, default) if default else "")
        label = _AOI_MAPPING_GATE_LABELS.get(key)
        return (QCoreApplication.translate(ctx, label) if label else key), guidance

    # The light readiness gate names the specific missing resource first so
    # its message (e.g. "缺少参考掩膜文件") never falls into the keyword
    # heuristics below.
    if code == "AOI_MAPPING_RESOURCES_MISSING":
        return gate("resources")
    if code == "FIXATION_ATTRIBUTION_UNAVAILABLE" or "cuda" in lowered_message:
        return gate("cuda")
    mentions_aoi = "aoi" in lowered_message or "reference" in lowered_message
    mentions_event = (
        "event" in lowered_message
        or "fixation" in lowered_message
        or "gaze artifacts" in lowered_message
    )
    if mentions_aoi:
        return gate("aoi_reference")
    if mentions_event:
        return gate("event")
    if code == "SOURCE_NOT_READABLE":
        return gate("source")
    if code == "SOURCE_SCHEMA_UNSUPPORTED":
        return gate("event")
    if code == "SOURCE_NOT_FOUND":
        # Not AOI/reference and not event-flavoured: the analysis source or
        # its video failed to resolve.
        return gate("source")
    if code == "INVALID_ARGUMENT":
        return gate("aoi_reference") if mentions_aoi else (QCoreApplication.translate("MainWindow", "V3 input gate"), suggested)
    return QCoreApplication.translate("MainWindow", "V3 input gate"), suggested


def format_aoi_mapping_preflight_failure(error: object) -> str:
    """Format a structured preflight failure for the shared bottom row.

    The returned text is published as the task details (visible through the
    footer tooltip and the expandable details pane) and always contains the
    blocking gate, the reason, the machine code, and a concrete remediation.
    """
    gate_label, guidance = aoi_mapping_preflight_gate(error)
    title = _aoi_mapping_error_text(error, "title")
    message = _aoi_mapping_error_text(error, "message")
    code = _aoi_mapping_error_text(error, "code")
    lines = [QCoreApplication.translate("MainWindow", "Blocking gate: {gate_label}").format(gate_label=gate_label)]
    reason = " · ".join(part for part in (title, message) if part)
    if reason:
        lines.append(QCoreApplication.translate("MainWindow", "Reason: {reason}").format(reason=reason))
    if code:
        lines.append(QCoreApplication.translate("MainWindow", "Issue code: {code}").format(code=code))
    lines.append(QCoreApplication.translate("MainWindow", "Suggested action: {value}").format(value=guidance or QCoreApplication.translate("MainWindow", "Check the V3 mapping inputs and check again.")))
    return "\n".join(lines)



_ROUTE_LABELS = {
    "welcome": QT_TRANSLATE_NOOP("MainWindow", "Welcome"),
    "project": QT_TRANSLATE_NOOP("MainWindow", "Project"),
    "analysis": QT_TRANSLATE_NOOP("MainWindow", "Analysis"),
    "results": QT_TRANSLATE_NOOP("MainWindow", "Results"),
    "settings": QT_TRANSLATE_NOOP("MainWindow", "Settings"),
}


def _route_label(route: object) -> str:
    """Translated name of a primary route (shown in task-centre rows)."""
    key = str(getattr(route, "value", route) or "")
    source = _ROUTE_LABELS.get(key)
    return QCoreApplication.translate("MainWindow", source) if source else key.capitalize()


def _workspace_prefix() -> str:
    return QCoreApplication.translate("MainWindow", "Workspace")


class MainWindow(QMainWindow):
    """Main window: hosts the QML shell (sidebar, top bar) around the page stack."""

    reserved_action_requested = Signal(str, object)

    def __init__(
        self,
        bootstrap: ApplicationBootstrap | None = None,
        *,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> None:
        t_win_start = perf_counter()
        super().__init__()
        self.setWindowTitle("HMET")
        self.setWindowIcon(application_icon())
        self.setMinimumSize(1024, 720)

        self.bootstrap = bootstrap or ApplicationBootstrap()
        # Real startup progress sink (wired to the splash screen by main.py).
        self._startup_progress_callback = progress_callback
        self.router = self.bootstrap.router
        self.state = self.bootstrap.state
        self._tracking_active = False
        self._aoi_mapping_task_id: str | None = None
        self._aoi_mapping_recording_id: str | None = None
        self._aoi_mapping_recording_label: str | None = None
        self._aoi_mapping_last_progress = 0
        self._aoi_mapping_preflight_task_id = "aoi_mapping_preflight"
        self._aoi_mapping_input_details = ""
        self._review_batch_footer_task_id: str | None = None
        self._sync_alignment_task_id: str | None = None
        self._sync_gaze_transfer_task_id: str | None = None
        self._sync_dataset_save_task_id: str | None = None
        # ProgressView is posted from worker callbacks and can reach this
        # window after the matching terminal signal. Keep a small tombstone
        # window so late snapshots cannot turn a completed task back to
        # "running".
        self._sync_terminal_task_ids: dict[str, None] = {}
        self._project_open_pending = False
        self._project_open_overlay = None
        self._close_coordinated = False
        self._current_results_export_cancellation = None
        self._current_results_export_progress_dialog = None
        # Many page/controller signals ask for an export-state refresh; inspect()
        # reads run artifacts, so coalesce bursts into one check.
        self._export_state_timer = QTimer(self)
        self._export_state_timer.setSingleShot(True)
        self._export_state_timer.setInterval(120)
        self._export_state_timer.timeout.connect(self._refresh_current_results_export_state)
        self._on_welcome_chrome: bool | None = None

        self.setup_ui()
        self._report_startup_progress(0.85, QCoreApplication.translate("MainWindow", "Creating the main window"))
        # MainWindow is the only reliable resize source for pages without
        # their own responsive metrics. This no-op request marks the shared
        # app resize state and schedules the common trailing repaint without
        # changing shell or page geometry.
        self._resize_activity_scheduler = ResizeUpdateScheduler(
            self,
            lambda: None,
            skip_when_hidden=False,
        )
        self.setup_connections()
        self._report_startup_progress(0.95, QCoreApplication.translate("MainWindow", "Connecting page signals"))
        self._ui_action_audit = install_ui_action_audit(self)
        self._apply_initial_window_geometry()

        self._set_welcome_chrome_visible(False)

        main_window_init_ms = round((perf_counter() - t_win_start) * 1000.0, 2)
        self.startup_timings_ms: dict[str, float] = dict(
            getattr(self.bootstrap, "startup_timings_ms", {})
        )
        self.startup_timings_ms["main_window_init_ms"] = main_window_init_ms
        log_event(
            "ui.main_window_initialized",
            "Main window initialized",
            level="INFO",
            width=self.width(),
            height=self.height(),
            startup_timings_ms=self.startup_timings_ms,
        )

    def _report_startup_progress(self, fraction: float, text: str) -> None:
        """Forward a completed real startup stage to the splash callback."""
        if self._startup_progress_callback is not None:
            self._startup_progress_callback(float(fraction), text)

    def _apply_initial_window_geometry(self) -> None:
        """Fit the runtime window inside the active screen's taskbar-safe area.

        Qt widget sizes are device-independent pixels, and ``availableGeometry``
        already reports the logical work area, so no extra DPI division happens
        here. The 1400×900 DIP caps keep the startup frame comfortably inside
        the desktop while small screens still shrink below those limits.
        """

        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(1400, 900)
            return

        available = screen.availableGeometry()
        width = min(1400, max(1, int(available.width() * 0.92)))
        height = min(900, max(1, int(available.height() * 0.90)))

        # Keep the established minimums where the screen can accommodate
        # them, while allowing the shell to shrink on shorter work areas.
        self.setMinimumSize(min(1024, width), min(720, height))
        self.resize(width, height)
        self.move(
            available.x() + (available.width() - width) // 2,
            available.y() + (available.height() - height) // 2,
        )

    def setup_ui(self) -> None:
        central_widget = QWidget()
        central_widget.setObjectName("appCentralWidget")
        self.setCentralWidget(central_widget)

        # Page stack area between the QML top bar and the window bottom.
        self.workspace_container = QWidget()
        self.workspace_container.setObjectName("workspaceContainer")
        self.workspace_layout = QHBoxLayout(self.workspace_container)
        self.workspace_layout.setContentsMargins(0, 0, 0, 0)
        self.workspace_layout.setSpacing(0)
        self.bootstrap.stack.setObjectName("primaryWorkspaceStack")
        self.workspace_layout.addWidget(self.bootstrap.stack, stretch=1)

        # Hidden status bar: its messages are forwarded to the QML shell as
        # notices.  The activity bar is the hidden task model behind the
        # top-bar task centre and the Run Monitor page.
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.setSizeGripEnabled(False)
        self.status_bar.hide()
        self.workspace_activity_bar = WorkspaceActivityBar()
        self.workspace_activity_bar.setParent(central_widget)
        self.workspace_activity_bar.hide()
        self.global_task_indicator = self.workspace_activity_bar

        self._qml_shell_shortcuts: list[QShortcut] = []
        self.qml_shell_controller = ShellController(
            adapter=MainWindowShellAdapter(self),
            bootstrap=self.bootstrap,
            activity_bar=self.workspace_activity_bar,
            include_welcome=True,
            parent=self,
        )
        self.qml_shell_controller.set_download_queue(getattr(self.bootstrap, "download_queue", None))
        # A4 page enter motion: pages know their sidebar order; on for the real window only.
        register_page_motion(self.bootstrap)
        from hmet_analyzer.app.qml import page_motion

        page_motion.set_enabled(True)
        settings_vm = getattr(self.bootstrap, "settings_vm", None)
        if settings_vm is not None:
            settings_vm.downloadLaunchRequested.connect(self.qml_shell_controller.launchDownloads)
            self.qml_shell_controller.set_network_hint_source(settings_vm)
        # The ask bubble sees the current page and project and runs its actions through the shell.
        ai_assist = getattr(self.bootstrap, "ai_assist", None)
        if ai_assist is not None:
            from hmet_analyzer.app.controllers.assistant_actions import AssistantActionBridge

            self._assistant_actions = AssistantActionBridge(self.qml_shell_controller, self.bootstrap)
            ai_assist.ask_vm.set_context_provider(self._assistant_actions.context)
            ai_assist.ask_vm.set_action_executor(self._assistant_actions.execute)
        # Page onboarding tours; "don't show again" is kept per page in QSettings.
        self.guide_controller = GuideController(
            store=QSettingsOnboardingStore(QSettings("HMET", "HMET Analyzer")),
            parent=self,
        )
        self.qml_shell_view = ShellView(
            self.qml_shell_controller, central_widget, guide=self.guide_controller
        )
        self.guide_controller.toursEnabledChanged.connect(self._on_tours_enabled_changed)
        self.qml_shell_controller.alertActionRequested.connect(self._on_shell_alert_action)
        # Guard hint "Go to …" buttons switch pages through the shell.
        from hmet_analyzer.app.viewmodels._navigation import page_navigator

        page_navigator().requested.connect(self.qml_shell_controller.activate)
        # Run Monitor lists every running task (AOI mapping, Sync, SAM2 ...),
        # from the same activity bar as the top-bar task centre.
        bar = self.workspace_activity_bar
        for task_signal in (bar.task_started, bar.task_updated, bar.task_finished, bar.task_removed):
            task_signal.connect(self._push_run_monitor_tasks)
        self._push_run_monitor_tasks()

        shell_root_layout = QHBoxLayout(central_widget)
        shell_root_layout.setContentsMargins(0, 0, 0, 0)
        shell_root_layout.setSpacing(0)
        shell_root_layout.addWidget(self.qml_shell_view.sidebar)
        right_column = QVBoxLayout()
        right_column.setContentsMargins(0, 0, 0, 0)
        right_column.setSpacing(0)
        right_column.addWidget(self.qml_shell_view.top_bar)
        right_column.addWidget(self.workspace_container, stretch=1)
        shell_root_layout.addLayout(right_column, stretch=1)

        self.status_bar.messageChanged.connect(self._forward_status_message_to_shell)
        self._install_qml_shell_shortcuts()
        self.bootstrap.analysis_workspace.aoi_page.set_inline_mapping_progress_visible(False)

    def _forward_status_message_to_shell(self, message: str) -> None:
        if self.qml_shell_controller is None:
            return
        text = str(message or "").strip()
        if text:
            self.qml_shell_controller.notify("info", text)

    def _install_qml_shell_shortcuts(self) -> None:
        if self.qml_shell_controller is None:
            return
        for index, key in enumerate(self.qml_shell_controller.leaf_keys()[:9], start=1):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(
                lambda k=key: self.qml_shell_controller.activate(k)
            )
            self._qml_shell_shortcuts.append(shortcut)
        collapse_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        collapse_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        collapse_shortcut.activated.connect(self.qml_shell_controller.toggleCollapsed)
        self._qml_shell_shortcuts.append(collapse_shortcut)
        # F1 replays the current page's tour, ignoring "don't show again".
        guide_shortcut = QShortcut(QKeySequence("F1"), self)
        guide_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        guide_shortcut.activated.connect(
            lambda: self.guide_controller.start(self.qml_shell_controller.currentKey)
        )
        self._qml_shell_shortcuts.append(guide_shortcut)

    def setup_connections(self) -> None:
        # Router route_changed -> UI updates
        self.router.route_changed.connect(self._on_route_changed)
        self.router.route_blocked.connect(self._on_route_blocked)

        # State project_changed -> Top Nav label
        self.state.project_changed.connect(self._on_active_project_changed)

        # Welcome page buttons
        self.bootstrap.welcome_page.create_requested.connect(
            self._show_create_project
        )
        self.bootstrap.welcome_page.open_requested.connect(
            self._open_existing_project
        )
        if hasattr(self.bootstrap.welcome_page, "settings_requested"):
            self.bootstrap.welcome_page.settings_requested.connect(
                lambda: self._request_primary_route(PrimaryRoute.SETTINGS)
            )
        self.bootstrap.project_workspace.enter_analysis_requested.connect(
            lambda: self.router.navigate(PrimaryRoute.ANALYSIS)
        )
        selection_page = self.bootstrap.project_workspace.project_selection_page
        selection_page.settings_requested.connect(
            lambda: self.router.navigate(PrimaryRoute.SETTINGS)
        )
        selection_page.route_requested.connect(self._request_primary_route)
        selection_page.open_other_project_requested.connect(
            self.bootstrap.welcome_page._on_open_clicked
        )
        # Same existing create-project flow as the Welcome entry; the origin
        # only decides where the form's Back/Cancel returns to.
        selection_page.create_project_requested.connect(
            lambda: self._show_create_project(return_to_selection=True)
        )
        self.bootstrap.project_workspace.stack.currentChanged.connect(
            self._on_project_workspace_subpage_changed
        )
        self.bootstrap.project_controller.task_state_changed.connect(
            self._on_project_task_state
        )
        self.bootstrap.project_controller.error_occurred.connect(
            lambda error: self.status_bar.showMessage(
                f"{error.title}: {error.message}"
            )
        )
        project_deleted_signal = getattr(
            self.bootstrap.project_controller, "project_deleted", None
        )
        if project_deleted_signal is not None:
            project_deleted_signal.connect(self._on_project_deleted)
        self.bootstrap.project_controller.project_open_failed.connect(
            self._on_welcome_project_open_failed
        )
        # Staged open-flow progress (resolve → prepare → snapshot → home).
        # Listeners run on the GUI thread; the loading card shows the real
        # completed/total stage count driven by each stage's own completion.
        self.bootstrap.add_project_open_listener(self._on_project_open_stage)
        self.bootstrap.analysis_controller.task_state_changed.connect(
            self._on_project_task_state
        )
        self.bootstrap.analysis_controller.error_occurred.connect(
            lambda error: self.status_bar.showMessage(
                f"{error.title}: {error.message}"
            )
        )
        self.bootstrap.create_project_controller.state_changed.connect(
            self._set_footer_state
        )
        self.bootstrap.project_controller.progress_changed.connect(self._show_progress)
        self.bootstrap.analysis_controller.progress_changed.connect(self._show_progress)
        self.bootstrap.sync_preview_controller.progress_changed.connect(
            self._on_sync_progress_changed
        )
        self.bootstrap.sync_preview_controller.alignment_started.connect(
            self._on_sync_alignment_started
        )
        self.bootstrap.sync_preview_controller.alignment_finished.connect(
            self._on_sync_alignment_finished
        )
        self.bootstrap.sync_preview_controller.alignment_batch_finished.connect(
            self._on_sync_alignment_batch_finished
        )
        self.bootstrap.sync_preview_controller.alignment_cancelled.connect(
            self._on_sync_alignment_cancelled
        )
        self.bootstrap.sync_preview_controller.alignment_error.connect(
            self._on_sync_alignment_error
        )
        self.bootstrap.sync_preview_controller.gaze_transfer_started.connect(
            self._on_sync_gaze_transfer_started
        )
        self.bootstrap.sync_preview_controller.gaze_transfer_finished.connect(
            self._on_sync_gaze_transfer_finished
        )
        self.bootstrap.sync_preview_controller.gaze_transfer_cancelled.connect(
            self._on_sync_gaze_transfer_cancelled
        )
        self.bootstrap.sync_preview_controller.gaze_transfer_error.connect(
            self._on_sync_gaze_transfer_error
        )
        self.bootstrap.sync_preview_controller.action_dataset_save_progress.connect(
            self._on_sync_dataset_save_progress
        )
        self.bootstrap.sync_preview_controller.action_dataset_saved.connect(
            self._on_sync_dataset_saved
        )
        self.bootstrap.sync_preview_controller.action_dataset_save_error.connect(
            self._on_sync_dataset_save_error
        )
        self.bootstrap.aoi_tracking_controller.progress_changed.connect(self._show_progress)
        self.bootstrap.statistics_controller.dataset_progress.connect(
            lambda _task_id, view: self._show_progress(view)
        )
        self.bootstrap.statistics_controller.calculation_progress.connect(
            lambda _task_id, view: self._show_progress(view)
        )
        self.bootstrap.statistics_controller.export_progress.connect(
            lambda _task_id, view: self._show_progress(view)
        )
        self.bootstrap.create_project_controller.progress_changed.connect(
            self._show_create_project_progress
        )
        self.bootstrap.aoi_controller.sam_progress_changed.connect(
            self._show_sam_progress
        )
        self.bootstrap.aoi_controller.fixation_attribution_preflight_started.connect(
            self._on_aoi_mapping_preflight_started
        )
        self.bootstrap.aoi_controller.fixation_attribution_preflight_completed.connect(
            self._on_aoi_mapping_preflight_completed
        )
        self.bootstrap.aoi_controller.fixation_attribution_preflight_failed.connect(
            self._on_aoi_mapping_preflight_failed
        )
        self.bootstrap.aoi_controller.fixation_attribution_started.connect(
            self._on_aoi_mapping_started
        )
        self.bootstrap.aoi_controller.fixation_attribution_progress_changed.connect(
            self._on_aoi_mapping_progress
        )
        self.bootstrap.aoi_controller.fixation_attribution_completed.connect(
            self._on_aoi_mapping_finished
        )
        self.bootstrap.aoi_controller.fixation_attribution_failed.connect(
            self._on_aoi_mapping_error
        )
        self.bootstrap.aoi_controller.fixation_attribution_cancelled.connect(
            self._on_aoi_mapping_cancelled
        )
        # Batch runs report failures only through the batch signals; the
        # shared row would otherwise stay "running" forever on a failed item.
        self.bootstrap.aoi_controller.fixation_attribution_batch_item_completed.connect(
            self._on_aoi_mapping_batch_item
        )
        self.bootstrap.aoi_controller.fixation_attribution_batch_finished.connect(
            self._on_aoi_mapping_batch_finished
        )
        self.bootstrap.aoi_tracking_controller.tracking_started.connect(
            self._on_tracking_started
        )
        self.bootstrap.aoi_tracking_controller.batch_finished.connect(
            self._on_tracking_finished
        )
        self.bootstrap.aoi_tracking_controller.tracking_cancelled.connect(
            self._on_tracking_cancelled
        )
        self.bootstrap.aoi_tracking_controller.error_occurred.connect(
            self._on_tracking_error
        )
        self.bootstrap.review_controller.review_batch_created.connect(
            self._on_review_batch_created_for_footer
        )
        self.bootstrap.review_controller.review_batch_progress.connect(
            self._on_review_batch_progress_for_footer
        )
        self.bootstrap.review_controller.review_batch_finished.connect(
            self._on_review_batch_finished_for_footer
        )
        self.bootstrap.review_controller.review_batch_cancelled.connect(
            self._on_review_batch_cancelled_for_footer
        )
        self.bootstrap.review_controller.error_occurred.connect(
            self._on_review_batch_error_for_footer
        )
        self.bootstrap.create_project_controller.batch_completed.connect(
            lambda _project, _summary: self._finish_backend_task("idle")
        )
        self.bootstrap.create_project_controller.batch_cancelled.connect(
            lambda _operation_id: self._finish_backend_task("idle")
        )
        self.bootstrap.statistics_controller.dataset_materialized.connect(
            lambda _result: self._finish_backend_task("idle")
        )
        self.bootstrap.statistics_controller.result_bundle_ready.connect(
            lambda _result: self._finish_backend_task("idle")
        )
        self.bootstrap.statistics_controller.group_result_ready.connect(
            lambda _result: self._finish_backend_task("idle")
        )
        self.bootstrap.statistics_controller.export_finished.connect(
            lambda _result: self._finish_backend_task("idle")
        )
        self.bootstrap.statistics_controller.error_occurred.connect(
            lambda _error: self._finish_backend_task("error")
        )
        self.bootstrap.aoi_controller.state_changed.connect(self._on_aoi_state)
        photo_model = self.bootstrap.photo_model_controller
        photo_model.operation_started.connect(self._on_photo_model_started)
        photo_model.progress_changed.connect(self._on_photo_model_progress)
        photo_model.operation_finished.connect(self._on_photo_model_finished)
        photo_model.operation_failed.connect(self._on_photo_model_failed)
        photo_model.operation_cancelled.connect(self._on_photo_model_cancelled)
        photo_model.busy_changed.connect(self._on_photo_model_busy)
        # Add Photo AOI owns a complete dialog flow; the reserved reference
        # upload action below remains only for the hidden legacy workspace.
        self.bootstrap.analysis_workspace.aoi_page.new_photo_aoi_requested.connect(
            self._open_photo_aoi_dialog
        )
        self.bootstrap.create_project_controller.error_occurred.connect(
            lambda message: self.status_bar.showMessage(message)
        )
        self.bootstrap.language_manager.language_changed.connect(self._apply_language)
        self._apply_language(self.bootstrap.language_manager.language)
        self._connect_reserved_actions()
        self._connect_current_results_export()

    def _current_results_export_context(self) -> CurrentResultExportContext | None:
        """Capture the active page's immutable result identity for export."""
        project_id = str(self.state.active_project_id or "").strip()
        workspace = self.bootstrap.analysis_workspace
        index = workspace.stack.currentIndex()
        if not project_id:
            return None

        if index == AnalysisPage.EVENTS:
            page = workspace.event_detection_page
            recording_id = str(
                page._visual_recording_id or page._current_recording_id or ""
            ).strip()
            result_id = str(page._visual_event_run_id or "").strip()
            run = next(
                (
                    item for item in page._visual_event_runs(recording_id)
                    if str(getattr(item, "event_run_id", "")) == result_id
                ),
                None,
            )
            if run is None:
                return CurrentResultExportContext(
                    CurrentResultKind.EVENT, project_id, recording_id
                )
            source_mode = getattr(run, "source_mode", "")
            source_mode = getattr(source_mode, "value", source_mode)
            algorithm_id = str(getattr(run, "algorithm_id", "") or "")
            if str(source_mode).casefold() == "device_native":
                algorithm_id = "device_native"
            event_status = str(getattr(run, "status", "") or "")
            analysis_state = self.bootstrap.analysis_controller.step_states.get(
                "event_detection"
            )
            if str(getattr(analysis_state, "value", analysis_state) or "").casefold() == "running":
                event_status = "running"
            return CurrentResultExportContext(
                CurrentResultKind.EVENT,
                project_id,
                recording_id,
                result_id=result_id,
                result_algorithm_id=algorithm_id,
                status=event_status,
            )

        if index == AnalysisPage.SYNC:
            controller = self.bootstrap.sync_preview_controller
            recording_id = self._sync_export_recording_id()
            transfer = controller._current_gaze_transfer
            if transfer is None or str(getattr(transfer, "recording_id", "") or "") != recording_id:
                # Export follows the recording selected in the left list, so
                # read its latest completed sync run from disk instead of
                # relying on whatever the player last loaded.
                transfer = None
                getter = getattr(getattr(controller, "_port", None), "get_gaze_transfer", None)
                if callable(getter) and recording_id:
                    try:
                        transfer = getter(project_id, recording_id)
                    except Exception:
                        transfer = None
            if transfer is None:
                return CurrentResultExportContext(
                    CurrentResultKind.SYNC,
                    project_id,
                    recording_id,
                )
            sync_running = bool(
                str(controller._active_recording_id or "") == recording_id
                and (
                    controller._gaze_transfer_handle is not None
                    or controller._alignment_handle is not None
                    or controller._gaze_transfer_task_id
                    or controller._alignment_task_id
                )
            )
            return CurrentResultExportContext(
                CurrentResultKind.SYNC,
                project_id,
                str(getattr(transfer, "recording_id", "") or ""),
                result_id=str(getattr(transfer, "transfer_run_id", "") or ""),
                output_dir=str(getattr(transfer, "output_dir", "") or ""),
                result_csv=str(getattr(transfer, "result_csv", "") or ""),
                status="running" if sync_running else str(getattr(transfer, "status", "") or ""),
            )

        if index == AnalysisPage.AOI_REVIEW:
            # AOI results are exported from the Mapping review page only; the
            # adapter enables it once the shown version is fully reviewed and
            # published.
            review_page = workspace.aoi_review_page
            recording_id = str(review_page._page6_current_recording_id or "").strip()
            source_id = review_page.analysis_source_id_for_recording(
                recording_id
            ) if recording_id else ""
            summary = (
                review_page.settlement_summary()
                if hasattr(review_page, "settlement_summary")
                else review_page.review_operation_panel.settlement_panel.summary
            )
            mapping_run_id = str(review_page.review_mapping_run_id or "")
            version_id = str(review_page.review_display_version_id or "")
            aoi_running = bool(
                getattr(self.bootstrap.aoi_controller, "_active_fixation_task_id", None)
            )
            return CurrentResultExportContext(
                CurrentResultKind.AOI,
                project_id,
                recording_id,
                result_id=mapping_run_id,
                analysis_source_id=source_id or "original_scene",
                result_version_id=version_id,
                status="running" if aoi_running else "",
                review_head_version_id=str(
                    getattr(summary, "head_version_id", "") or ""
                ),
                review_published_version_id=str(
                    getattr(summary, "published_version_id", "") or ""
                ),
                review_unreviewed_count=int(
                    getattr(summary, "unreviewed_fixations", -1)
                ),
                review_pending_count=int(
                    getattr(summary, "pending_draft_count", -1)
                ),
                review_staged_count=int(
                    getattr(summary, "staged_fixation_count", -1)
                ),
            )

        if index == AnalysisPage.EPOCH:
            controller = self.bootstrap.epoch_labeling_controller
            page = workspace.epoch_labeling_page
            revision = getattr(page, "_section_revision", None)
            source = controller.source
            recording_id = str(controller.current_recording_id or "").strip()
            source_id = str(
                getattr(source, "analysis_source_id", "original_scene")
                or "original_scene"
            )
            context = CurrentResultExportContext(
                CurrentResultKind.EPOCH,
                project_id,
                recording_id,
                result_id=str(controller.current_section_revision_id or ""),
                analysis_source_id=source_id,
                status=str(getattr(revision, "status", "") or ""),
                save_state=str(getattr(controller.save_state, "value", controller.save_state)),
                revision_context_ready=bool(controller.annotation_context_ready),
                draft_dirty=bool(getattr(page, "_draft_dirty", False)),
            )
            review_page = workspace.aoi_review_page
            review_recording_id = str(review_page._page6_current_recording_id or "")
            review_source_id = review_page.analysis_source_id_for_recording(
                review_recording_id
            ) if review_recording_id else ""
            summary = (
                review_page.settlement_summary()
                if hasattr(review_page, "settlement_summary")
                else review_page.review_operation_panel.settlement_panel.summary
            )
            summary_complete = bool(
                summary is not None
                and str(getattr(summary, "head_version_id", "") or "")
                == str(getattr(summary, "published_version_id", "") or "")
                and int(getattr(summary, "unreviewed_fixations", -1)) == 0
                and int(getattr(summary, "pending_draft_count", -1)) == 0
                and int(getattr(summary, "staged_fixation_count", -1)) == 0
            )
            if (
                review_recording_id == recording_id
                and review_source_id == source_id
                and summary_complete
            ):
                context = CurrentResultExportContext(
                    **{
                        **context.__dict__,
                        "aoi_mapping_run_id": str(review_page.review_mapping_run_id or ""),
                        "aoi_version_id": str(
                            getattr(summary, "published_version_id", "") or ""
                        ),
                        "aoi_analysis_source_id": review_source_id,
                        "review_head_version_id": str(
                            getattr(summary, "head_version_id", "") or ""
                        ),
                        "review_published_version_id": str(
                            getattr(summary, "published_version_id", "") or ""
                        ),
                        "review_unreviewed_count": int(
                            getattr(summary, "unreviewed_fixations", -1)
                        ),
                        "review_pending_count": int(
                            getattr(summary, "pending_draft_count", -1)
                        ),
                        "review_staged_count": int(
                            getattr(summary, "staged_fixation_count", -1)
                        ),
                    }
                )
            return context
        return None

    def _sync_export_recording_id(self) -> str:
        """Recording highlighted in the sync page's left list."""
        page = self.bootstrap.analysis_workspace.sync_preview_page
        for candidate in (
            getattr(page, "_selected_recording_id", None),
            getattr(self.bootstrap.sync_preview_controller, "_active_recording_id", None),
            self.state.active_recording_id,
        ):
            value = str(candidate or "").strip()
            if value and value != "—":
                return value
        return ""

    _EXPORT_PAGES = frozenset({
        AnalysisPage.EVENTS,
        AnalysisPage.SYNC,
        AnalysisPage.AOI_DEFINE,
        AnalysisPage.AOI_REVIEW,
        AnalysisPage.EPOCH,
    })
    _EXPORT_HINTS = {
        CurrentResultKind.EVENT: QT_TRANSLATE_NOOP(
            "MainWindow", "Export the selected event-detection run of this recording as CSV"
        ),
        CurrentResultKind.SYNC: QT_TRANSLATE_NOOP(
            "MainWindow", "Export the synced gaze of this recording as CSV"
        ),
        CurrentResultKind.AOI: QT_TRANSLATE_NOOP(
            "MainWindow", "Export the published AOI mapping of this recording as CSV"
        ),
        CurrentResultKind.EPOCH: QT_TRANSLATE_NOOP(
            "MainWindow", "Export the samples of this recording with their Epoch labels as CSV"
        ),
    }

    def _connect_current_results_export(self) -> None:
        """Top-bar export button: availability follows the analysis page state."""
        shell = self.qml_shell_controller
        shell.exportCurrentResultsRequested.connect(self._on_current_results_export_requested)
        refresh = lambda *_args: self._schedule_current_results_export_refresh()  # noqa: E731
        workspace = self.bootstrap.analysis_workspace
        sources = [
            self.state.project_changed,
            self.state.recording_changed,
            self.bootstrap.language_manager.language_changed,
            workspace.sub_page_changed,
            self.bootstrap.analysis_controller.task_state_changed,
            self.bootstrap.analysis_controller.step_states_updated,
            self.bootstrap.sync_preview_controller.gaze_transfer_state_changed,
            self.bootstrap.epoch_labeling_controller.section_revision_loaded,
            self.bootstrap.epoch_labeling_controller.save_state_changed,
            self.bootstrap.review_controller.review_session_summary_loaded,
            self.bootstrap.review_controller.review_version_history_loaded,
        ]
        for owner, names in (
            (workspace.event_detection_page, ("visual_event_run_changed",)),
            (workspace.sync_preview_page, ("subject_selected",)),
            (workspace.epoch_labeling_page, (
                "analysis_source_changed", "recording_selected", "draft_state_changed",
            )),
            (workspace.aoi_page, ("recording_selected", "analysis_source_changed")),
            (workspace.aoi_review_page, ("recording_selected", "review_version_selected")),
            (self.bootstrap.sync_preview_controller, (
                "gaze_transfer_started", "gaze_transfer_finished",
                "gaze_transfer_cancelled", "gaze_transfer_error",
                "alignment_started", "alignment_finished",
                "alignment_cancelled", "alignment_error",
            )),
            (self.bootstrap.aoi_controller, (
                "fixation_attribution_started", "fixation_attribution_completed",
                "fixation_attribution_failed", "fixation_attribution_cancelled",
            )),
        ):
            for name in names:
                signal = getattr(owner, name, None)
                if signal is not None:
                    sources.append(signal)
        for signal in sources:
            signal.connect(refresh)
        self._schedule_current_results_export_refresh()

    def _schedule_current_results_export_refresh(self) -> None:
        timer = getattr(self, "_export_state_timer", None)
        if timer is not None:
            timer.start()

    def _refresh_current_results_export_state(self) -> None:
        shell = getattr(self, "qml_shell_controller", None)
        if shell is None:
            return
        workspace = self.bootstrap.analysis_workspace
        index = workspace.stack.currentIndex()
        if self.router.current_route != PrimaryRoute.ANALYSIS or index not in self._EXPORT_PAGES:
            shell.set_export_state(visible=False, enabled=False)
            return
        if self._current_results_export_cancellation is not None:
            shell.set_export_state(
                visible=True,
                enabled=False,
                busy=True,
                hint=QCoreApplication.translate("MainWindow", "Exporting the current results…"),
            )
            return
        if index == AnalysisPage.AOI_DEFINE:
            shell.set_export_state(
                visible=True,
                enabled=False,
                hint=QCoreApplication.translate(
                    "MainWindow",
                    "AOI definition has no results to export.\n"
                    "Export from AOI Review once the mapping is reviewed and published.",
                ),
            )
            return
        availability = self._current_results_export_availability()
        if availability is not None and availability.available:
            kind = availability.snapshot.context.kind
            shell.set_export_state(
                visible=True,
                enabled=True,
                hint=QCoreApplication.translate("MainWindow", self._EXPORT_HINTS[kind]),
            )
            return
        hint = QCoreApplication.translate("MainWindow", "Nothing to export yet")
        reason = str(getattr(availability, "reason", "") or "")
        if reason:
            hint = f"{hint}\n{reason}"
        shell.set_export_state(visible=True, enabled=False, hint=hint)

    def _current_results_export_availability(self):
        service = getattr(self.bootstrap, "current_results_export_service", None)
        if service is None:
            return None
        try:
            context = self._current_results_export_context()
            return service.inspect(context) if context is not None else None
        except Exception as error:  # page state mid-reload must not break the shell
            log_event(
                "results.export_inspect_failed",
                "Current-results export availability check failed",
                level="WARNING",
                exc=error,
            )
            return None

    def _on_current_results_export_requested(self) -> None:
        service = getattr(self.bootstrap, "current_results_export_service", None)
        context = self._current_results_export_context()
        if service is None or context is None:
            self._refresh_current_results_export_state()
            return
        availability = service.inspect(context)
        snapshot = availability.snapshot
        if not availability.available or snapshot is None:
            # State changed since the button was enabled: say why, then refresh it.
            self._refresh_current_results_export_state()
            reason = str(availability.reason or "")
            if reason:
                self.qml_shell_controller.notify("error", reason)
            return
        default_path = str(Path(snapshot.file_stem + ".csv"))
        selected_path, _ = QFileDialog.getSaveFileName(
            self,
            QCoreApplication.translate("MainWindow", "Export current results"),
            default_path,
            QCoreApplication.translate("MainWindow", "CSV files (*.csv)"),
        )
        if not selected_path:
            return
        target = Path(selected_path)
        if target.suffix.casefold() != ".csv":
            target = target.with_suffix(".csv")
        overwrite_confirmed = False
        if target.exists():
            answer = QMessageBox.question(
                self,
                QCoreApplication.translate("MainWindow", "Confirm overwrite"),
                QCoreApplication.translate("MainWindow", 'The file already exists. Overwrite it?\n{target}').format(target=target),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            overwrite_confirmed = True

        cancellation = V01CancellationBridge()
        progress = QProgressDialog(
            QCoreApplication.translate("MainWindow", "Exporting the current results…"),
            QCoreApplication.translate("MainWindow", "Cancel"),
            0,
            0,
            self,
        )
        progress.setWindowTitle(QCoreApplication.translate("MainWindow", "Export current results"))
        progress.setObjectName("currentResultsExportProgressDialog")
        progress.setMinimumWidth(360)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.canceled.connect(cancellation.request_cancel)
        self._current_results_export_cancellation = cancellation
        self._current_results_export_progress_dialog = progress
        self._refresh_current_results_export_state()
        progress.show()

        def close_progress() -> None:
            dialog = self._current_results_export_progress_dialog
            if dialog is not None:
                dialog.close()
                dialog.deleteLater()
            self._current_results_export_progress_dialog = None
            self._current_results_export_cancellation = None
            self._refresh_current_results_export_state()

        def succeeded(_task_id: str, receipt: object) -> None:
            close_progress()
            QMessageBox.information(
                self,
                QCoreApplication.translate("MainWindow", "Export finished"),
                QCoreApplication.translate("MainWindow", 'Exported {receipt:,} per-sample records.\n{receipt2}').format(receipt=getattr(receipt, 'row_count', 0), receipt2=getattr(receipt, 'output_path', str(target))),
            )

        def failed(_task_id: str, error: object) -> None:
            close_progress()
            title = str(getattr(error, "title", "") or QCoreApplication.translate("MainWindow", "Export failed"))
            message = str(getattr(error, "message", "") or QCoreApplication.translate("MainWindow", "The current results cannot be exported"))
            QMessageBox.critical(self, title, message)

        def cancelled(_task_id: str) -> None:
            close_progress()
            self.status_bar.showMessage(QCoreApplication.translate("MainWindow", "Export of the current results cancelled"), 5000)

        try:
            self.bootstrap.task_runner.submit(
                lambda: service.export(
                    snapshot,
                    target,
                    overwrite_confirmed=overwrite_confirmed,
                    cancellation=cancellation,
                ),
                task_id="current_results_export",
                cancellation=cancellation,
                on_succeeded=succeeded,
                on_failed=failed,
                on_cancelled=cancelled,
            )
        except Exception as error:
            # The dialog alone leaves no trace that the export never started.
            log_event(
                "results.export_submit_failed",
                "Current-results export could not be submitted",
                level="ERROR",
                exc=error,
                target=str(target),
            )
            close_progress()
            QMessageBox.critical(self, QCoreApplication.translate("MainWindow", "Export failed"), str(error))

    def _show_create_project(self, *, return_to_selection: bool = False) -> None:
        log_event("ui.create_project_requested", "Create project surface requested", level="INFO")
        self.bootstrap.project_workspace.show_creation_form(
            return_to_selection=return_to_selection
        )
        self.router.navigate(PrimaryRoute.PROJECT)

    def _request_primary_route(self, route: PrimaryRoute) -> None:
        log_event(
            "ui.primary_route_requested",
            "Primary route requested",
            level="INFO",
            route=getattr(route, "value", str(route)),
        )
        if route == PrimaryRoute.PROJECT:
            # Project is the existing-project switcher.  Load the real V01
            # project summaries before the user sees the workspace surface;
            # the Welcome page remains the explicit create-project entry.
            self.bootstrap.show_project_selection()
            return
        if self._block_route_for_settings_draft(route):
            return
        self.router.navigate(route)

    def _block_route_for_settings_draft(self, route: PrimaryRoute) -> bool:
        """Settings draft guard: apply / discard / stay (plan step 9)."""
        if self.router.current_route is not PrimaryRoute.SETTINGS:
            return False
        controller = getattr(self.bootstrap, "settings_controller", None)
        if controller is None or not controller.dirty:
            return False
        answer = QMessageBox.question(
            self,
            QCoreApplication.translate("MainWindow", "Unsaved settings"),
            QCoreApplication.translate("MainWindow", "You have unsaved setting changes. Apply them before leaving?"),
            QMessageBox.StandardButton.Apply
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Apply:
            controller.apply()
            return False
        if answer == QMessageBox.StandardButton.Discard:
            controller.discard()
            return False
        return True

    def _on_analysis_dock_tab_selected(self, index: int) -> None:
        """Return from Statistics before selecting an Analysis sub-page.

        The left dock is shared by Analysis and Statistics.  Page9 is a
        separate primary workspace, so changing the AnalysisWorkspace child
        alone cannot make it visible while the router remains on RESULTS.
        Keep the existing direct child switching for the normal Analysis
        route and add only the missing Statistics handoff.
        """
        was_results = self.router.current_route == PrimaryRoute.RESULTS
        if was_results:
            if 0 <= index < self.bootstrap.analysis_workspace.stack.count():
                self.bootstrap.analysis_workspace.stack.setCurrentIndex(index)
            self._request_primary_route(PrimaryRoute.ANALYSIS)
            if self.router.current_route != PrimaryRoute.ANALYSIS:
                return
        self.bootstrap.analysis_workspace.switch_sub_page(index, force=was_results)

    def _apply_language(self, _language) -> None:
        """Translate shell-level controls that are outside the Bootstrap stack."""
        route_name = _route_label(self.router.current_route)
        self.workspace_activity_bar.set_workspace(
            route_name,
            prefix=_workspace_prefix(),
        )
        self.status_bar.clearMessage()

    def _connect_reserved_actions(self) -> None:
        """Expose unfinished feature buttons without pretending the backend exists."""
        analysis = self.bootstrap.analysis_workspace
        results = self.bootstrap.results_workspace
        analysis.aoi_page.vision_save_requested.connect(
            lambda payload: self._emit_reserved_action(
                "analysis.visual.save_config", payload
            )
        )
        # The photo entry point has its own dialog now; this reserved action
        # stays wired only for the hidden legacy reference workspace buttons.
        analysis.aoi_page.reference_upload_requested.connect(
            lambda: self._emit_reserved_action(
                "analysis.aoi.add_reference", None
            )
        )
        analysis.aoi_review_page.reference_upload_requested.connect(
            lambda: self._emit_reserved_action(
                "analysis.aoi.add_reference", None
            )
        )
        analysis.aoi_page.new_aoi_requested.connect(
            lambda: self._emit_reserved_action("analysis.aoi.new_draft", None)
        )
        analysis.run_monitor_page.refresh_requested.connect(
            lambda: self._emit_reserved_action("analysis.run_monitor.refresh", None)
        )
        analysis.run_monitor_page.history_requested.connect(
            lambda: self._emit_reserved_action("analysis.run.history", None)
        )
        results.draft_started.connect(
            lambda: self._emit_reserved_action("results.conditions.create_draft", None)
        )

    def _emit_reserved_action(self, action_id: str, payload: object) -> None:
        self.reserved_action_requested.emit(action_id, payload)
        self.status_bar.showMessage(
            QCoreApplication.translate("MainWindow", "Placeholder: {action_id} (not connected to the backend yet)").format(action_id=action_id), 5000
        )

    def _on_tours_enabled_changed(self) -> None:
        """Tours back on (or reset): the Photo AOI dialog shows its tours again too."""
        if self.guide_controller.toursEnabled:
            from hmet_analyzer.app.pages.analysis.aoi_photo_dialog import reset_photo_tours_shown

            reset_photo_tours_shown()

    def _open_photo_aoi_dialog(self) -> None:
        """Open a controller-backed photo editor for the active project context."""
        from hmet_analyzer.app.pages.analysis.aoi_photo_dialog import AoiPhotoDialog

        aoi_page = self.bootstrap.analysis_workspace.aoi_page
        photo_context = aoi_page.photo_dialog_context()
        recordings = photo_context["recordings"]
        current_recording_id = photo_context["recording_id"]
        project_context = self.bootstrap.project_context.current_context
        if project_context is None:
            QMessageBox.warning(
                self,
                QCoreApplication.translate("MainWindow", "Photo AOI"),
                QCoreApplication.translate("MainWindow", "Open an existing project before editing a photo AOI."),
            )
            return
        recording_id = str(
            current_recording_id or project_context.recording_id or ""
        ).strip()
        if not recording_id:
            QMessageBox.warning(
                self,
                QCoreApplication.translate("MainWindow", "Photo AOI"),
                QCoreApplication.translate("MainWindow", "Select the current recording before editing a photo AOI."),
            )
            return
        project_path = self.bootstrap.project_folder(project_context.project_id)
        if project_path is None or not project_path.is_dir():
            QMessageBox.warning(
                self,
                QCoreApplication.translate("MainWindow", "Photo AOI"),
                QCoreApplication.translate("MainWindow", "Cannot resolve the project's actual folder; the photo draft was not started."),
            )
            return
        available_recording_ids = tuple(
            dict.fromkeys(
                str(recording.get("recording_id", "")).strip()
                for recording in recordings
                if str(recording.get("recording_id", "")).strip()
            )
        )
        dialog = AoiPhotoDialog(
            recordings, recording_id, self, used_colors=photo_context.get("used_colors", ())
        )
        # The dialog's step tours share the page tours' "don't show again" store.
        guide = getattr(self, "guide_controller", None)
        set_store = getattr(dialog, "set_onboarding_store", None)
        if guide is not None and callable(set_store):
            set_store(guide.onboarding_store())
        controller = self.bootstrap.create_aoi_photo_controller(
            project_path / "derived" / "aoi_photo_drafts",
            parent=self,
        )
        if hasattr(controller, "photo_aoi_saved"):
            controller.photo_aoi_saved.connect(
                lambda _draft_id, _result, _operation_id, project_id=str(project_context.project_id):
                self._refresh_photo_aoi_library(project_id)
            )
        if hasattr(controller, "checkpoint_cleanup_failed"):
            controller.checkpoint_cleanup_failed.connect(
                self._on_photo_checkpoint_cleanup_failed
            )
        dialog.attach_controller(
            controller,
            {
                "project_id": str(project_context.project_id),
                "analysis_source_id": aoi_page.analysis_source_id_for_recording(
                    recording_id
                ),
                "canonical_recording_id": recording_id,
                "available_recording_ids": available_recording_ids,
            },
        )
        try:
            dialog.exec()
        finally:
            # The dialog owns large QImage preview buffers. Its controller is
            # parented to MainWindow and remains alive for cancelled worker
            # tasks, while the dialog itself can be released immediately.
            dialog.deleteLater()

    def _refresh_photo_aoi_library(self, project_id: str) -> None:
        context = self.bootstrap.project_context.current_context
        if context is not None and str(context.project_id) == str(project_id):
            self.bootstrap.aoi_controller.load_library(project_id)

    def _on_photo_checkpoint_cleanup_failed(self, _draft_id: str, message: str) -> None:
        self.status_bar.showMessage(
            QCoreApplication.translate("MainWindow", "The photo AOI was saved, but cleaning up its temporary draft failed: {message}").format(message=message), 15000
        )
    def _open_existing_project(self, project_path: Path) -> None:
        if self._project_open_pending:
            return
        log_event(
            "project.open_requested",
            "Open project requested",
            level="INFO",
            project_path=str(project_path),
        )
        self._project_open_pending = True
        stage_text = QCoreApplication.translate("MainWindow", "Resolving project path…")
        welcome = self.bootstrap.welcome_page
        welcome.set_loading_card_elsewhere(True)
        welcome.set_project_opening(True, stage_text=stage_text)
        if not self._show_project_open_overlay(stage_text):
            welcome.set_loading_card_elsewhere(False)
        self.status_bar.showMessage(QCoreApplication.translate("MainWindow", "Opening project…"))
        accepted = self.bootstrap.open_existing_project(
            project_path,
            on_opened=lambda: self._on_welcome_project_opened(project_path),
        )
        if not accepted:
            # ``open_existing_project`` has already published the concrete
            # validation/submission error; keep that message visible.
            self._finish_welcome_project_open(clear_status=False)

    def _on_project_open_stage(self, event) -> None:
        """Reflect one staged open event on the welcome loading surface.

        Success completion is closed by the stored open callback (home
        ready); a failure event ends the wait here and restores entry.
        """
        if not self._project_open_pending:
            return
        if event.kind == "progress":
            if event.completed <= 0:
                self.bootstrap.welcome_page.set_stage_busy(event.stage_text)
            else:
                self.bootstrap.welcome_page.set_stage_progress(
                    event.completed, event.total, event.stage_text
                )
            if self._project_open_overlay is not None:
                self._project_open_overlay.set_stage_text(event.stage_text)
            self.status_bar.showMessage(event.stage_text or QCoreApplication.translate("MainWindow", "Opening project…"))
        elif event.kind == "finished" and not event.success:
            message = event.error_message or QCoreApplication.translate("MainWindow", "Opening the project failed.")
            self.status_bar.showMessage(QCoreApplication.translate("MainWindow", "Cannot open the project: {message}").format(message=message))
            self._finish_welcome_project_open(clear_status=False)

    def _on_welcome_project_opened(self, project_path: Path) -> None:
        if not self._project_open_pending:
            return
        self.bootstrap.welcome_page.remember_opened_project(project_path)
        self._finish_welcome_project_open()

    def _on_welcome_project_open_failed(self, _task_id: str, _error: object) -> None:
        if self._project_open_pending:
            self._finish_welcome_project_open()

    def _show_project_open_overlay(self, stage_text: str) -> bool:
        """Draw the open card in its own view so the GUI thread cannot stall it."""
        try:
            if self._project_open_overlay is None:
                from hmet_analyzer.app.qml.loading_overlay import ProjectOpenOverlay

                self._project_open_overlay = ProjectOpenOverlay(self)
            return self._project_open_overlay.show_over(self.bootstrap.welcome_page, stage_text)
        except Exception as error:
            log_event(
                "ui.project_open_overlay_failed",
                "Project-open overlay failed; the page card is used",
                level="WARNING",
                error=str(error),
                error_type=type(error).__name__,
            )
            return False

    def _finish_welcome_project_open(self, *, clear_status: bool = True) -> None:
        self._project_open_pending = False
        if self._project_open_overlay is not None:
            self._project_open_overlay.hide()
        self.bootstrap.welcome_page.set_loading_card_elsewhere(False)
        self.bootstrap.welcome_page.set_project_opening(False)
        if clear_status:
            self.status_bar.clearMessage()

    def _on_project_task_state(self, _task_id: str, state) -> None:
        # Close the task's own row too, or it keeps showing as running.
        bar = self.workspace_activity_bar
        if _task_id in bar.task_ids():
            if state.value == "failed":
                bar.fail_task(_task_id)
            elif state.value == "cancelled":
                bar.cancel_task(_task_id)
            elif state.value == "succeeded":
                bar.set_idle(_task_id)
        if (
            self._tracking_active
            and state.value not in {"running", "cancelling"}
        ):
            return
        if state.value in {"running", "cancelling"}:
            self._set_footer_state("running")
        elif state.value == "failed":
            self._set_footer_state("error")
        else:
            self._set_footer_state("idle")

    def _show_progress(self, view) -> None:
        if str(getattr(view, "task_id", "")).startswith("aoi_tracking_run_"):
            self._tracking_active = True
        # The route/status message occupies the same left status-bar region as
        # the global indicator on some Qt styles.  Clear it while progress is
        # active so the task stage/message cannot be painted underneath it.
        self.status_bar.clearMessage()
        self.workspace_activity_bar.update_progress(view)
        self._set_footer_state("running")

    def _show_create_project_progress(self, stage: str, percent: float) -> None:
        from hmet_analyzer.application.dto.common import ProgressView

        self._show_progress(ProgressView(
            task_id="create_project",
            stage="Project import",
            completed=int(percent),
            total=100,
            percent=float(percent),
            message=str(stage),
        ))

    def _show_sam_progress(self, percent: int, message: str) -> None:
        from hmet_analyzer.application.dto.common import ProgressView

        self._show_progress(ProgressView(
            task_id="sam2",
            stage="SAM2",
            completed=int(percent),
            total=100,
            percent=float(percent),
            message=str(message),
        ))

    @staticmethod
    def _format_aoi_mapping_preflight_details(prepared: object) -> str:
        if hasattr(prepared, "missing") and hasattr(prepared, "event_label"):
            # Light readiness view (AoiMappingReadinessView): declared
            # resources and file existence only, no CUDA/fixation counts.
            return MainWindow._format_aoi_mapping_readiness_details(prepared)
        source_kind = str(getattr(prepared, "analysis_source_kind", "unknown") or "unknown")
        source_id = str(getattr(prepared, "analysis_source_id", "—") or "—")
        source_hash = str(getattr(prepared, "source_video_sha256", "") or "").strip()
        event_run_id = str(getattr(prepared, "event_run_id", "") or "")
        transfer_run_id = str(getattr(prepared, "transfer_run_id", "") or "")
        alignment_id = str(getattr(prepared, "alignment_id", "") or "")
        event_projection_id = str(getattr(prepared, "event_projection_id", "") or "")
        if source_kind == "synced_external":
            event_label = (
                QCoreApplication.translate("MainWindow", "Synced event chain: transfer {value} · alignment {value2} · projection {value3}").format(value=transfer_run_id or '—', value2=alignment_id or '—', value3=event_projection_id or event_run_id or '—')
            )
        else:
            event_label = QCoreApplication.translate("MainWindow", "Native event run: {value}").format(value=event_run_id or '—')
        return "\n".join(
            (
                f"Project：{getattr(prepared, 'project_id', '—') or '—'}",
                f"Recording：{getattr(prepared, 'recording_id', '—') or '—'}",
                f"Source：{source_kind} · {source_id}",
                (
                    f"{event_label} · AOI {int(getattr(prepared, 'aoi_count', 0) or 0)} · "
                    f"Reference {int(getattr(prepared, 'reference_count', 0) or 0)} · "
                    f"Fixation {int(getattr(prepared, 'fixation_count', 0) or 0)} · "
                    f"Device {getattr(prepared, 'device_resolved', 'CUDA')}"
                ),
                f"Source video SHA-256：{source_hash or 'unavailable'}",
                QCoreApplication.translate("MainWindow", "The Event selection at the top only affects the video preview, not this V3 mapping input."),
            )
        )

    @staticmethod
    def _format_aoi_mapping_readiness_details(view: object) -> str:
        """Format a light readiness verdict for the shared bottom row."""
        missing = tuple(getattr(view, "missing", ()) or ())
        if missing:
            missing_lines = []
            for item in missing:
                if hasattr(item, "get"):
                    role = str(item.get("role", "") or "").strip() or QCoreApplication.translate("MainWindow", "Resources")
                    detail = str(item.get("detail", "") or "").strip()
                    missing_lines.append(f"Missing：{role}: {detail}")
                else:
                    missing_lines.append(f"Missing：{item}")
        else:
            missing_lines = [QCoreApplication.translate("MainWindow", "Missing: none")]
        return "\n".join(
            (
                f"Project：{getattr(view, 'project_id', '—') or '—'}",
                f"Recording：{getattr(view, 'recording_id', '—') or '—'}",
                f"Source：{getattr(view, 'analysis_source_id', '—') or '—'}",
                (
                    f"Event：{getattr(view, 'event_origin', 'none') or 'none'} · "
                    f"{getattr(view, 'event_label', '') or '—'} · "
                    f"run {getattr(view, 'event_run_id', '') or '—'}"
                ),
                *missing_lines,
                f"Revision：{int(getattr(view, 'revision', 0) or 0)}",
                QCoreApplication.translate("MainWindow", "The Event selection at the top only affects the video preview, not this V3 mapping input."),
            )
        )

    _PHOTO_MODEL_TASK_ID = "photo_model_training"
    _photo_model_progress = 0
    _photo_model_kind = ""  # "train" or "preview" (preview only), while the row is open
    _photo_model_open = False

    def _photo_model_row_visible(self) -> bool:
        return self._PHOTO_MODEL_TASK_ID in self.workspace_activity_bar.task_ids()

    def _photo_model_title(self) -> str:
        if self._photo_model_kind == "preview":
            return QCoreApplication.translate("MainWindow", "Check images")
        return QCoreApplication.translate("MainWindow", "Photo YOLO training")

    def _on_photo_model_started(self, kind: str) -> None:
        """Training, or a check-image run on its own, gets one row in the shared activity bar."""
        if kind not in ("train", "preview"):
            return
        self._photo_model_progress = 0
        self._photo_model_kind = kind
        self._photo_model_open = True
        self.workspace_activity_bar.remove_task(self._PHOTO_MODEL_TASK_ID)
        self.workspace_activity_bar.start_task(
            self._PHOTO_MODEL_TASK_ID,
            workspace=self._current_workspace_name(),
            message=self._photo_model_title(),
            progress=0,
            status="running",
            project_name=self._current_project_name(),
            details=QCoreApplication.translate("MainWindow", "Preparing…"),
        )

    def _on_photo_model_progress(self, percent: int, stage: str) -> None:
        if not self._photo_model_row_visible():
            return
        value = max(self._photo_model_progress, max(0, min(100, int(percent))))
        self._photo_model_progress = value
        self.workspace_activity_bar.update_task(
            self._PHOTO_MODEL_TASK_ID,
            workspace=self._current_workspace_name(),
            message=self._photo_model_title(),
            progress=value,
            status="running",
            project_name=self._current_project_name(),
            details=str(stage or ""),
        )

    def _close_photo_model_row(self) -> None:
        self._photo_model_open = False

    def _on_photo_model_finished(self, kind: str, _status: object) -> None:
        if kind not in ("train", "preview") or not self._photo_model_row_visible():
            return
        self._close_photo_model_row()
        if kind == "preview":
            message = QCoreApplication.translate("MainWindow", "Check images ready")
            details = QCoreApplication.translate("MainWindow", "Check the images before using the model.")
        else:
            message = QCoreApplication.translate("MainWindow", "Photo YOLO training finished")
            details = QCoreApplication.translate("MainWindow", "Check the images before using the model.")
        self.workspace_activity_bar.finish_task(self._PHOTO_MODEL_TASK_ID, message=message, details=details)

    def _on_photo_model_failed(self, kind: str, error: object, _status: object) -> None:
        if kind not in ("train", "preview") or not self._photo_model_row_visible():
            return
        self._close_photo_model_row()
        text = str(getattr(error, "message", error) or "")
        if kind == "train":
            message = QCoreApplication.translate("MainWindow", "Photo YOLO training failed")
            details = text
        elif self._photo_model_kind == "train":
            # The model exists; only its check images are missing.
            message = QCoreApplication.translate("MainWindow", "Photo YOLO training")
            details = QCoreApplication.translate("MainWindow", "The model was trained, but the check images were not created.")
        else:
            message = QCoreApplication.translate("MainWindow", "Check images failed")
            details = text
        self.workspace_activity_bar.fail_task(self._PHOTO_MODEL_TASK_ID, message=message, details=details)

    def _on_photo_model_cancelled(self, kind: str, _status: object) -> None:
        if kind not in ("train", "preview") or not self._photo_model_row_visible():
            return
        self._close_photo_model_row()
        if kind == "preview" and self._photo_model_kind == "train":
            message = QCoreApplication.translate("MainWindow", "Photo YOLO training cancelled")
            details = QCoreApplication.translate("MainWindow", "The model was trained, but the check images were not created.")
        elif kind == "preview":
            message = QCoreApplication.translate("MainWindow", "Check images cancelled")
            details = ""
        else:
            message = QCoreApplication.translate("MainWindow", "Photo YOLO training cancelled")
            details = ""
        self.workspace_activity_bar.update_task(
            self._PHOTO_MODEL_TASK_ID,
            workspace=self._current_workspace_name(),
            message=message,
            progress=0,
            status="idle",
            project_name=self._current_project_name(),
            details=details,
        )

    def _on_photo_model_busy(self, busy: bool) -> None:
        """A dropped (stale) result never reports its end. When the controller is idle again, close the row."""
        if busy or not self._photo_model_open:
            return
        self._photo_model_open = False
        if self._photo_model_row_visible():
            message = (
                QCoreApplication.translate("MainWindow", "Check images cancelled")
                if self._photo_model_kind == "preview"
                else QCoreApplication.translate("MainWindow", "Photo YOLO training cancelled")
            )
            self.workspace_activity_bar.cancel_task(self._PHOTO_MODEL_TASK_ID, message=message)

    def _on_aoi_mapping_preflight_started(self) -> None:
        """Reset cached input details without publishing automatic checks globally."""
        self._aoi_mapping_input_details = ""
        self.workspace_activity_bar.remove_task(self._aoi_mapping_preflight_task_id)

    def _on_aoi_mapping_preflight_completed(self, prepared: object) -> None:
        """Cache the readiness verdict for a later explicit Mapping run."""
        self._aoi_mapping_input_details = self._format_aoi_mapping_preflight_details(prepared)
        self.workspace_activity_bar.remove_task(self._aoi_mapping_preflight_task_id)

    def _on_aoi_mapping_preflight_failed(self, error: object) -> None:
        """Cache validation guidance for the AOI page and a later Mapping run."""
        details = format_aoi_mapping_preflight_failure(error)
        self._aoi_mapping_input_details = details
        self.workspace_activity_bar.remove_task(self._aoi_mapping_preflight_task_id)

    def _aoi_mapping_run_recording_label(self) -> str | None:
        """Label the recording(s) the run control actually targets.

        The left list's current recording is only a fallback; the mapping
        batch executes the run panel's selection.
        """
        page = self.bootstrap.analysis_workspace.aoi_page
        selected = (
            tuple(page.selected_recording_ids())
            if hasattr(page, "selected_recording_ids")
            else ()
        )
        if not selected:
            return self._current_recording_label()
        label_of = getattr(page, "recording_label", None)
        label_map = getattr(page, "_recording_label_by_id", None) or {}
        labels = [
            str(label_of(rid) if callable(label_of) else label_map.get(rid, rid)).strip()
            for rid in selected
        ]
        if len(labels) == 1:
            return labels[0] or None
        shown = "、".join(labels[:3]) + ("…" if len(labels) > 3 else "")
        return QCoreApplication.translate("MainWindow", "Batch of {labels} recordings: {shown}").format(labels=len(labels), shown=shown)

    def _humanize_mapping_stage(self, stage: str) -> str:
        """Render recording keys inside stage text as batch labels."""
        page = self.bootstrap.analysis_workspace.aoi_page
        label_map = getattr(page, "_recording_label_by_id", None) or {}
        text = str(stage or "")
        for rid, label in label_map.items():
            if rid and rid in text and label:
                text = text.replace(rid, label)
        return text

    def _aoi_mapping_details(self, summary: str, stage_label: str) -> str:
        lines = [summary]
        if stage_label:
            lines.append(QCoreApplication.translate("MainWindow", "Current stage: {stage_label}").format(stage_label=stage_label))
        if self._aoi_mapping_input_details:
            lines.extend(("", self._aoi_mapping_input_details))
        return "\n".join(lines)

    def _push_run_monitor_tasks(self, *_args: object) -> None:
        page = getattr(self.bootstrap.analysis_workspace, "run_monitor_page", None)
        setter = getattr(page, "set_active_tasks", None)
        if callable(setter):
            setter(activity_task_rows(self.workspace_activity_bar))

    def _on_aoi_mapping_started(self, task_id: str) -> None:
        """Publish AOI fixation mapping in the shared bottom workspace."""
        self._aoi_mapping_task_id = str(task_id)
        page = self.bootstrap.analysis_workspace.aoi_page
        selected = (
            tuple(page.selected_recording_ids())
            if hasattr(page, "selected_recording_ids")
            else ()
        )
        context = self.bootstrap.project_context.current_context
        self._aoi_mapping_recording_id = (
            (selected[0] if selected else str(getattr(context, "recording_id", "") or ""))
            or None
            if (selected or context is not None)
            else None
        )
        self._aoi_mapping_recording_label = self._aoi_mapping_run_recording_label()
        self._aoi_mapping_last_progress = 0
        self._aoi_mapping_started_at = time.monotonic()
        self._aoi_mapping_eta = RemainingTimeEstimator()
        self.status_bar.clearMessage()
        # Title "AOI Mapping · <recording>"; the first detail line is the live
        # progress summary (the task centre and Run Monitor show only that line).
        self.workspace_activity_bar.start_task(
            self._aoi_mapping_task_id,
            workspace=self._current_workspace_name(),
            message="AOI Mapping",
            progress=0,
            status="running",
            project_name=self._current_project_name(),
            recording_label=self._aoi_mapping_recording_label,
            details=self._aoi_mapping_details(QCoreApplication.translate("MainWindow", "Preparing · elapsed 00:00 · time left: estimating…"), ""),
        )
        self._set_footer_state("running")

    def _on_aoi_mapping_progress(self, percent: int, stage: str) -> None:
        """Keep the shared task row in sync with AOI controller progress."""
        task_id = self._aoi_mapping_task_id
        if not task_id:
            return
        progress = parse_progress(percent, stage)
        value = max(0, min(100, int(round(progress.fraction * 100))))
        value = max(self._aoi_mapping_last_progress, value)
        self._aoi_mapping_last_progress = value
        stage_label = self._format_aoi_mapping_stage(self._humanize_mapping_stage(stage))
        started_at = getattr(self, "_aoi_mapping_started_at", None) or time.monotonic()
        summary = progress_summary(
            progress,
            time.monotonic() - started_at,
            getattr(self, "_aoi_mapping_eta", None),
        )
        self.workspace_activity_bar.update_task(
            task_id,
            workspace=self._current_workspace_name(),
            message="AOI Mapping",
            progress=value,
            status="cancelling" if str(stage).upper() == "CANCELLING" else "running",
            project_name=self._current_project_name(),
            recording_label=self._aoi_mapping_recording_label,
            details=self._aoi_mapping_details(summary, stage_label),
        )
        self._set_footer_state("running")

    def _on_aoi_mapping_finished(self, result: object) -> None:
        """Leave a short AOI run summary in the shared row after completion."""
        task_id = self._aoi_mapping_task_id
        if not task_id:
            return
        fixation_count = int(getattr(result, "fixation_count", 0) or 0)
        candidate_count = int(getattr(result, "candidate_count", 0) or 0)
        aoi_runs = tuple(getattr(result, "aoi_runs", ()) or ())
        summary = QCoreApplication.translate("MainWindow", "Run finished · fixations {fixation_count} · candidates {candidate_count}").format(fixation_count=fixation_count, candidate_count=candidate_count)
        if aoi_runs:
            completed = sum(
                1
                for run in aoi_runs
                if str(getattr(run, "status", "")).upper() == "COMPLETED"
            )
            summary += f" · AOI {completed}/{len(aoi_runs)}"
        self.workspace_activity_bar.finish_task(
            task_id,
            message=summary,
            progress=100,
            status="idle",
            details=(
                QCoreApplication.translate("MainWindow", '{aoi_mapping_input_details}\n\nRun result: {value}').format(aoi_mapping_input_details=self._aoi_mapping_input_details, value=getattr(result, 'message', '') or summary)
                if self._aoi_mapping_input_details
                else str(getattr(result, "message", "") or summary)
            ),
        )
        recording_id = str(
            getattr(result, "recording_id", "")
            or self._aoi_mapping_recording_id
            or ""
        )
        run_id = str(getattr(result, "run_id", "") or "")
        if recording_id and run_id:
            analysis_workspace = self.bootstrap.analysis_workspace
            for page in (
                analysis_workspace.aoi_page,
                analysis_workspace.aoi_review_page,
            ):
                page.set_mapping_runs(recording_id, (run_id,))
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("idle")

    def _on_aoi_mapping_error(self, task_id: str, error: object) -> None:
        """Show AOI mapping failures in the shared row without hijacking SAM."""
        if not self._aoi_mapping_task_id or str(task_id) != self._aoi_mapping_task_id:
            return
        message = str(getattr(error, "message", error) or QCoreApplication.translate("MainWindow", "Run failed"))
        self.workspace_activity_bar.fail_task(
            self._aoi_mapping_task_id,
            message=QCoreApplication.translate("MainWindow", "Run failed"),
            details=(
                QCoreApplication.translate("MainWindow", '{aoi_mapping_input_details}\n\nRun error: {message}').format(aoi_mapping_input_details=self._aoi_mapping_input_details, message=message)
                if self._aoi_mapping_input_details
                else message
            ),
        )
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("error")
        self.status_bar.showMessage(message)

    def _on_aoi_mapping_cancelled(self, task_id: str) -> None:
        """Return a cancelled AOI mapping task to the shared idle state."""
        if not self._aoi_mapping_task_id or str(task_id) != self._aoi_mapping_task_id:
            return
        self.workspace_activity_bar.cancel_task(
            self._aoi_mapping_task_id,
            message=QCoreApplication.translate("MainWindow", "Cancelled"),
        )
        if self._aoi_mapping_input_details:
            self.workspace_activity_bar.update_task(
                self._aoi_mapping_task_id,
                details=QCoreApplication.translate("MainWindow", '{aoi_mapping_input_details}\n\nThe run was cancelled.').format(aoi_mapping_input_details=self._aoi_mapping_input_details),
            )
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("idle")

    @staticmethod
    def _batch_item_status(item_result: object) -> str:
        raw = getattr(item_result, "status", "")
        return str(getattr(raw, "value", raw) or "").upper()

    def _on_aoi_mapping_batch_item(
        self, index: int, total: int, item_result: object
    ) -> None:
        """Fail the shared row when one batch item fails terminally."""
        status = self._batch_item_status(item_result)
        if status not in {"FAILED", "ERROR", "CANCELLED", "SKIPPED", "SKIPPED_INELIGIBLE", "NOT_RUN"}:
            return
        task_id = self._aoi_mapping_task_id
        if not task_id:
            return
        rec_id = str(getattr(item_result, "recording_id", "") or "")
        label_map = (
            getattr(self.bootstrap.analysis_workspace.aoi_page, "_recording_label_by_id", None)
            or {}
        )
        rec_label = label_map.get(rec_id, rec_id)
        message = str(
            getattr(item_result, "error_message", "")
            or getattr(item_result, "error_code", "")
            or QCoreApplication.translate("MainWindow", "Run failed")
        )
        prefix = QCoreApplication.translate("MainWindow", "Recording {rec_label} ·").format(rec_label=rec_label) if rec_label else ""
        self.workspace_activity_bar.fail_task(
            task_id,
            message=QCoreApplication.translate("MainWindow", "{prefix}Run failed").format(prefix=prefix),
            details=(
                QCoreApplication.translate("MainWindow", '{aoi_mapping_input_details}\n\n{prefix}Run error: {message}').format(aoi_mapping_input_details=self._aoi_mapping_input_details, prefix=prefix, message=message)
                if self._aoi_mapping_input_details
                else f"{prefix}{message}"
            ),
        )
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("error")
        self.status_bar.showMessage(f"{prefix}{message}")

    def _on_aoi_mapping_batch_finished(self, summary: object) -> None:
        """Reset the shared row if a batch ends without per-item receipts."""
        task_id = self._aoi_mapping_task_id
        if not task_id:
            return
        self.workspace_activity_bar.cancel_task(
            task_id,
            message=QCoreApplication.translate("MainWindow", "Batch run finished"),
        )
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("idle")

    @staticmethod
    def _format_aoi_mapping_stage(stage: str) -> str:
        labels = {
            "INITIALIZING_MODELS": QCoreApplication.translate("MainWindow", "Initializing the YOLO V3 model"),
            "PREPARING_INPUTS": QCoreApplication.translate("MainWindow", "Checking V3 inputs"),
            "MATERIALIZING_NATIVE_EVENTS": QCoreApplication.translate("MainWindow", "Reading the pinned event input"),
            "SEGMENTING_FIXATIONS": QCoreApplication.translate("MainWindow", "Processing fixation candidate frames"),
            "ASSOCIATING_CANDIDATES": QCoreApplication.translate("MainWindow", "Organizing fixation candidates"),
            "P0_PREPARING_INPUTS": QCoreApplication.translate("MainWindow", "Preparing input data and the AOI library"),
            "P1_SELECTING_FRAMES": QCoreApplication.translate("MainWindow", "P1: picking representative candidate frames"),
            "P2_EXTRACTING_ROIS": QCoreApplication.translate("MainWindow", "P2: extracting fixation ROIs"),
            "P3_SEGMENTING_MASKS": QCoreApplication.translate("MainWindow", "P3: generating candidate masks"),
            "P4_REGION_HYPOTHESES": QCoreApplication.translate("MainWindow", "P4: building candidate regions and filtering P4S"),
            "P5C_DINO_RETRIEVAL": QCoreApplication.translate("MainWindow", "P5C: DINOv2 feature retrieval"),
            "P5V_LIGHTGLUE_VERIFICATION": QCoreApplication.translate("MainWindow", "P5V: LightGlue geometric verification"),
            "P6_EVIDENCE_FUSION": QCoreApplication.translate("MainWindow", "P6: frame-level multi-source evidence fusion"),
            "P7_DECISION": QCoreApplication.translate("MainWindow", "P7: final fixation decision"),
            "EXPORTING_PHASE8_RESULTS": QCoreApplication.translate("MainWindow", "P8: exporting the summary table"),
            "P8_FINALIZING": QCoreApplication.translate("MainWindow", "P8: saving results and exporting the summary"),
            "CANCELLING": QCoreApplication.translate("MainWindow", "Cancelling"),
            "COMPLETED": QCoreApplication.translate("MainWindow", "Run finished"),
        }
        raw = str(stage).strip()
        if ":" in raw:
            prefix, key = (part.strip() for part in raw.split(":", 1))
            return f"{labels.get(key, key.replace('_', ' ').title())} · {prefix}"
        return labels.get(raw, raw.replace("_", " ").title())

    def _current_workspace_name(self) -> str:
        return _route_label(self.router.current_route)

    def _current_project_name(self) -> str | None:
        context = self.bootstrap.project_context.current_context
        return context.name if context is not None else None

    def _current_recording_label(self) -> str | None:
        """Return the friendly recording label used by the active AOI page."""
        page = self.bootstrap.analysis_workspace.aoi_page
        for combo_name in ("page6_recording_combo", "recording_combo"):
            combo = getattr(page, combo_name, None)
            if combo is None:
                continue
            text = str(combo.currentText() or "").strip()
            if not text or "no recording selected" in text.lower():
                continue
            return text.removeprefix("●").strip()

        context = self.bootstrap.project_context.current_context
        recording_id = str(getattr(context, "recording_id", "") or "")
        return recording_id or None

    def _set_footer_state(self, state: str) -> None:
        """Update the shared task bar state (feeds the QML task centre)."""
        self.workspace_activity_bar.set_state(state)

    def _finish_backend_task(self, state: str) -> None:
        # A completion signal from another controller must not clear the
        # tracking indicator while a tracking batch is still running.
        if self._tracking_active:
            return
        self._set_footer_state(state)
        self.workspace_activity_bar.set_idle()

    def _on_aoi_state(self, state) -> None:
        if (
            getattr(state, "value", str(state)) != "SEGMENTING"
            and not self._tracking_active
        ):
            self.workspace_activity_bar.set_idle("sam2")

    def _on_tracking_started(self, _batch_id: str) -> None:
        self._tracking_active = True
        self.status_bar.clearMessage()
        self._set_footer_state("running")

    def _on_tracking_finished(self, _result: object) -> None:
        self._tracking_active = False
        self._finish_backend_task("idle")

    def _on_tracking_cancelled(self, _batch_id: str) -> None:
        self._tracking_active = False
        self._finish_backend_task("idle")

    def _on_tracking_error(self, error: object) -> None:
        self._tracking_active = False
        self._finish_backend_task("error")
        self.status_bar.showMessage(
            f"{getattr(error, 'title', 'AOI mapping failed')}: "
            f"{getattr(error, 'message', str(error))}"
        )

    @staticmethod
    def _review_batch_footer_id(batch_id: object) -> str:
        normalized = str(batch_id or "").strip()
        return f"review_batch:{normalized}" if normalized else ""

    def _on_review_batch_created_for_footer(self, batch: object) -> None:
        """Start the shared footer task for the Review batch lifecycle."""
        task_id = self._review_batch_footer_id(getattr(batch, "batch_id", ""))
        if not task_id:
            return
        self._review_batch_footer_task_id = task_id
        context = self.bootstrap.project_context.current_context
        review_page = self.bootstrap.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        self.status_bar.clearMessage()
        self.workspace_activity_bar.start_task(
            task_id,
            workspace=self._current_workspace_name(),
            message=QCoreApplication.translate("MainWindow", "Preparing review revisions"),
            progress=0,
            status="running",
            project_name=context.name if context is not None else None,
            recording_label=recording_id or None,
            details=QCoreApplication.translate("MainWindow", "Freezing pending revisions and starting re-mapping"),
        )
        self._set_footer_state("running")

    def _on_review_batch_progress_for_footer(self, progress: object) -> None:
        """Mirror ReviewBatchProgressView into the shared bottom work bar."""
        task_id = self._review_batch_footer_id(getattr(progress, "batch_id", ""))
        if not task_id:
            return
        self._review_batch_footer_task_id = task_id
        fraction = float(getattr(progress, "overall_fraction", 0.0) or 0.0)
        percent = round(max(0.0, min(1.0, fraction)) * 100)
        recording_id = str(getattr(progress, "recording_id", "") or "").strip()
        message = str(
            getattr(progress, "message", "") or QCoreApplication.translate("MainWindow", "Review revisions running")
        ).strip()
        current = getattr(progress, "current_frame", None)
        end = getattr(progress, "range_end", None)
        if (
            current is not None
            and end is not None
            and "frame" not in message.lower()
            and "帧" not in message
        ):
            message = f"{message} · frame {int(current)}/{int(end)}"
        details = message
        if recording_id:
            details = f"{recording_id} · {details} · {percent}%"
        if task_id not in self.workspace_activity_bar.task_ids():
            context = self.bootstrap.project_context.current_context
            self.workspace_activity_bar.start_task(
                task_id,
                workspace=self._current_workspace_name(),
                message=message,
                progress=percent,
                status="running",
                project_name=context.name if context is not None else None,
                recording_label=recording_id or None,
                details=details,
            )
        else:
            self.workspace_activity_bar.update_task(
                task_id,
                workspace=self._current_workspace_name(),
                message=message,
                progress=percent,
                status="running",
                recording_label=recording_id or None,
                details=details,
            )
        self.status_bar.clearMessage()
        self._set_footer_state("running")

    def _on_review_batch_finished_for_footer(self, result: object) -> None:
        """Finish the footer only after the complete batch is committed."""
        batch = getattr(result, "batch", None)
        task_id = self._review_batch_footer_id(getattr(batch, "batch_id", ""))
        if not task_id:
            return
        status = str(getattr(batch, "status", "") or "").strip().lower()
        if status == "partial":
            # Bootstrap immediately starts the next recording in a partial
            # batch. Keep the footer running until its next progress event.
            self.workspace_activity_bar.update_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Current recording finished; continuing with the next one"),
                status="running",
                details=QCoreApplication.translate("MainWindow", "Review batch still running · waiting for the next recording"),
            )
            self._set_footer_state("running")
            return
        if status == "completed":
            self.workspace_activity_bar.finish_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Review re-mapping finished"),
                progress=100,
                status="idle",
                details=QCoreApplication.translate("MainWindow", "The new mapping version was submitted"),
            )
            self._set_footer_state("idle")
        else:
            self.workspace_activity_bar.fail_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Review re-mapping not finished"),
                details=QCoreApplication.translate("MainWindow", "Batch status: {value}").format(value=status or 'unknown'),
            )
            self._set_footer_state("error")
        self._review_batch_footer_task_id = None

    def _on_review_batch_cancelled_for_footer(self, _task_id: str) -> None:
        """Keep cancellation visible in the shared footer."""
        task_id = self._review_batch_footer_task_id
        if not task_id:
            return
        self.workspace_activity_bar.cancel_task(task_id, message=QCoreApplication.translate("MainWindow", "Review re-mapping cancelled"))
        self._review_batch_footer_task_id = None
        self._set_footer_state("idle")

    def _on_review_batch_error_for_footer(self, error: object) -> None:
        """Release a Review footer task when its controller reports failure."""
        code = str(getattr(error, "code", "") or "").strip()
        if not code.startswith("REVIEW_BATCH_"):
            return
        task_id = self._review_batch_footer_task_id
        if not task_id:
            return
        message = str(
            getattr(error, "message", "")
            or getattr(error, "title", "")
            or QCoreApplication.translate("MainWindow", "Review re-mapping failed")
        )
        self.workspace_activity_bar.fail_task(
            task_id,
            message=QCoreApplication.translate("MainWindow", "Review re-mapping failed"),
            details=message,
        )
        self._review_batch_footer_task_id = None
        self._set_footer_state("error")

    def _on_sync_alignment_started(self, task_id: str) -> None:
        self._sync_alignment_task_id = str(task_id)
        self._sync_terminal_task_ids.pop(self._sync_alignment_task_id, None)
        self.workspace_activity_bar.start_task(
            self._sync_alignment_task_id,
            # Page10's hidden sync surface owns these tasks: registering them
            # under the sync workspace keeps the shared Analysis footer in its
            # idle base state instead of a stale per-recording label.
            workspace=QCoreApplication.translate("MainWindow", "Sync"),
            message=QCoreApplication.translate("MainWindow", "Running video timing-feature alignment…"),
            progress=0,
            status="running",
        )
        self._set_footer_state("running")

    def _remember_sync_terminal_task(self, task_id: str | None) -> None:
        """Ignore a bounded number of progress callbacks delivered after finish."""
        resolved_id = str(task_id or "").strip()
        if not resolved_id:
            return
        self._sync_terminal_task_ids.pop(resolved_id, None)
        self._sync_terminal_task_ids[resolved_id] = None
        while len(self._sync_terminal_task_ids) > 64:
            self._sync_terminal_task_ids.pop(next(iter(self._sync_terminal_task_ids)))

    def _on_sync_progress_changed(self, view: object) -> None:
        task_id = str(getattr(view, "task_id", "") or "").strip()
        if task_id in self._sync_terminal_task_ids:
            return
        if task_id.startswith("build-source-"):
            self._sync_dataset_save_task_id = task_id
        self._show_progress(view)

    def _on_sync_dataset_save_progress(self, view: object) -> None:
        """Track the deterministic dataset task before generic progress arrives."""
        task_id = str(getattr(view, "task_id", "") or "").strip()
        if not task_id.startswith("build-source-"):
            return
        stage = str(getattr(view, "stage", "") or "").strip()
        completed = getattr(view, "completed", None)
        # The stage name arrives translated (Bridge tr()) or as older Chinese text.
        build_stage_names = {
            "构建分析源",
            "Build analysis source",
            QCoreApplication.translate("SyncPreviewController", "Build analysis source"),
            QCoreApplication.translate("V01SyncPreviewAdapter", "Build analysis source"),
        }
        if stage in build_stage_names and completed == 0:
            # A later save for the same recording reuses this task id.
            self._sync_terminal_task_ids.pop(task_id, None)
        self._sync_dataset_save_task_id = task_id

    @staticmethod
    def _sync_result_field(result: object, name: str, default: object = None) -> object:
        if isinstance(result, dict):
            return result.get(name, default)
        return getattr(result, name, default)

    def _finish_sync_task(
        self,
        task_id: str | None,
        *,
        message: str,
        progress: int = 100,
    ) -> None:
        resolved_id = str(task_id or "").strip()
        if not resolved_id:
            return
        self._remember_sync_terminal_task(resolved_id)
        if resolved_id in self.workspace_activity_bar.task_ids():
            self.workspace_activity_bar.finish_task(
                resolved_id,
                message=message,
                progress=progress,
            )
        self._set_footer_state("idle")

    def _fail_sync_task(
        self,
        task_id: str | None,
        *,
        message: str,
        warning: bool = False,
    ) -> None:
        resolved_id = str(task_id or "").strip()
        if not resolved_id:
            return
        self._remember_sync_terminal_task(resolved_id)
        if resolved_id in self.workspace_activity_bar.task_ids():
            if warning:
                self.workspace_activity_bar.update_task(
                    resolved_id,
                    message=message,
                    progress=100,
                    status="warning",
                )
            else:
                self.workspace_activity_bar.fail_task(
                    resolved_id,
                    message=message,
                )
        self._set_footer_state("warning" if warning else "error")

    def _cancel_sync_task(self, task_id: str | None, *, message: str) -> None:
        resolved_id = str(task_id or "").strip()
        if not resolved_id:
            return
        self._remember_sync_terminal_task(resolved_id)
        if resolved_id in self.workspace_activity_bar.task_ids():
            self.workspace_activity_bar.cancel_task(resolved_id, message=message)
        self._set_footer_state("idle")

    def _on_sync_alignment_finished(self, result: object) -> None:
        task_id = self._sync_alignment_task_id
        self._sync_alignment_task_id = None
        if not task_id:
            return
        status = str(getattr(result, "status", "") or "").strip().casefold()
        conf = getattr(result, "confidence", None)
        conf_str = QCoreApplication.translate("MainWindow", " (confidence {value:.1f}%)").format(value=conf * 100) if conf is not None else ""
        if status in {"ok", "accepted", "completed"}:
            self._finish_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Time alignment computed{conf_str}; click Confirm to apply").format(conf_str=conf_str),
            )
        elif status == "ambiguous":
            # An ambiguous alignment is a manual-confirmation state: it must
            # survive later batch receipts (they are bookkeeping only).
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Time alignment needs manual confirmation{conf_str}; check this pair in Review").format(conf_str=conf_str),
                warning=True,
            )
        elif status in {"unavailable", "warning", "insufficient_data"}:
            reason = str(getattr(result, "ambiguity_reason", "") or getattr(result, "unavailable_reason", "") or status)
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Time alignment unavailable: {reason}").format(reason=reason),
                warning=True,
            )
        else:
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Time alignment failed: {value}").format(value=status or QCoreApplication.translate("MainWindow", "no valid status returned")),
            )

    def _on_sync_alignment_batch_finished(self, result: object) -> None:
        # Per-recording completion is intentionally omitted when the user is
        # viewing a different recording. The frozen batch still ends globally.
        task_id = self._sync_alignment_task_id
        self._sync_alignment_task_id = None
        if not task_id:
            return
        # A batch receipt is bookkeeping, not new state: an ambiguous
        # alignment already put the task into the manual-confirmation warning
        # state, and the receipt arriving later must not overwrite it.
        snapshot = self.workspace_activity_bar.task_snapshot(task_id)
        if snapshot is not None and snapshot.get("status") == "warning":
            return
        status = str(getattr(getattr(result, "status", ""), "value", getattr(result, "status", "")))
        success = int(getattr(result, "success_count", 0))
        total = len(tuple(getattr(result, "items", ()) or ()))
        if status == "cancelled":
            self._cancel_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Alignment cancelled · {success}/{total} computed").format(success=success, total=total))
        elif status == "failed":
            self._fail_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Alignment failed · 0/{total} done").format(total=total))
        elif status == "partial":
            self._fail_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Alignment partly done · {success}/{total} done; see the recording details").format(success=success, total=total), warning=True)
        else:
            self._finish_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Alignment computed · {success}/{total} done; select a recording and click Confirm").format(success=success, total=total))

    def _on_sync_alignment_cancelled(self, task_id: str) -> None:
        signal_id = str(task_id or "").strip()
        active_id = self._sync_alignment_task_id
        if active_id and signal_id and active_id != signal_id:
            return
        resolved_id = active_id or signal_id
        if active_id == resolved_id:
            self._sync_alignment_task_id = None
        self._cancel_sync_task(resolved_id, message=QCoreApplication.translate("MainWindow", "Time alignment cancelled"))

    def _on_sync_alignment_error(self, error: object) -> None:
        task_id = self._sync_alignment_task_id
        self._sync_alignment_task_id = None
        if not task_id:
            return
        msg = str(getattr(error, "message", error) or QCoreApplication.translate("MainWindow", "Time alignment failed"))
        self._fail_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Time alignment failed: {msg}").format(msg=msg))

    def _on_sync_gaze_transfer_started(self, task_id: str) -> None:
        resolved_id = str(task_id or "").strip()
        if not resolved_id:
            return
        self._sync_gaze_transfer_task_id = resolved_id
        self._sync_terminal_task_ids.pop(resolved_id, None)
        self.workspace_activity_bar.start_task(
            resolved_id,
            # Page10's hidden sync surface owns these tasks (see the
            # alignment start above): never pin them to the shell's current
            # workspace, or a finished transfer sticks to the footer.
            workspace=QCoreApplication.translate("MainWindow", "Sync"),
            message=QCoreApplication.translate("MainWindow", "Running external gaze transfer…"),
            progress=0,
            status="running",
        )
        self._set_footer_state("running")

    def _on_sync_gaze_transfer_finished(self, result: object) -> None:
        task_id = self._sync_gaze_transfer_task_id
        self._sync_gaze_transfer_task_id = None
        if not task_id:
            return
        status = str(self._sync_result_field(result, "status", "") or "").strip().casefold()
        if status == "completed":
            count = self._sync_result_field(result, "valid_sample_count", 0)
            message = QCoreApplication.translate("MainWindow", "External gaze transfer finished")
            try:
                message += QCoreApplication.translate("MainWindow", " · {value:,} valid samples").format(value=int(count or 0))
            except (TypeError, ValueError, OverflowError):
                pass
            self._finish_sync_task(task_id, message=message)
        elif status == "unavailable":
            reason = str(
                self._sync_result_field(result, "unavailable_reason", QCoreApplication.translate("MainWindow", "Mapping environment unavailable"))
                or QCoreApplication.translate("MainWindow", "Mapping environment unavailable")
            )
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "External gaze transfer unavailable: {reason}").format(reason=reason),
                warning=True,
            )
        elif status == "cancelled":
            self._cancel_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "External gaze transfer cancelled"))
        else:
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "External gaze transfer failed: {value}").format(value=status or QCoreApplication.translate("MainWindow", "no valid status returned")),
            )

    def _on_sync_gaze_transfer_cancelled(self, task_id: str) -> None:
        signal_id = str(task_id or "").strip()
        active_id = self._sync_gaze_transfer_task_id
        if active_id and signal_id and active_id != signal_id:
            return
        resolved_id = active_id or signal_id
        if active_id == resolved_id:
            self._sync_gaze_transfer_task_id = None
        self._cancel_sync_task(resolved_id, message=QCoreApplication.translate("MainWindow", "External gaze transfer cancelled"))

    def _on_sync_gaze_transfer_error(self, error: object) -> None:
        task_id = self._sync_gaze_transfer_task_id
        self._sync_gaze_transfer_task_id = None
        if not task_id:
            return
        message = str(getattr(error, "message", error) or QCoreApplication.translate("MainWindow", "Gaze transfer failed"))
        self._fail_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "External gaze transfer failed: {message}").format(message=message))

    def _on_sync_dataset_saved(self, result: object) -> None:
        task_id = self._sync_dataset_save_task_id
        self._sync_dataset_save_task_id = None
        if not task_id:
            return
        status = str(self._sync_result_field(result, "status", "") or "").strip().casefold()
        ready = self._sync_result_field(result, "ready", None)
        if status in {"success", "ready", "completed", "complete", "ok"} and ready is not False:
            source_id = str(self._sync_result_field(result, "source_id", "") or "").strip()
            message = QCoreApplication.translate("MainWindow", "Full external analysis source ready")
            if source_id:
                message += f" · {source_id}"
            self._finish_sync_task(task_id, message=message)
        elif status in {"unavailable", "blocked", "sync_qa_blocked"} or ready is False:
            reason = str(
                self._sync_result_field(result, "unavailable_reason", QCoreApplication.translate("MainWindow", "Full external analysis source not ready"))
                or QCoreApplication.translate("MainWindow", "Full external analysis source not ready")
            )
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Full external analysis source not ready: {reason}").format(reason=reason),
                warning=True,
            )
        else:
            self._fail_sync_task(
                task_id,
                message=QCoreApplication.translate("MainWindow", "Publishing the full external analysis source failed: {value}").format(value=status or QCoreApplication.translate("MainWindow", "no valid status returned")),
            )

    def _on_sync_dataset_save_error(self, error: object) -> None:
        task_id = self._sync_dataset_save_task_id
        self._sync_dataset_save_task_id = None
        if not task_id:
            # Preflight errors happen before a shared task exists. The Sync
            # page already renders their structured message locally.
            return
        message = str(getattr(error, "message", error) or QCoreApplication.translate("MainWindow", "Saving the full external analysis source failed"))
        self._fail_sync_task(task_id, message=QCoreApplication.translate("MainWindow", "Publishing the full external analysis source failed: {message}").format(message=message))

    def _on_active_project_changed(self, project_id: str | None) -> None:
        context = self.bootstrap.project_context.current_context
        name = context.name if project_id and context is not None else None
        self.workspace_activity_bar.set_project_name(name)

    def _on_project_deleted(self, project_id: str) -> None:
        selection_page = self.bootstrap.project_workspace.project_selection_page
        project_path = selection_page.project_path_for_id(project_id)
        if project_path is not None:
            self.bootstrap.welcome_page.forget_project_path(project_path)
        self.status_bar.showMessage(QCoreApplication.translate("MainWindow", "The project was deleted and the project list updated."), 5000)

    def _on_shell_alert_action(self) -> None:
        """Handle the primary action button inside the QML shell modal alert."""
        if not getattr(self.state, "active_project_id", None):
            welcome_page = getattr(self.bootstrap, "welcome_page", None)
            open_fn = getattr(welcome_page, "_on_open_clicked", None)
            if callable(open_fn):
                open_fn()
            return
        self.router.navigate(PrimaryRoute.PROJECT)

    def _on_route_blocked(self, _route: str, reason: str) -> None:
        """Restore shell navigation state and display the styled modal guard."""
        log_event(
            "ui.route_blocked_message",
            "Route guard message displayed",
            level="WARNING",
            route=_route,
            reason=reason,
        )
        self.status_bar.showMessage(reason)
        self.qml_shell_controller.show_project_required_alert(reason)

    def _on_route_changed(self, old_route: str, new_route: str) -> None:
        route_enum = PrimaryRoute(new_route)
        creating_project = route_enum == PrimaryRoute.PROJECT and not self.state.active_project_id
        self._set_welcome_chrome_visible(
            route_enum != PrimaryRoute.WELCOME and not creating_project
        )
        self.workspace_activity_bar.set_workspace(
            _route_label(new_route),
            prefix=_workspace_prefix(),
        )
        self.status_bar.clearMessage()
        self._on_project_workspace_subpage_changed(
            self.bootstrap.project_workspace.stack.currentIndex()
        )
        self._schedule_current_results_export_refresh()

    def _is_project_selection_surface(self) -> bool:
        workspace = self.bootstrap.project_workspace
        return (
            self.router.current_route == PrimaryRoute.PROJECT
            and workspace.stack.currentWidget() is workspace.project_selection_page
        )

    def _on_project_workspace_subpage_changed(self, _index: int) -> None:
        """Keep the QML shell chrome in step with the Project sub-pages."""
        if self._is_project_selection_surface():
            self._set_welcome_chrome_visible(True)
            return
        if self.router.current_route != PrimaryRoute.PROJECT:
            return
        self._set_welcome_chrome_visible(bool(self.state.active_project_id))

    def _set_welcome_chrome_visible(self, visible: bool) -> None:
        """Keep the QML shell visible; auto-collapse its sidebar on Welcome."""
        self.qml_shell_view.set_chrome_visible(True)
        on_welcome = not visible
        if on_welcome and self._on_welcome_chrome is not True:
            self.qml_shell_controller.setCollapsed(True)
            self._on_welcome_chrome = True
        elif not on_welcome and self._on_welcome_chrome is not False:
            if self.width() >= AUTO_COLLAPSE_BELOW_WIDTH:
                self.qml_shell_controller.setCollapsed(False)
            self._on_welcome_chrome = False

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        new_width = event.size().width()
        on_welcome = self.router.current_route == PrimaryRoute.WELCOME
        if on_welcome and new_width >= AUTO_COLLAPSE_BELOW_WIDTH:
            self.qml_shell_controller._auto_low_width = False
        else:
            self.qml_shell_controller.on_window_width(new_width)
        self._resize_activity_scheduler.request()

    def closeEvent(self, event) -> None:
        # Re-entering the coordinated shutdown (session end, second close
        # click) must never restart work or veto the close again.
        if self._close_coordinated:
            event.accept()
            return
        self._close_coordinated = True
        bootstrap = getattr(self, "bootstrap", None)
        shutdown = getattr(bootstrap, "shutdown", None)
        if callable(shutdown):
            success = shutdown(timeout_ms=2000)
        elif bootstrap is not None and hasattr(bootstrap, "task_runner"):
            # Keep compatibility with lightweight test/application bootstrap
            # doubles that predate the coordinated shutdown method.
            success = bootstrap.task_runner.shutdown(timeout_ms=2000)
        else:
            success = True
        if not success:
            # Cancellation was requested for every task and decoder before
            # the bounded wait.  A worker that outlived the timeout must not
            # keep the visible window and event loop alive forever: record
            # the leftover task ids and end the application anyway.
            task_runner = getattr(bootstrap, "task_runner", None)
            log_event(
                "application.close_accepted_with_leftover_tasks",
                "Application close accepted after bounded shutdown wait; leftover tasks were cancelled",
                level="WARNING",
                active_tasks=sorted(
                    getattr(task_runner, "active_tasks", {}).keys()
                ) if task_runner is not None else [],
            )
        log_event("application.close_accepted", "Application close accepted", level="INFO")
        if self._ui_action_audit is not None:
            self._ui_action_audit.deleteLater()
        super().closeEvent(event)

