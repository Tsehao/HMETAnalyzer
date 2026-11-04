"""Primary Main Window of HMET Analyzer."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.application_icon import application_icon
from hmet_analyzer.app.bootstrap import ApplicationBootstrap
from hmet_analyzer.app.i18n import translate
from hmet_analyzer.app.navigation.responsive_policy import LayoutMode, ResponsivePolicy
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_GRID_SPACING,
    paint_analysis_grid,
)
from hmet_analyzer.app.widgets.analysis_shell import AnalysisLeftNavigation, Gemma4Panel
from hmet_analyzer.app.widgets.drawer_panel import DrawerCoordinator, DrawerPanel
from hmet_analyzer.app.widgets.footer_status import FooterStatus
from hmet_analyzer.app.widgets.primary_navigation_list import PrimaryNavigationList
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.secondary_tab_rail import SecondaryTabRail
from hmet_analyzer.app.widgets.top_navigation import TopNavigation
from hmet_analyzer.app.widgets.workspace_activity_bar import WorkspaceActivityBar
from hmet_analyzer.application.dto.current_results_export import (
    CurrentResultExportContext,
    CurrentResultKind,
)
from hmet_analyzer.infrastructure.v01.cancellation_adapter import V01CancellationBridge
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.infrastructure.logging.qt import install_ui_action_audit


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
    "resources": "确认当前 recording 的原厂/本地事件、视频与 AOI reference 文件存在；原厂事件无需先重算 IVT。",
    "event": "在事件检测页对该 recording 运行事件检测，或在事件源中选择一个已完成的结果",
    "source": "检查该 recording 的视频是否可读，或在同步页重新发布匹配结果",
    "aoi_reference": "在 AOI 库为所选 AOI 建立视觉 reference 并保存 anchor",
    "cuda": "检查 GPU/CUDA 环境或在设置中调整解码与推理设备",
}
_AOI_MAPPING_GATE_LABELS: dict[str, str] = {
    "resources": "资源门控",
    "event": "Event 输入门控",
    "source": "Source 视频门控",
    "aoi_reference": "AOI Reference 门控",
    "cuda": "CUDA 门控",
}


class _Page5GridBackdrop(QWidget):
    """Keep the active light Analysis page's grid continuous behind the dock."""

    GRID_SPACING = ANALYSIS_LIGHT_GRID_SPACING

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("page5LeftGridBackdrop")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._grid_origin = QPoint()

    def set_grid_origin(self, origin: QPoint) -> None:
        if self._grid_origin == origin:
            return
        self._grid_origin = QPoint(origin)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        paint_analysis_grid(painter, self.rect(), self._grid_origin)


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
        guidance = suggested or _AOI_MAPPING_GATE_DEFAULT_GUIDANCE.get(key, "")
        return _AOI_MAPPING_GATE_LABELS.get(key, key), guidance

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
        return gate("aoi_reference") if mentions_aoi else ("V3 输入门控", suggested)
    return "V3 输入门控", suggested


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
    lines = [f"阻拦门控：{gate_label}"]
    reason = " · ".join(part for part in (title, message) if part)
    if reason:
        lines.append(f"原因：{reason}")
    if code:
        lines.append(f"问题代码：{code}")
    lines.append(f"建议操作：{guidance or '请检查 V3 Mapping 输入后重新检查。'}")
    return "\n".join(lines)


class MainWindow(QMainWindow):
    """Main window shell incorporating 6 primary routes, responsive navigation, and drawers."""

    reserved_action_requested = Signal(str, object)

    # The navigation rail absorbed the former 12 px inset into its 68 px
    # width, so the workspace stack keeps its exact left position (0 + 68 + 10).
    ANALYSIS_WORKSPACE_LEFT_INSET = 0
    ANALYSIS_WORKSPACE_SPACING = 10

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
        self._analysis_navigation_reposition_pending = False
        self._project_open_pending = False
        self._close_coordinated = False
        self._current_results_export_cancellation = None
        self._current_results_export_progress_dialog = None

        self.setup_ui()
        self._report_startup_progress(0.85, "创建主窗口界面")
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
        self._report_startup_progress(0.95, "连接页面信号")
        self._ui_action_audit = install_ui_action_audit(self)
        self._install_workspace_click_filters()
        self._apply_initial_window_geometry()

        # Apply initial responsive layout mode based on initial size
        self.current_layout_mode = ResponsivePolicy.for_width(self.width())
        self._apply_layout_mode(self.current_layout_mode)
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
            layout_mode=self.current_layout_mode.value,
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

        root_layout = QVBoxLayout(central_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Top Navigation Bar
        self.top_nav = TopNavigation()
        root_layout.addWidget(self.top_nav)

        # 2. Main Middle Workspace Area (Horizontal: Left Drawer + Stacked Content + Tab Rail + Right Drawer)
        self.workspace_container = QWidget()
        self.workspace_container.setObjectName("workspaceContainer")
        self._page5_grid_backdrop = _Page5GridBackdrop(self.workspace_container)
        self._page5_grid_backdrop.setGeometry(self.workspace_container.rect())
        self._page5_grid_backdrop.lower()
        self._page5_grid_backdrop.hide()
        self.workspace_layout = QHBoxLayout(self.workspace_container)
        self.workspace_layout.setContentsMargins(0, 0, 0, 0)
        self.workspace_layout.setSpacing(0)

        # Analysis uses a fixed Page4-style left dock.  It remains a layout
        # member only while the Analysis route is active; other routes keep
        # their existing shell geometry.
        self.analysis_left_navigation = AnalysisLeftNavigation(
            self.bootstrap.language_manager,
            self.workspace_container,
        )
        self.analysis_left_navigation.hide()
        self.workspace_layout.addWidget(
            self.analysis_left_navigation,
            0,
            Qt.AlignmentFlag.AlignBottom,
        )

        # Central QStackedWidget containing primary workspace pages
        self.bootstrap.stack.setObjectName("primaryWorkspaceStack")
        self.workspace_layout.addWidget(self.bootstrap.stack, stretch=1)

        # Secondary Tab Rail (Right side bookmarks)
        self.tab_rail = SecondaryTabRail(self.workspace_container)
        self.tab_rail.hide()

        # Keep the shared assistant object and its existing service wiring for
        # compatibility, while omitting its visible rail from the application UI.
        self.gemma4_panel = Gemma4Panel(self.workspace_container)
        self.gemma4_panel.hide()

        # Floating drawers are children of the workspace, not layout members.
        self.left_drawer = DrawerPanel(
            title="Primary Menu",
            edge="left",
            parent=self.workspace_container,
        )
        self.right_drawer = DrawerPanel(
            title="Sub-Page Tabs",
            edge="right",
            parent=self.workspace_container,
        )
        self.left_navigation = PrimaryNavigationList()
        self.drawer_tab_rail = SecondaryTabRail()
        self.left_drawer.set_content(self.left_navigation)
        self.right_drawer.set_content(self.drawer_tab_rail)
        self._drawer_switcher = None

        # Drawer Coordinator enforcing mutual exclusion
        self.drawer_coordinator = DrawerCoordinator(self.left_drawer, self.right_drawer)

        root_layout.addWidget(self.workspace_container, stretch=1)

        # 3. Shared bottom workspace control.  It replaces the old split
        # progress indicator/footer pair with one reusable task surface.
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.setSizeGripEnabled(False)
        self.workspace_activity_bar = WorkspaceActivityBar()
        self.workspace_activity_bar.setMinimumWidth(520)
        self.status_bar.addWidget(self.workspace_activity_bar, 1)

        # Compatibility handles for existing integrations.  The visible
        # footer is now WorkspaceActivityBar; FooterStatus remains a hidden
        # legacy state mirror for callers that still inspect its old labels.
        self.global_task_indicator = self.workspace_activity_bar
        self.footer_status = FooterStatus()
        self.bootstrap.analysis_workspace.aoi_page.set_inline_mapping_progress_visible(False)

    def setup_connections(self) -> None:
        # Route requests from Top Navigation -> Router
        self.top_nav.route_requested.connect(self._request_primary_route)
        self.top_nav.current_results_export_requested.connect(
            self._on_current_results_export_requested
        )
        self.top_nav.toggle_left_drawer.connect(self.drawer_coordinator.toggle_left)
        self.top_nav.toggle_right_drawer.connect(self.drawer_coordinator.toggle_right)
        self.left_navigation.route_requested.connect(self._request_primary_route)
        self.tab_rail.tab_selected.connect(self._on_secondary_tab_selected)
        self.tab_rail.width_changed.connect(self._on_tab_rail_width_changed)
        self.drawer_tab_rail.tab_selected.connect(self._on_drawer_tab_selected)
        # The Statistics page reuses the shared Analysis dock.  Its non-
        # statistics entries must first leave the RESULTS primary route;
        # switching only the hidden AnalysisWorkspace stack would otherwise
        # leave Page9 visible and make the dock appear unresponsive.
        self.analysis_left_navigation.tab_selected.connect(
            self._on_analysis_dock_tab_selected
        )
        self.analysis_left_navigation.statistics_requested.connect(
            lambda: self._request_primary_route(PrimaryRoute.RESULTS)
        )
        self.gemma4_panel.width_changed.connect(self._on_gemma4_width_changed)

        # Router route_changed -> UI updates
        self.router.route_changed.connect(self._on_route_changed)
        self.router.route_blocked.connect(self._on_route_blocked)

        # State project_changed -> Top Nav label
        self.state.project_changed.connect(self._on_active_project_changed)
        self.state.project_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.state.recording_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )

        # Welcome page buttons
        self.bootstrap.welcome_page.create_requested.connect(
            self._show_create_project
        )
        self.bootstrap.welcome_page.open_requested.connect(
            self._open_existing_project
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
        self.bootstrap.analysis_controller.task_state_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.analysis_controller.step_states_updated.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.analysis_controller.error_occurred.connect(
            lambda error: self.status_bar.showMessage(
                f"{error.title}: {error.message}"
            )
        )
        self.bootstrap.analysis_workspace.secondary_tabs_changed.connect(
            self._refresh_current_secondary_tabs
        )
        self.bootstrap.analysis_workspace.sub_page_changed.connect(
            lambda _index: self._schedule_analysis_navigation_position()
        )
        self.bootstrap.analysis_workspace.sub_page_changed.connect(
            lambda _index: self._refresh_current_results_export_button()
        )
        self.bootstrap.analysis_workspace.event_detection_page.visual_event_combo.currentIndexChanged.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.sync_preview_controller.gaze_transfer_state_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.analysis_workspace.sync_preview_page.subject_selected.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        for signal_name in (
            "gaze_transfer_started",
            "gaze_transfer_finished",
            "gaze_transfer_cancelled",
            "gaze_transfer_error",
            "alignment_started",
            "alignment_finished",
            "alignment_cancelled",
            "alignment_error",
        ):
            signal = getattr(self.bootstrap.sync_preview_controller, signal_name, None)
            if signal is not None:
                signal.connect(lambda *_args: self._refresh_current_results_export_button())
        epoch_controller = self.bootstrap.epoch_labeling_controller
        epoch_controller.section_revision_loaded.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        epoch_controller.save_state_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        epoch_page = self.bootstrap.analysis_workspace.epoch_labeling_page
        epoch_page.analysis_source_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        epoch_page.recording_selected.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        epoch_page.draft_state_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        review_page = self.bootstrap.analysis_workspace.aoi_review_page
        aoi_page = self.bootstrap.analysis_workspace.aoi_page
        aoi_page.recording_selected.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        aoi_page.analysis_source_changed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        review_page.recording_selected.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        review_page.review_version_selected.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.review_controller.review_session_summary_loaded.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.review_controller.review_version_history_loaded.connect(
            lambda *_args: self._refresh_current_results_export_button()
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
        self.bootstrap.aoi_controller.fixation_attribution_started.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.aoi_controller.fixation_attribution_completed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.aoi_controller.fixation_attribution_failed.connect(
            lambda *_args: self._refresh_current_results_export_button()
        )
        self.bootstrap.aoi_controller.fixation_attribution_cancelled.connect(
            lambda *_args: self._refresh_current_results_export_button()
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

        self._refresh_current_results_export_button()

    def _current_results_export_context(self) -> CurrentResultExportContext | None:
        """Capture the active page's immutable result identity for export."""
        project_id = str(self.state.active_project_id or "").strip()
        workspace = self.bootstrap.analysis_workspace
        index = workspace.stack.currentIndex()
        if not project_id:
            return None

        if index == 1:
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

        if index == 2:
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

        if index == 7:
            # AOI results are exported from the Mapping review page only; the
            # adapter enables it once the shown version is fully reviewed and
            # published.
            review_page = workspace.aoi_review_page
            recording_id = str(review_page._page6_current_recording_id or "").strip()
            source_id = review_page.analysis_source_id_for_recording(
                recording_id
            ) if recording_id else ""
            summary = review_page.review_operation_panel.settlement_panel.summary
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

        if index == 6:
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
            summary = review_page.review_operation_panel.settlement_panel.summary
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
            getattr(page, "_selected_subject_id", None),
            getattr(page, "_active_recording_id", None),
            getattr(self.bootstrap.sync_preview_controller, "_active_recording_id", None),
            self.state.active_recording_id,
        ):
            value = str(candidate or "").strip()
            if value and value != "—":
                return value
        return ""

    def _refresh_current_results_export_button(self) -> None:
        if not hasattr(self, "top_nav"):
            return
        workspace = getattr(self.bootstrap, "analysis_workspace", None)
        index = workspace.stack.currentIndex() if workspace is not None else -1
        supported_page = index in {1, 2, 3, 6, 7}
        visible = (
            self.router.current_route == PrimaryRoute.ANALYSIS
            and supported_page
        )
        if not visible:
            self.top_nav.set_current_results_export_state(
                visible=False, enabled=False, tooltip="无可以导出项"
            )
            return
        if index == 3:
            # AOI definition has no exportable result of its own.
            self.top_nav.set_current_results_export_state(
                visible=True,
                enabled=False,
                tooltip="AOI 定义页不导出结果\n请在 Mapping 审核页完成审核后导出",
            )
            return
        service = getattr(self.bootstrap, "current_results_export_service", None)
        context = self._current_results_export_context()
        availability = service.inspect(context) if service is not None and context else None
        enabled = bool(availability and availability.available)
        tooltip = "可导出当前计算结果" if enabled else (
            "无可以导出项"
            + (
                f"\n{availability.reason}"
                if availability is not None and availability.reason
                else ""
            )
        )
        if self._current_results_export_cancellation is not None:
            enabled = False
            tooltip = "正在导出当前计算结果…"
        self.top_nav.set_current_results_export_state(
            visible=True, enabled=enabled, tooltip=tooltip
        )

    def _on_current_results_export_requested(self) -> None:
        service = getattr(self.bootstrap, "current_results_export_service", None)
        context = self._current_results_export_context()
        if service is None or context is None:
            self._refresh_current_results_export_button()
            return
        availability = service.inspect(context)
        snapshot = availability.snapshot
        if not availability.available or snapshot is None:
            self._refresh_current_results_export_button()
            return
        default_path = str(Path(snapshot.file_stem + ".csv"))
        selected_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出当前计算结果",
            default_path,
            "CSV 文件 (*.csv)",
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
                "确认覆盖",
                f"文件已存在，是否覆盖？\n{target}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            overwrite_confirmed = True

        cancellation = V01CancellationBridge()
        progress = QProgressDialog(
            "正在导出当前计算结果…",
            "取消",
            0,
            0,
            self,
        )
        progress.setWindowTitle("导出当前计算结果")
        progress.setObjectName("currentResultsExportProgressDialog")
        progress.setMinimumWidth(360)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.canceled.connect(cancellation.request_cancel)
        self._current_results_export_cancellation = cancellation
        self._current_results_export_progress_dialog = progress
        self._refresh_current_results_export_button()
        progress.show()

        def close_progress() -> None:
            dialog = self._current_results_export_progress_dialog
            if dialog is not None:
                dialog.close()
                dialog.deleteLater()
            self._current_results_export_progress_dialog = None
            self._current_results_export_cancellation = None
            self._refresh_current_results_export_button()

        def succeeded(_task_id: str, receipt: object) -> None:
            close_progress()
            QMessageBox.information(
                self,
                "导出完成",
                f"已导出 {getattr(receipt, 'row_count', 0):,} 条逐样本记录。\n"
                f"{getattr(receipt, 'output_path', str(target))}",
            )

        def failed(_task_id: str, error: object) -> None:
            close_progress()
            title = str(getattr(error, "title", "导出失败") or "导出失败")
            message = str(getattr(error, "message", "当前结果无法导出") or "当前结果无法导出")
            QMessageBox.critical(self, title, message)

        def cancelled(_task_id: str) -> None:
            close_progress()
            self.status_bar.showMessage("已取消导出当前计算结果", 5000)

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
            QMessageBox.critical(self, "导出失败", str(error))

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
            "Unsaved settings",
            "You have unsaved setting changes. Apply them before leaving?",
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
        self.bootstrap.language_manager.apply_to(self.top_nav)
        self.bootstrap.language_manager.apply_to(self.footer_status)
        route_name = translate(
            self.router.current_route.capitalize(), self.bootstrap.language_manager.language
        )
        self.workspace_activity_bar.set_workspace(
            route_name,
            prefix=translate("Workspace", self.bootstrap.language_manager.language),
        )
        self.status_bar.clearMessage()
        self._refresh_current_secondary_tabs()
        self._translate_secondary_rail_labels()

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
        analysis.external_camera_page.save_requested.connect(
            lambda payload: self._emit_reserved_action(
                "analysis.external_camera.save_config", payload
            )
        )
        analysis.external_camera_page.external_video_requested.connect(
            lambda: self._emit_reserved_action(
                "analysis.external_camera.select_video", None
            )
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
            f"功能接口已预留：{action_id}（尚未接入后端）", 5000
        )

    def _open_photo_aoi_dialog(self) -> None:
        """Open a controller-backed photo editor for the active project context."""
        from hmet_analyzer.app.pages.analysis.aoi_photo_dialog import AoiPhotoDialog

        aoi_page = self.bootstrap.analysis_workspace.aoi_page
        recordings, current_recording_id = aoi_page.photo_dialog_context()
        project_context = self.bootstrap.project_context.current_context
        if project_context is None:
            QMessageBox.warning(
                self,
                "照片 AOI",
                "请先打开一个现有项目，再编辑照片 AOI。",
            )
            return
        recording_id = str(
            current_recording_id or project_context.recording_id or ""
        ).strip()
        if not recording_id:
            QMessageBox.warning(
                self,
                "照片 AOI",
                "请先选择当前 recording，再编辑照片 AOI。",
            )
            return
        selection_page = self.bootstrap.project_workspace.project_selection_page
        project_path = selection_page.project_path_for_id(project_context.project_id)
        if project_path is None or not project_path.is_dir():
            QMessageBox.warning(
                self,
                "照片 AOI",
                "无法解析当前项目的实际目录，照片草稿未启动。",
            )
            return
        available_recording_ids = tuple(
            dict.fromkeys(
                str(getattr(recording, "recording_id", "")).strip()
                for recording in recordings
                if str(getattr(recording, "recording_id", "")).strip()
            )
        )
        dialog = AoiPhotoDialog(recordings, recording_id, self)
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
            f"\u7167\u7247 AOI \u5df2\u4fdd\u5b58\uff0c\u4f46\u4e34\u65f6\u8349\u7a3f\u6e05\u7406\u5931\u8d25\uff1a{message}", 15000
        )
    def _install_workspace_click_filters(self) -> None:
        """Allow a click in the work area to dismiss either narrow-screen drawer."""
        targets = [self.workspace_container, self.bootstrap.stack]
        targets.extend(self.bootstrap.stack.findChildren(QWidget))
        self._workspace_click_targets = targets
        for target in targets:
            target.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:
        # PySide can deliver non-QEvent payloads during teardown/layout
        # bookkeeping. They are not actionable input events.
        if not isinstance(event, QEvent):
            return False
        is_navigation_reference = isinstance(watched, QWidget) and watched.objectName() in {
            "eventPage5RecordingsCard",
            "aoiPage6RecordingsCard",
            "page7RecordingsCard",
            "page10RecordingsCard",
        }
        if (
            event.type() == QEvent.Type.Resize
            and not self.analysis_left_navigation.isHidden()
            and (watched is self.workspace_container or is_navigation_reference)
        ):
            # The page can adjust its reference card after the window and
            # workspace have already resized (for example, Page5 clamps its
            # cards to the final scroll viewport height). Reposition after
            # that card's own layout has settled as well.
            self._schedule_analysis_navigation_position()
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and (self.left_drawer.isVisible() or self.right_drawer.isVisible())
        ):
            self.drawer_coordinator.close_all()
        return super().eventFilter(watched, event)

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
        self.bootstrap.welcome_page.set_project_opening(True, stage_text="正在解析项目路径…")
        self.status_bar.showMessage("正在打开项目…")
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
            self.status_bar.showMessage(event.stage_text or "正在打开项目…")
        elif event.kind == "finished" and not event.success:
            message = event.error_message or "打开项目失败。"
            self.status_bar.showMessage(f"无法打开项目：{message}")
            self._finish_welcome_project_open(clear_status=False)

    def _on_welcome_project_opened(self, project_path: Path) -> None:
        if not self._project_open_pending:
            return
        self.bootstrap.welcome_page.remember_opened_project(project_path)
        self._finish_welcome_project_open()

    def _on_welcome_project_open_failed(self, _task_id: str, _error: object) -> None:
        if self._project_open_pending:
            self._finish_welcome_project_open()

    def _finish_welcome_project_open(self, *, clear_status: bool = True) -> None:
        self._project_open_pending = False
        self.bootstrap.welcome_page.set_project_opening(False)
        if clear_status:
            self.status_bar.clearMessage()

    def _on_project_task_state(self, _task_id: str, state) -> None:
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
            if not self._tracking_active:
                self.workspace_activity_bar.set_idle(_task_id)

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
                f"同步事件链路：transfer {transfer_run_id or '—'} · "
                f"alignment {alignment_id or '—'} · "
                f"projection {event_projection_id or event_run_id or '—'}"
            )
        else:
            event_label = f"原生 Event run：{event_run_id or '—'}"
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
                "顶部 Event 选择仅用于视频预览，不改变本次 V3 Mapping 输入。",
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
                    role = str(item.get("role", "") or "").strip() or "资源"
                    detail = str(item.get("detail", "") or "").strip()
                    missing_lines.append(f"Missing：{role}: {detail}")
                else:
                    missing_lines.append(f"Missing：{item}")
        else:
            missing_lines = ["Missing：无"]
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
                "顶部 Event 选择仅用于视频预览，不改变本次 V3 Mapping 输入。",
            )
        )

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
        label_map = getattr(page, "_recording_label_by_id", None) or {}
        labels = [str(label_map.get(rid, rid)).strip() for rid in selected]
        if len(labels) == 1:
            return labels[0] or None
        shown = "、".join(labels[:3]) + ("…" if len(labels) > 3 else "")
        return f"批量 {len(labels)} 条录制：{shown}"

    def _humanize_mapping_stage(self, stage: str) -> str:
        """Render recording keys inside stage text as batch labels."""
        page = self.bootstrap.analysis_workspace.aoi_page
        label_map = getattr(page, "_recording_label_by_id", None) or {}
        text = str(stage or "")
        for rid, label in label_map.items():
            if rid and rid in text and label:
                text = text.replace(rid, label)
        return text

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
        self.status_bar.clearMessage()
        self.workspace_activity_bar.start_task(
            self._aoi_mapping_task_id,
            workspace=self._current_workspace_name(),
            message="正在运行",
            progress=0,
            status="running",
            project_name=self._current_project_name(),
            recording_label=self._aoi_mapping_recording_label,
            details=(
                self._aoi_mapping_input_details
                or "YOLO V3 · CUDA · 使用 AOI Library 解析后的 source、Event lineage 与 AOI reference"
            ),
        )
        self._set_footer_state("running")

    def _on_aoi_mapping_progress(self, percent: int, stage: str) -> None:
        """Keep the shared task row in sync with AOI controller progress."""
        task_id = self._aoi_mapping_task_id
        if not task_id:
            return
        value = max(0, min(100, int(percent)))
        value = max(self._aoi_mapping_last_progress, value)
        self._aoi_mapping_last_progress = value
        stage_label = self._format_aoi_mapping_stage(self._humanize_mapping_stage(stage))
        self.workspace_activity_bar.update_task(
            task_id,
            workspace=self._current_workspace_name(),
            message=stage_label,
            progress=value,
            status="cancelling" if str(stage).upper() == "CANCELLING" else "running",
            project_name=self._current_project_name(),
            recording_label=self._aoi_mapping_recording_label,
            details=(
                f"{self._aoi_mapping_input_details}\n\n"
                f"当前阶段：{stage_label} · {value}%"
                if self._aoi_mapping_input_details
                else f"{self._aoi_mapping_recording_label or '当前 recording'} · {stage_label} · {value}%"
            ),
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
        summary = f"运行完成 · fixation {fixation_count} · 候选 {candidate_count}"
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
                f"{self._aoi_mapping_input_details}\n\n"
                f"运行结果：{getattr(result, 'message', '') or summary}"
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
        message = str(getattr(error, "message", error) or "运行失败")
        self.workspace_activity_bar.fail_task(
            self._aoi_mapping_task_id,
            message="运行失败",
            details=(
                f"{self._aoi_mapping_input_details}\n\n运行错误：{message}"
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
            message="已取消",
        )
        if self._aoi_mapping_input_details:
            self.workspace_activity_bar.update_task(
                self._aoi_mapping_task_id,
                details=f"{self._aoi_mapping_input_details}\n\n运行已取消。",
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
            or "运行失败"
        )
        prefix = f"录制 {rec_label} · " if rec_label else ""
        self.workspace_activity_bar.fail_task(
            task_id,
            message=f"{prefix}运行失败",
            details=(
                f"{self._aoi_mapping_input_details}\n\n{prefix}运行错误：{message}"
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
            message="批量运行结束",
        )
        self._aoi_mapping_task_id = None
        self._aoi_mapping_recording_id = None
        self._aoi_mapping_recording_label = None
        self._aoi_mapping_last_progress = 0
        self._set_footer_state("idle")

    @staticmethod
    def _format_aoi_mapping_stage(stage: str) -> str:
        labels = {
            "INITIALIZING_MODELS": "初始化 YOLO V3 模型",
            "PREPARING_INPUTS": "检查 V3 输入",
            "MATERIALIZING_NATIVE_EVENTS": "读取已固定的 Event 输入",
            "SEGMENTING_FIXATIONS": "处理 fixation 候选帧",
            "ASSOCIATING_CANDIDATES": "整理 fixation 候选",
            "P0_PREPARING_INPUTS": "准备输入数据与 AOI 库",
            "P1_SELECTING_FRAMES": "P1：挑选代表性候选帧",
            "P2_EXTRACTING_ROIS": "P2：提取注视区域 ROI",
            "P3_SEGMENTING_MASKS": "P3：生成候选掩码",
            "P4_REGION_HYPOTHESES": "P4：构建候选区域并筛选 P4S",
            "P5C_DINO_RETRIEVAL": "P5C：DINOv2 特征检索",
            "P5V_LIGHTGLUE_VERIFICATION": "P5V：LightGlue 几何配准校验",
            "P6_EVIDENCE_FUSION": "P6：帧级多源证据融合",
            "P7_DECISION": "P7：Fixation 最终裁决",
            "EXPORTING_PHASE8_RESULTS": "P8：导出汇总表",
            "P8_FINALIZING": "P8：保存结果与导出汇总",
            "CANCELLING": "正在取消",
            "COMPLETED": "运行完成",
        }
        raw = str(stage).strip()
        if ":" in raw:
            prefix, key = (part.strip() for part in raw.split(":", 1))
            return f"{labels.get(key, key.replace('_', ' ').title())} · {prefix}"
        return labels.get(raw, raw.replace("_", " ").title())

    def _current_workspace_name(self) -> str:
        return translate(
            self.router.current_route.capitalize(),
            self.bootstrap.language_manager.language,
        )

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
        """Mirror legacy footer state while updating the visible shared bar."""
        self.footer_status.set_state(state)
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
            message="Review 修订准备中",
            progress=0,
            status="running",
            project_name=context.name if context is not None else None,
            recording_label=recording_id or None,
            details="正在冻结待处理修订并启动重 mapping",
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
            getattr(progress, "message", "") or "Review 修订正在执行"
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
                message="当前 recording 完成，继续处理下一项",
                status="running",
                details="Review 批次仍在执行 · 等待下一个 recording",
            )
            self._set_footer_state("running")
            return
        if status == "completed":
            self.workspace_activity_bar.finish_task(
                task_id,
                message="Review 重 mapping 完成",
                progress=100,
                status="idle",
                details="新的 mapping version 已提交",
            )
            self._set_footer_state("idle")
        else:
            self.workspace_activity_bar.fail_task(
                task_id,
                message="Review 重 mapping 未完成",
                details=f"批次状态：{status or 'unknown'}",
            )
            self._set_footer_state("error")
        self._review_batch_footer_task_id = None

    def _on_review_batch_cancelled_for_footer(self, _task_id: str) -> None:
        """Keep cancellation visible in the shared footer."""
        task_id = self._review_batch_footer_task_id
        if not task_id:
            return
        self.workspace_activity_bar.cancel_task(task_id, message="Review 重 mapping 已取消")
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
            or "Review 重 mapping 失败"
        )
        self.workspace_activity_bar.fail_task(
            task_id,
            message="Review 重 mapping 失败",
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
            workspace="同步",
            message="正在执行视频时序特征对齐…",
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
        if stage == "构建分析源" and completed == 0:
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
        conf_str = f"（置信度 {conf * 100:.1f}%）" if conf is not None else ""
        if status in {"ok", "accepted", "completed"}:
            self._finish_sync_task(
                task_id,
                message=f"时序对齐计算完成{conf_str}，请点击确认以应用",
            )
        elif status == "ambiguous":
            # An ambiguous alignment is a manual-confirmation state: it must
            # survive later batch receipts (they are bookkeeping only).
            self._fail_sync_task(
                task_id,
                message=f"时序对齐需人工确认{conf_str}，请在 Review 中核对该配对",
                warning=True,
            )
        elif status in {"unavailable", "warning", "insufficient_data"}:
            reason = str(getattr(result, "ambiguity_reason", "") or getattr(result, "unavailable_reason", "") or status)
            self._fail_sync_task(
                task_id,
                message=f"时序对齐不可用：{reason}",
                warning=True,
            )
        else:
            self._fail_sync_task(
                task_id,
                message=f"时序对齐失败：{status or '未返回有效状态'}",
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
            self._cancel_sync_task(task_id, message=f"对齐已取消 · {success}/{total} 计算完成")
        elif status == "failed":
            self._fail_sync_task(task_id, message=f"对齐计算失败 · 0/{total} 完成")
        elif status == "partial":
            self._fail_sync_task(task_id, message=f"对齐部分完成 · {success}/{total} 完成，请查看录制详情", warning=True)
        else:
            self._finish_sync_task(task_id, message=f"对齐计算完成 · {success}/{total} 完成，请选择对应录制并点击确认")

    def _on_sync_alignment_cancelled(self, task_id: str) -> None:
        signal_id = str(task_id or "").strip()
        active_id = self._sync_alignment_task_id
        if active_id and signal_id and active_id != signal_id:
            return
        resolved_id = active_id or signal_id
        if active_id == resolved_id:
            self._sync_alignment_task_id = None
        self._cancel_sync_task(resolved_id, message="时序对齐已取消")

    def _on_sync_alignment_error(self, error: object) -> None:
        task_id = self._sync_alignment_task_id
        self._sync_alignment_task_id = None
        if not task_id:
            return
        msg = str(getattr(error, "message", error) or "时序对齐失败")
        self._fail_sync_task(task_id, message=f"时序对齐失败：{msg}")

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
            workspace="同步",
            message="正在执行外部注视转移…",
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
            message = "外部注视转移完成"
            try:
                message += f" · {int(count or 0):,} 个有效样本"
            except (TypeError, ValueError, OverflowError):
                pass
            self._finish_sync_task(task_id, message=message)
        elif status == "unavailable":
            reason = str(
                self._sync_result_field(result, "unavailable_reason", "映射运行环境不可用")
                or "映射运行环境不可用"
            )
            self._fail_sync_task(
                task_id,
                message=f"外部注视转移不可用：{reason}",
                warning=True,
            )
        elif status == "cancelled":
            self._cancel_sync_task(task_id, message="外部注视转移已取消")
        else:
            self._fail_sync_task(
                task_id,
                message=f"外部注视转移失败：{status or '未返回有效状态'}",
            )

    def _on_sync_gaze_transfer_cancelled(self, task_id: str) -> None:
        signal_id = str(task_id or "").strip()
        active_id = self._sync_gaze_transfer_task_id
        if active_id and signal_id and active_id != signal_id:
            return
        resolved_id = active_id or signal_id
        if active_id == resolved_id:
            self._sync_gaze_transfer_task_id = None
        self._cancel_sync_task(resolved_id, message="外部注视转移已取消")

    def _on_sync_gaze_transfer_error(self, error: object) -> None:
        task_id = self._sync_gaze_transfer_task_id
        self._sync_gaze_transfer_task_id = None
        if not task_id:
            return
        message = str(getattr(error, "message", error) or "注视转移失败")
        self._fail_sync_task(task_id, message=f"外部注视转移失败：{message}")

    def _on_sync_dataset_saved(self, result: object) -> None:
        task_id = self._sync_dataset_save_task_id
        self._sync_dataset_save_task_id = None
        if not task_id:
            return
        status = str(self._sync_result_field(result, "status", "") or "").strip().casefold()
        ready = self._sync_result_field(result, "ready", None)
        if status in {"success", "ready", "completed", "complete", "ok"} and ready is not False:
            source_id = str(self._sync_result_field(result, "source_id", "") or "").strip()
            message = "外部完整分析源已就绪"
            if source_id:
                message += f" · {source_id}"
            self._finish_sync_task(task_id, message=message)
        elif status in {"unavailable", "blocked", "sync_qa_blocked"} or ready is False:
            reason = str(
                self._sync_result_field(result, "unavailable_reason", "外部完整分析源未就绪")
                or "外部完整分析源未就绪"
            )
            self._fail_sync_task(
                task_id,
                message=f"外部完整分析源未就绪：{reason}",
                warning=True,
            )
        else:
            self._fail_sync_task(
                task_id,
                message=f"外部完整分析源发布失败：{status or '未返回有效状态'}",
            )

    def _on_sync_dataset_save_error(self, error: object) -> None:
        task_id = self._sync_dataset_save_task_id
        self._sync_dataset_save_task_id = None
        if not task_id:
            # Preflight errors happen before a shared task exists. The Sync
            # page already renders their structured message locally.
            return
        message = str(getattr(error, "message", error) or "保存外部完整分析源失败")
        self._fail_sync_task(task_id, message=f"外部完整分析源发布失败：{message}")

    def _on_active_project_changed(self, project_id: str | None) -> None:
        context = self.bootstrap.project_context.current_context
        name = context.name if project_id and context is not None else None
        self.footer_status.set_project_name(name)
        self.workspace_activity_bar.set_project_name(name)
        self.top_nav.set_creation_mode(
            self.router.current_route == PrimaryRoute.PROJECT and not project_id
        )

    def _on_project_deleted(self, project_id: str) -> None:
        selection_page = self.bootstrap.project_workspace.project_selection_page
        project_path = selection_page.project_path_for_id(project_id)
        if project_path is not None:
            self.bootstrap.welcome_page.forget_project_path(project_path)
        self.status_bar.showMessage("项目已删除，项目列表已更新。", 5000)

    def _on_route_blocked(self, _route: str, reason: str) -> None:
        """Restore shell navigation state and show the guard reason."""
        log_event(
            "ui.route_blocked_message",
            "Route guard message displayed",
            level="WARNING",
            route=_route,
            reason=reason,
        )
        self.top_nav.set_active_route(self.router.current_route)
        self.left_navigation.set_active_route(self.router.current_route)
        self.status_bar.showMessage(reason)

    def _on_route_changed(self, old_route: str, new_route: str) -> None:
        route_enum = PrimaryRoute(new_route)
        creating_project = route_enum == PrimaryRoute.PROJECT and not self.state.active_project_id
        self._set_welcome_chrome_visible(
            route_enum != PrimaryRoute.WELCOME and not creating_project
        )
        self.top_nav.set_active_route(route_enum)
        self.left_navigation.set_active_route(route_enum)
        self.workspace_activity_bar.set_workspace(
            translate(new_route.capitalize(), self.bootstrap.language_manager.language),
            prefix=translate("Workspace", self.bootstrap.language_manager.language),
        )
        self.status_bar.clearMessage()
        self.top_nav.set_creation_mode(creating_project)

        workspaces = {
            PrimaryRoute.PROJECT: self.bootstrap.project_workspace,
            PrimaryRoute.ANALYSIS: self.bootstrap.analysis_workspace,
            PrimaryRoute.REVIEW: self.bootstrap.review_workspace,
            PrimaryRoute.RESULTS: self.bootstrap.results_workspace,
            PrimaryRoute.SETTINGS: self.bootstrap.settings_workspace,
        }
        workspace = (
            workspaces.get(route_enum)
            if route_enum in {PrimaryRoute.ANALYSIS}
            or (route_enum is PrimaryRoute.PROJECT and self.state.active_project_id)
            else None
        )
        if workspace is not None:
            is_project = route_enum == PrimaryRoute.PROJECT
            self._update_workspace_right_inset()
            is_analysis = route_enum == PrimaryRoute.ANALYSIS
            for rail in (self.tab_rail, self.drawer_tab_rail):
                if (
                    rail.property("analysisRail") != is_analysis
                    or rail.property("projectRail") != is_project
                ):
                    rail.setProperty("analysisRail", is_analysis)
                    rail.setProperty("projectRail", is_project)
                    rail.style().unpolish(rail)
                    rail.style().polish(rail)
            # Analysis uses a floating process bookmark: compact by default,
            # readable while the pointer is over it.  Settings renders its own
            # left category navigation and no longer participates in the
            # right-side tab rail at all.
            self.tab_rail.set_persistent_expanded(False)
            self.drawer_tab_rail.set_persistent_expanded(False)
            self.tab_rail.set_compact_labels(False)
            self.drawer_tab_rail.set_compact_labels(False)
            tabs = workspace.get_secondary_tabs_config()
            self._drawer_switcher = workspace.switch_sub_page
            rebuilt_main = self.tab_rail.set_tabs(tabs)
            rebuilt_drawer = self.drawer_tab_rail.set_tabs(tabs)
            if rebuilt_main or rebuilt_drawer:
                self._translate_secondary_rail_labels()
            self.tab_rail.set_hover_expand_enabled(is_analysis)
            self.drawer_tab_rail.set_hover_expand_enabled(False)
        elif route_enum in {PrimaryRoute.RESULTS, PrimaryRoute.SETTINGS}:
            # RESULTS shares the Analysis left dock and hides the secondary rail;
            # SETTINGS renders its own left navigation.  Both keep any existing
            # Analysis rail buttons cached to avoid a costly teardown/rebuild
            # when returning to Analysis.
            self._update_workspace_right_inset()
            self._drawer_switcher = None
        else:
            self._update_workspace_right_inset()
            for rail in (self.tab_rail, self.drawer_tab_rail):
                if (
                    rail.property("analysisRail")
                    or rail.property("settingsRail")
                    or rail.property("projectRail")
                ):
                    rail.setProperty("analysisRail", False)
                    rail.setProperty("settingsRail", False)
                    rail.setProperty("projectRail", False)
                    rail.style().unpolish(rail)
                    rail.style().polish(rail)
            self.tab_rail.set_compact_labels(True)
            self.drawer_tab_rail.set_compact_labels(True)
            self.tab_rail.set_persistent_expanded(False)
            self.drawer_tab_rail.set_persistent_expanded(False)
            self.tab_rail.set_hover_expand_enabled(False)
            self.drawer_tab_rail.set_hover_expand_enabled(False)
            self._drawer_switcher = None
            self.tab_rail.set_tabs([])
            self.drawer_tab_rail.set_tabs([])

        self._configure_analysis_shell(route_enum)

        # Analysis provides contextual secondary navigation; Settings and
        # Results render their own navigation surfaces.
        if workspace is None or creating_project:
            self._drawer_switcher = None
            self.top_nav.set_secondary_available(False)
            self.tab_rail.hide()
        else:
            self.top_nav.set_secondary_available(route_enum is PrimaryRoute.PROJECT)
            if route_enum in {PrimaryRoute.ANALYSIS, PrimaryRoute.SETTINGS, PrimaryRoute.RESULTS}:
                self.tab_rail.hide()
            elif self.current_layout_mode != LayoutMode.DRAWER:
                self.tab_rail.show()
                self._position_tab_rail()
                self._update_workspace_right_inset()


        # Auto-close drawers on navigation
        self.drawer_coordinator.close_all()

        # Page3 uses the same fixed Summary top-navigation component rather
        # than creating a second, page-local menu.
        self._on_project_workspace_subpage_changed(
            self.bootstrap.project_workspace.stack.currentIndex()
        )
        self._refresh_current_results_export_button()

    def _is_project_selection_surface(self) -> bool:
        workspace = self.bootstrap.project_workspace
        return (
            self.router.current_route == PrimaryRoute.PROJECT
            and workspace.stack.currentWidget() is workspace.project_selection_page
        )

    def _on_project_workspace_subpage_changed(self, _index: int) -> None:
        """Switch shell chrome when the Page3 selector is active."""
        if self._is_project_selection_surface():
            self._set_welcome_chrome_visible(True)
            self.top_nav.set_creation_mode(False)
            self.top_nav.set_analysis_reference_mode(True, card_surface=False)
            self.tab_rail.hide()
            self.top_nav.set_secondary_available(False)
            self._update_workspace_right_inset()
            return

        if self.router.current_route != PrimaryRoute.PROJECT:
            return

        creating_project = not self.state.active_project_id
        self._set_welcome_chrome_visible(not creating_project)
        self.top_nav.set_creation_mode(creating_project)
        if creating_project:
            self.tab_rail.hide()
            self.top_nav.set_secondary_available(False)
        else:
            self.top_nav.set_secondary_available(True)
            self.tab_rail.show()
            self._position_tab_rail()
        self._update_workspace_right_inset()

    def _set_welcome_chrome_visible(self, visible: bool) -> None:
        """Keep the launch page visually separate from the project workspace."""
        self.top_nav.setVisible(visible)
        self.status_bar.setVisible(visible)

    def _configure_analysis_shell(self, route: PrimaryRoute) -> None:
        """Keep the shared Analysis shell on Analysis and Statistics routes."""
        is_analysis_shell = route in {PrimaryRoute.ANALYSIS, PrimaryRoute.RESULTS}
        self.top_nav.set_analysis_reference_mode(
            route == PrimaryRoute.ANALYSIS or self._is_project_selection_surface(),
            card_surface=route == PrimaryRoute.ANALYSIS,
        )
        if is_analysis_shell:
            was_visible = not self.analysis_left_navigation.isHidden()
            self.analysis_left_navigation.show()
            # The AI rail is currently disabled across all routes.  Retain the
            # shared widget and backend connections without showing its chrome.
            self.gemma4_panel.hide()
            self.tab_rail.hide()
            # The Page5 reference grid uses a 12 px outer inset, a 56 px dock
            # and a 10 px gutter, placing the first workspace card at x=78.
            self._set_analysis_workspace_geometry()
            self._position_analysis_navigation()
            self._schedule_analysis_navigation_position()
            self.analysis_left_navigation.set_active_index(
                self.bootstrap.analysis_workspace.stack.currentIndex()
                if route == PrimaryRoute.ANALYSIS
                else None,
                animated=was_visible,
            )
            self._position_gemma_panel()
            self._sync_page5_navigation_backdrop()
            return

        self._sync_page5_navigation_backdrop()
        self.analysis_left_navigation.hide()
        self.gemma4_panel.hide()
        self.workspace_layout.setContentsMargins(0, 0, 0, 0)
        self.workspace_layout.setSpacing(0)

    def _position_gemma_panel(self) -> None:
        """Keep Gemma4 anchored with a clean compact floating surface."""
        if self.gemma4_panel.isHidden():
            return
        panel_height = max(0, self.workspace_container.height() - 12)
        target_x = self.workspace_container.width() - self.gemma4_panel.width() - 12
        target_y = 12
        if (
            self.gemma4_panel.height() != panel_height
            or self.gemma4_panel.x() != target_x
            or self.gemma4_panel.y() != target_y
        ):
            self.gemma4_panel.resize(self.gemma4_panel.width(), panel_height)
            self.gemma4_panel.move(target_x, target_y)
        self.gemma4_panel.raise_()
        self.gemma4_panel.set_surface_height(None)

    def _position_analysis_navigation(self) -> None:
        """Anchor the opaque analysis rail across the workspace height.

        The rail runs continuously from below the top navigation down to the
        status bar: the dock fills the workspace container and its surface is
        never shortened by page content any more.
        """
        self._sync_page5_navigation_backdrop()
        if self.analysis_left_navigation.isHidden():
            return
        outer_height = max(0, self.workspace_container.height())
        if self.analysis_left_navigation.height() != outer_height:
            self.analysis_left_navigation.setFixedHeight(outer_height)
            self.workspace_layout.activate()
            # Activating the layout can move the bottom-aligned dock after its
            # old global origin was read by this pass. Recompute the surface
            # inset only after the new dock geometry has been delivered.
            self._schedule_analysis_navigation_position()
            return
        self.analysis_left_navigation.set_surface_top_offset(0)
        self.analysis_left_navigation.set_surface_height(None)

    def _sync_page5_navigation_backdrop(self) -> None:
        """Extend the active light Analysis or Results grid behind the dock."""
        route = self.router.current_route
        page = self._current_analysis_light_page()
        light_grid_active = (
            route in {PrimaryRoute.ANALYSIS, PrimaryRoute.RESULTS}
            and page is not None
            and (
                (
                    route is PrimaryRoute.ANALYSIS
                    and page.objectName() == "eventDetectionPage"
                )
                or bool(page.property("analysisLightTheme"))
            )
        )
        stack = self.bootstrap.stack
        if stack.property("analysisLightTheme") != light_grid_active:
            stack.setProperty("analysisLightTheme", light_grid_active)
            stack.style().unpolish(stack)
            stack.style().polish(stack)
            stack.update()
        self.analysis_left_navigation.set_page5_grid_backdrop(light_grid_active)
        backdrop = self._page5_grid_backdrop
        backdrop.setGeometry(self.workspace_container.rect())
        if not light_grid_active:
            backdrop.hide()
            return

        content = getattr(page, "_analysis_light_grid_content", None)
        if content is None:
            content = getattr(page, "_page5_content", None)
        if content is not None:
            backdrop.set_grid_origin(
                content.mapTo(self.workspace_container, QPoint(0, 0))
            )
            scroll = getattr(page, "_analysis_light_grid_scroll", None)
            if scroll is None:
                scroll = getattr(page, "scroll", None)
            if scroll is not None and not bool(
                scroll.property("analysisGridPhaseConnected")
            ):
                scroll.setProperty("analysisGridPhaseConnected", True)
                scroll.horizontalScrollBar().valueChanged.connect(
                    self._update_page5_grid_phase
                )
                scroll.verticalScrollBar().valueChanged.connect(
                    self._update_page5_grid_phase
                )
        backdrop.show()
        backdrop.lower()

    def _update_page5_grid_phase(self, *_args) -> None:
        page = self._current_analysis_light_page()
        content = (
            getattr(page, "_analysis_light_grid_content", None)
            if page is not None
            else None
        )
        if content is None and page is not None:
            content = getattr(page, "_page5_content", None)
        if content is not None and self._page5_grid_backdrop.isVisible():
            self._page5_grid_backdrop.set_grid_origin(
                content.mapTo(self.workspace_container, QPoint(0, 0))
            )

    def _current_analysis_light_page(self) -> QWidget | None:
        """Return the visible page that supplies the shared grid phase."""
        route = self.router.current_route
        if route is PrimaryRoute.ANALYSIS:
            return self.bootstrap.analysis_workspace.stack.currentWidget()
        if route is PrimaryRoute.RESULTS:
            return self.bootstrap.results_workspace
        return None

    def _schedule_analysis_navigation_position(self) -> None:
        """Coalesce shell repositioning until page layouts have settled."""
        if self._analysis_navigation_reposition_pending:
            return
        self._analysis_navigation_reposition_pending = True

        def reposition() -> None:
            self._analysis_navigation_reposition_pending = False
            self._position_analysis_navigation()
            self._position_gemma_panel()

        QTimer.singleShot(0, reposition)

    def _on_gemma4_width_changed(self, _width: int) -> None:
        self._position_gemma_panel()

    def _refresh_current_secondary_tabs(self) -> None:
        """Refresh status text without changing the selected Analysis sub-page."""
        if self.router.current_route not in {
            PrimaryRoute.PROJECT,
            PrimaryRoute.ANALYSIS,
        }:
            return
        if self.router.current_route == PrimaryRoute.PROJECT and not self.state.active_project_id:
            self._drawer_switcher = None
            self.tab_rail.set_tabs([])
            self.drawer_tab_rail.set_tabs([])
            self.tab_rail.hide()
            self.top_nav.set_secondary_available(False)
            self._update_workspace_right_inset()
            return
        if self._is_project_selection_surface():
            self._drawer_switcher = None
            self.tab_rail.set_tabs([])
            self.drawer_tab_rail.set_tabs([])
            self.tab_rail.hide()
            self.top_nav.set_secondary_available(False)
            self._update_workspace_right_inset()
            return
        workspace = {
            PrimaryRoute.PROJECT: self.bootstrap.project_workspace,
            PrimaryRoute.ANALYSIS: self.bootstrap.analysis_workspace,
            PrimaryRoute.SETTINGS: self.bootstrap.settings_workspace,
        }[self.router.current_route]
        tabs = workspace.get_secondary_tabs_config()
        active_index = workspace.stack.currentIndex()
        rebuilt_main = self.tab_rail.set_tabs(tabs)
        rebuilt_drawer = self.drawer_tab_rail.set_tabs(tabs)
        if rebuilt_main or rebuilt_drawer:
            self._translate_secondary_rail_labels()
        self.tab_rail.set_active_index(active_index)
        self.drawer_tab_rail.set_active_index(active_index)
        if self.router.current_route == PrimaryRoute.ANALYSIS:
            self.analysis_left_navigation.set_active_index(active_index)
            self._position_gemma_panel()

    def _translate_secondary_rail_labels(self) -> None:
        """Translate rail labels without letting QPushButton draw duplicate text."""
        manager = self.bootstrap.language_manager
        for rail in (self.tab_rail, self.drawer_tab_rail):
            for label in rail.findChildren(QLabel):
                manager.apply_to(label)

    def _on_drawer_tab_selected(self, index: int) -> None:
        if self._drawer_switcher is not None:
            self._drawer_switcher(index)
        self.right_drawer.close_drawer()

    def _on_secondary_tab_selected(self, index: int) -> None:
        if self._drawer_switcher is not None:
            self._drawer_switcher(index)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        new_width = event.size().width()
        new_mode = ResponsivePolicy.for_width(new_width)

        if new_mode != self.current_layout_mode:
            self.current_layout_mode = new_mode
            self._apply_layout_mode(new_mode)
        self._resize_activity_scheduler.request()
        # The floating shell has only a handful of geometry setters, and it
        # must track the window immediately.  Expensive per-page responsive
        # metrics are coalesced by the shared app scheduler instead.
        self._update_resize_dependent_geometry()
        # The dock's first alignment above uses the pre-layout workspace
        # bounds. Reapply once Qt has settled the resized stack and viewport.
        self._schedule_analysis_navigation_position()

    def _update_resize_dependent_geometry(self) -> None:
        """Update floating shell geometry once per resize batch."""
        if self.left_drawer.isVisible():
            self.left_drawer._reposition()
        if self.right_drawer.isVisible():
            self.right_drawer._reposition()
        self._position_analysis_navigation()
        self._position_tab_rail()
        self._position_gemma_panel()

    def _position_tab_rail(self) -> None:
        """Anchor contextual navigation without covering the page content."""
        if self.tab_rail.isHidden():
            return
        is_analysis = self.router.current_route == PrimaryRoute.ANALYSIS
        has_reference_margin = is_analysis and not self.tab_rail.property("hoverExpand")
        vertical_margin = 24 if has_reference_margin else 0
        horizontal_margin = 32 if has_reference_margin else 0
        rail_height = max(0, self.workspace_container.height() - (vertical_margin * 2))
        target_x = self.workspace_container.width() - self.tab_rail.width() - horizontal_margin
        geometry_changed = (
            self.tab_rail.height() != rail_height
            or self.tab_rail.x() != target_x
            or self.tab_rail.y() != vertical_margin
        )
        if self.tab_rail.minimumHeight() != rail_height:
            self.tab_rail.setMinimumHeight(rail_height)
        if self.tab_rail.maximumHeight() != rail_height:
            self.tab_rail.setMaximumHeight(rail_height)
        if geometry_changed:
            self.tab_rail.setGeometry(target_x, vertical_margin, self.tab_rail.width(), rail_height)
            self.tab_rail.raise_()

    def _on_tab_rail_width_changed(self, _width: int) -> None:
        """Reposition the floating rail without reserving overlay width."""
        self._update_workspace_right_inset()

    def _update_workspace_right_inset(self) -> None:
        """Reserve only the non-floating project/settings rail width."""
        route = self.router.current_route
        if route in {PrimaryRoute.ANALYSIS, PrimaryRoute.RESULTS, PrimaryRoute.SETTINGS}:
            # Analysis/Statistics share the left dock geometry and Settings
            # renders its own left navigation; the right side keeps no inset
            # because no rail floats there.
            self._set_analysis_workspace_geometry()
            return
        if self._is_project_selection_surface():
            inset = 0
        elif self.current_layout_mode == LayoutMode.DRAWER:
            inset = 0
        elif route == PrimaryRoute.PROJECT and not self.state.active_project_id:
            # Page2 is designed on the full 1440 px board.  The contextual
            # rail is hidden while creating a project, so it must not reserve
            # an otherwise blank strip on the right side of the page.
            inset = 0
        elif route in {PrimaryRoute.PROJECT, PrimaryRoute.SETTINGS}:
            inset = self.tab_rail.width()
        elif route == PrimaryRoute.ANALYSIS and not self.tab_rail.isHidden():
            inset = 0 if self.tab_rail.property("hoverExpand") else self.tab_rail.width() + 32
        else:
            inset = 0
        self.workspace_layout.setContentsMargins(0, 0, inset, 0)

    def _set_analysis_workspace_geometry(self) -> None:
        """Keep the shared Analysis/Statistics dock and workspace gap fixed."""
        self.workspace_layout.setContentsMargins(
            self.ANALYSIS_WORKSPACE_LEFT_INSET,
            0,
            0,
            0,
        )
        self.workspace_layout.setSpacing(self.ANALYSIS_WORKSPACE_SPACING)

    def set_responsive_layout(self, width: int, height: int) -> None:
        self.resize(width, height)
        mode = ResponsivePolicy.for_width(width)
        self.current_layout_mode = mode
        self._apply_layout_mode(mode)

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

    def _apply_layout_mode(self, mode: LayoutMode) -> None:
        """Apply layout adjustments corresponding to the LayoutMode."""
        self.top_nav.update_responsive_mode(mode)
        self.tab_rail.update_responsive_mode(mode)

        if mode == LayoutMode.DRAWER:
            if (
                self.router.current_route == PrimaryRoute.ANALYSIS
                and not self._is_project_selection_surface()
            ):
                self.tab_rail.show()
                self._position_tab_rail()
            else:
                self.tab_rail.hide()
        else:
            self.drawer_coordinator.close_all()
            creating_project = (
                self.router.current_route == PrimaryRoute.PROJECT
                and not self.state.active_project_id
            )
            if self.router.current_route not in {
                PrimaryRoute.PROJECT,
                PrimaryRoute.ANALYSIS,
            } or creating_project or self._is_project_selection_surface():
                self.tab_rail.hide()
            else:
                self.tab_rail.show()
                self._position_tab_rail()
        self._configure_analysis_shell(self.router.current_route)
        self._update_workspace_right_inset()
