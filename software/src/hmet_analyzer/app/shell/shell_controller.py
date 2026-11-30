"""State and key routing for the QML shell (sidebar, top bar, task centre).

``ShellController`` is exposed to QML as the context property ``shell``.  It
owns only presentation state: the navigation tree, the breadcrumb, the task
rows and the notice line.  Every navigation decision goes through a small
adapter (``shell_adapter.MainWindowShellAdapter``) so the route guards in
``MainWindow`` stay the single place that decides what may open.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from time import perf_counter
from typing import Protocol

from PySide6.QtCore import QT_TRANSLATE_NOOP, Property, QCoreApplication, QObject, QTimer, QUrl, Signal, Slot

from hmet_analyzer.app.i18n import AppLanguage
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.version import app_version_tag

# Window width below which the sidebar starts collapsed (UI_REDESIGN_PLAN section 4).
AUTO_COLLAPSE_BELOW_WIDTH = 1280
NOTICE_MS = 4000
# A popup closed by an outside press is also followed by the button's tap; ignore that tap.
TASK_TOGGLE_GUARD_S = 0.25

# (english, chinese) for every visible label.
# English source text; translated through the Qt catalogue (context ShellController).
LABELS: dict[str, str] = {
    "group_project": QT_TRANSLATE_NOOP("ShellController", "Project"),
    "group_analysis": QT_TRANSLATE_NOOP("ShellController", "Analysis"),
    "group_results": QT_TRANSLATE_NOOP("ShellController", "Results"),
    "project": QT_TRANSLATE_NOOP("ShellController", "Project"),
    "welcome": QT_TRANSLATE_NOOP("ShellController", "Welcome"),
    "overview": QT_TRANSLATE_NOOP("ShellController", "Overview"),
    "recordings": QT_TRANSLATE_NOOP("ShellController", "Recordings"),
    "import": QT_TRANSLATE_NOOP("ShellController", "Import"),
    "events": QT_TRANSLATE_NOOP("ShellController", "Events"),
    "sync": QT_TRANSLATE_NOOP("ShellController", "Sync"),
    "aoi": QT_TRANSLATE_NOOP("ShellController", "AOI"),
    "aoi-define": QT_TRANSLATE_NOOP("ShellController", "Define"),
    "aoi-review": QT_TRANSLATE_NOOP("ShellController", "Review"),
    "epoch": QT_TRANSLATE_NOOP("ShellController", "Epoch"),
    "epoch-labels": QT_TRANSLATE_NOOP("ShellController", "Labels"),
    "gps-epoch": QT_TRANSLATE_NOOP("ShellController", "GPS Epoch"),
    "epoch-review": QT_TRANSLATE_NOOP("ShellController", "Review"),
    "external-camera": QT_TRANSLATE_NOOP("ShellController", "External camera"),
    "run-monitor": QT_TRANSLATE_NOOP("ShellController", "Run Monitor"),
    "statistics": QT_TRANSLATE_NOOP("ShellController", "Statistics"),
    "export": QT_TRANSLATE_NOOP("ShellController", "Export"),
    "settings": QT_TRANSLATE_NOOP("ShellController", "Settings"),
    "collapse": QT_TRANSLATE_NOOP("ShellController", "Collapse"),
    "search": QT_TRANSLATE_NOOP("ShellController", "Search…"),
    "tasks": QT_TRANSLATE_NOOP("ShellController", "Tasks"),
    "no_tasks_running": QT_TRANSLATE_NOOP("ShellController", "No tasks running"),
    "open_run_monitor": QT_TRANSLATE_NOOP("ShellController", "Open Run Monitor"),
    "no_project": QT_TRANSLATE_NOOP("ShellController", "No project"),
    "export_current_results": QT_TRANSLATE_NOOP("ShellController", "Export current results"),
}

# Sidebar tree (UI_REDESIGN_PLAN section 3).  Each entry: ("group", label_key) or
# ("item", key, icon, child_keys).  No Summary entry (decision D7).
NAV_TREE: tuple[tuple, ...] = (
    ("group", "group_project"),
    ("item", "project", "home", ("overview", "recordings", "import")),
    ("group", "group_analysis"),
    ("item", "events", "pulse", ()),
    ("item", "sync", "sync", ()),
    ("item", "aoi", "target", ("aoi-define", "aoi-review")),
    ("item", "epoch", "flag", ("epoch-labels", "gps-epoch", "epoch-review")),
    ("item", "run-monitor", "monitor", ()),
    ("group", "group_results"),
    ("item", "statistics", "chart", ()),
    ("item", "export", "export", ()),
)

# Leaf keys in sidebar order; Ctrl+1 … Ctrl+9 jump to the first nine.
LEAF_KEYS: tuple[str, ...] = (
    "overview",
    "recordings",
    "import",
    "events",
    "sync",
    "aoi-define",
    "aoi-review",
    "epoch-labels",
    "gps-epoch",
    "epoch-review",
    "run-monitor",
    "statistics",
    "export",
)

PROJECT_SUB_PAGES: dict[str, int] = {"overview": 0, "import": 1, "recordings": 2}
ANALYSIS_PAGES: dict[str, AnalysisPage] = {
    "events": AnalysisPage.EVENTS,
    "sync": AnalysisPage.SYNC,
    "aoi-define": AnalysisPage.AOI_DEFINE,
    "aoi-review": AnalysisPage.AOI_REVIEW,
    "epoch-labels": AnalysisPage.EPOCH,
    "gps-epoch": AnalysisPage.GPS_EPOCH,
    "epoch-review": AnalysisPage.EPOCH_REVIEW,
    "run-monitor": AnalysisPage.RUN_MONITOR,
}
_ANALYSIS_KEY_BY_PAGE: dict[int, str] = {int(page): key for key, page in ANALYSIS_PAGES.items()}
_PROJECT_KEY_BY_PAGE: dict[int, str] = {index: key for key, index in PROJECT_SUB_PAGES.items()}
PARENT_KEY: dict[str, str] = {
    "aoi-define": "aoi",
    "aoi-review": "aoi",
    "epoch-labels": "epoch",
    "gps-epoch": "epoch",
    "epoch-review": "epoch",
}
# Analysis step state (controller key) that drives each sidebar item's status dot.
STEP_STATUS_KEY: dict[str, str] = {
    "events": "event_detection",
    "sync": "sync_preview",
    "aoi": "aoi",
}
_STEP_STATUS: dict[str, str] = {
    "not_configured": "none",
    "ready": "ready",
    "running": "running",
    "completed": "done",
    "stale": "attention",
    "needs_attention": "attention",
}
_GROUP_FOR_ROUTE: dict[PrimaryRoute, str] = {
    PrimaryRoute.PROJECT: "group_project",
    PrimaryRoute.ANALYSIS: "group_analysis",
    PrimaryRoute.RESULTS: "group_results",
}


class ShellAdapter(Protocol):
    """Navigation entry points the shell needs from the main window."""

    def open_project_page(self, index: int) -> None: ...
    def open_analysis_page(self, index: int) -> None: ...
    def open_statistics(self) -> None: ...
    def open_export(self) -> None: ...
    def open_settings(self) -> None: ...
    def open_project_switcher(self) -> None: ...
    def project_name(self) -> str: ...
    def project_path(self) -> str: ...


def label(key: str, language: AppLanguage | None = None) -> str:
    """Translated sidebar label; ``language`` is kept for call compatibility.

    The active Qt catalogue decides the language (see ``app.i18n.runtime``).
    """
    return QCoreApplication.translate("ShellController", LABELS[key])


def step_status(state: object) -> str:
    """Map an analysis ``StepState`` (or its value) to a sidebar status dot."""
    return _STEP_STATUS.get(str(getattr(state, "value", state)), "")


def task_state(status: object) -> str:
    """Map a WorkspaceActivityBar status string to running | queued | failed | done."""
    normalised = str(status or "idle").strip().lower()
    if normalised in {"running", "cancelling"}:
        return "running"
    if normalised == "queued":
        return "queued"
    if normalised in {"failed", "error"}:
        return "failed"
    return "done"


_TASK_STATE_ORDER = {"running": 0, "queued": 1, "failed": 2, "done": 3}


def activity_task_rows(activity_bar: Any) -> list[dict]:
    """Task-centre rows from a WorkspaceActivityBar, active work first.

    The bar keeps every task of the session in start order, finished ones
    included; listing them that way pushed a new run below old rows.  Rows
    are sorted running -> queued -> failed -> done, newest first in each group.
    """
    rows: list[dict] = []
    for task_id in activity_bar.task_ids():
        snapshot = activity_bar.task_snapshot(task_id)
        if not snapshot:
            continue
        message = str(snapshot.get("message") or "")
        recording = snapshot.get("recording_label")
        title = f"{message} · {recording}" if recording else message
        detail = str(snapshot.get("details") or snapshot.get("workspace") or "")
        progress = snapshot.get("progress")
        rows.append(
            {
                "id": str(task_id),
                "title": title,
                "detail": detail,
                "state": task_state(snapshot.get("status")),
                "progress": (float(progress) / 100.0) if progress is not None else 0.0,
            }
        )
    order = {row["id"]: i for i, row in enumerate(rows)}
    rows.sort(key=lambda row: (_TASK_STATE_ORDER.get(row["state"], 9), -order[row["id"]]))
    return rows


def _initials(name: str) -> str:
    stripped = name.strip()
    if not stripped:
        return "--"
    return stripped[:2].upper()


def _crumbs(route: PrimaryRoute, key: str, language: AppLanguage) -> list[str]:
    if route is PrimaryRoute.WELCOME:
        return [label("group_project", language), label("welcome", language)] if key == "welcome" else []
    if route is PrimaryRoute.SETTINGS:
        return []
    group = _GROUP_FOR_ROUTE.get(route)
    if group is None:
        return []
    crumbs = [label(group, language)]
    if not key:
        return crumbs
    parent = PARENT_KEY.get(key)
    if parent is not None:
        crumbs.append(label(parent, language))
    crumbs.append(label(key, language))
    return crumbs


def _app_version_text() -> str:
    return app_version_tag()


def _brand_icon_url() -> str:
    assets_dir = Path(__file__).resolve().parents[1] / "assets"
    for filename in ("hmet_mono_256.png", "app_icon.png"):
        candidate = assets_dir / filename
        if candidate.is_file():
            return QUrl.fromLocalFile(str(candidate)).toString()
    return ""


class ShellController(QObject):
    """QML-facing state of the shell.  Constructed by ``MainWindow.setup_ui``."""

    navModelChanged = Signal()
    currentKeyChanged = Signal()
    breadcrumbChanged = Signal()
    collapsedChanged = Signal()
    projectChanged = Signal()
    tasksChanged = Signal()
    taskCountChanged = Signal()
    footerTextChanged = Signal()
    taskCentreOpenChanged = Signal()
    noticeChanged = Signal()
    stringsChanged = Signal()
    alertChanged = Signal()
    alertActionRequested = Signal()
    exportStateChanged = Signal()
    exportCurrentResultsRequested = Signal()
    # Tooltip text + button rectangle in top-bar coordinates (empty text hides it).
    # The 52 px top-bar widget would clip a QML tooltip, so ShellView shows a QToolTip.
    topBarTooltipRequested = Signal(str, float, float, float, float)

    def __init__(
        self,
        *,
        adapter: ShellAdapter,
        bootstrap: object,
        activity_bar: QObject,
        include_welcome: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._adapter = adapter
        self._bootstrap = bootstrap
        self._activity_bar = activity_bar
        self._include_welcome = bool(include_welcome)
        self._language: AppLanguage = bootstrap.language_manager.language

        self._nav_model: list[dict] = []
        self._current_key = ""
        self._breadcrumb: list[str] = []
        self._collapsed = False
        self._auto_low_width: bool | None = None
        self._project_name = ""
        self._project_path = ""
        self._step_status: dict[str, str] = {}
        self._tasks: list[dict] = []
        self._running_count = 0
        self._strings: dict[str, str] = {}
        self._task_centre_open = False
        self._task_anchor: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._task_dismissed_at = float("-inf")
        self._notice = ""
        self._notice_tone = "info"
        self._alert_open = False
        self._alert_title = ""
        self._alert_message = ""
        self._alert_action_label = ""
        self._alert_dismiss_label = ""
        self._footer_text = ""
        self._export_visible = False
        self._export_enabled = False
        self._export_busy = False
        self._export_hint = ""
        self._app_version = _app_version_text()
        self._brand_icon_url = _brand_icon_url()

        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.setInterval(NOTICE_MS)
        self._notice_timer.timeout.connect(self._clear_notice)

        self._connect_sources()
        self._build_strings()
        self._refresh_nav()
        self._refresh_project()
        self._refresh_tasks()
        self._refresh_current_key()

    # ------------------------------------------------------------------
    # Wiring
    # ------------------------------------------------------------------
    def _connect_sources(self) -> None:
        bootstrap = self._bootstrap
        bootstrap.router.route_changed.connect(self._on_location_changed)
        bootstrap.analysis_workspace.sub_page_changed.connect(self._on_location_changed)
        bootstrap.project_workspace.stack.currentChanged.connect(self._on_location_changed)
        results = getattr(bootstrap, "results_workspace", None)
        step_stack = getattr(results, "page9_step_stack", None)
        if step_stack is not None:
            step_stack.currentChanged.connect(self._on_location_changed)
        bootstrap.analysis_controller.step_states_updated.connect(self._on_step_states)
        bar = self._activity_bar
        bar.task_started.connect(self._on_task_event)
        bar.task_updated.connect(self._on_task_event)
        bar.task_finished.connect(self._on_task_event)
        bar.task_removed.connect(self._on_task_event)
        bootstrap.state.project_changed.connect(self._on_project_event)
        bootstrap.language_manager.language_changed.connect(self._on_language_changed)

    def _on_location_changed(self, *_args: object) -> None:
        self._refresh_current_key()

    def _on_project_event(self, *_args: object) -> None:
        self._refresh_project()

    def _on_task_event(self, *_args: object) -> None:
        self._refresh_tasks()

    def _on_step_states(self, states: dict) -> None:
        self._step_status = {str(key): step_status(value) for key, value in states.items()}
        self._refresh_nav()

    def _on_language_changed(self, language: object) -> None:
        self._language = AppLanguage(language)
        self._build_strings()
        self._refresh_nav()
        self._refresh_current_key()

    # ------------------------------------------------------------------
    # Derived state
    # ------------------------------------------------------------------
    def _build_strings(self) -> None:
        language = self._language
        strings = {
            "settings": label("settings", language),
            "collapse": label("collapse", language),
            "search": label("search", language),
            "tasks": label("tasks", language),
            "noTasksRunning": label("no_tasks_running", language),
            "openRunMonitor": label("open_run_monitor", language),
            "noProject": label("no_project", language),
            "exportCurrentResults": label("export_current_results", language),
            "taskCount": self._task_count_text(self._running_count),
        }
        if strings != self._strings:
            self._strings = strings
            self.stringsChanged.emit()

    def _nav_items(self) -> list[dict]:
        items: list[dict] = []
        for entry in NAV_TREE:
            if entry[0] == "group":
                items.append({"type": "group", "text": label(entry[1], self._language)})
                continue
            _, key, icon, children = entry
            if key == "project" and self._include_welcome:
                children = ("welcome", *children)
            status_key = STEP_STATUS_KEY.get(key)
            items.append(
                {
                    "type": "item",
                    "key": key,
                    "text": label(key, self._language),
                    "icon": icon,
                    "status": self._step_status.get(status_key, "") if status_key else "",
                    "count": self._running_count if key == "run-monitor" else 0,
                    "children": [
                        {"key": child, "text": label(child, self._language)}
                        for child in children
                    ],
                }
            )
        return items

    def _refresh_nav(self) -> None:
        items = self._nav_items()
        if items != self._nav_model:
            self._nav_model = items
            self.navModelChanged.emit()
        self._build_strings()

    def _current_route(self) -> PrimaryRoute:
        return PrimaryRoute(self._bootstrap.router.current_route)

    def _key_for_location(self, route: PrimaryRoute) -> str:
        bootstrap = self._bootstrap
        if route is PrimaryRoute.PROJECT:
            return _PROJECT_KEY_BY_PAGE.get(bootstrap.project_workspace.stack.currentIndex(), "")
        if route is PrimaryRoute.ANALYSIS:
            index = bootstrap.analysis_workspace.stack.currentIndex()
            return _ANALYSIS_KEY_BY_PAGE.get(index, "")
        if route is PrimaryRoute.RESULTS:
            results = bootstrap.results_workspace
            step_stack = getattr(results, "page9_step_stack", None)
            steps = getattr(results, "_PAGE9_STEPS", ())
            if step_stack is not None and steps and step_stack.currentIndex() == len(steps) - 1:
                return "export"
            return "statistics"
        if route is PrimaryRoute.SETTINGS:
            return "settings"
        if route is PrimaryRoute.WELCOME and self._include_welcome:
            return "welcome"
        return ""

    def _refresh_current_key(self) -> None:
        route = self._current_route()
        key = self._key_for_location(route)
        crumbs = _crumbs(route, key, self._language)
        if key != self._current_key:
            self._current_key = key
            self.currentKeyChanged.emit()
        if crumbs != self._breadcrumb:
            self._breadcrumb = crumbs
            self.breadcrumbChanged.emit()

    def _refresh_project(self) -> None:
        name = str(self._adapter.project_name() or "")
        path = str(self._adapter.project_path() or "")
        if (name, path) != (self._project_name, self._project_path):
            self._project_name = name
            self._project_path = path
            self.projectChanged.emit()

    def _refresh_tasks(self) -> None:
        rows = activity_task_rows(self._activity_bar)
        if rows != self._tasks:
            self._tasks = rows
            self.tasksChanged.emit()
        running = sum(1 for row in rows if row["state"] == "running")
        if running != self._running_count:
            self._running_count = running
            self.taskCountChanged.emit()
            self._refresh_nav()

    # ------------------------------------------------------------------
    # Properties (QML)
    # ------------------------------------------------------------------
    @Property("QVariantList", notify=navModelChanged)
    def navModel(self) -> list:
        return self._nav_model

    @Property(str, notify=currentKeyChanged)
    def currentKey(self) -> str:
        return self._current_key

    @Property("QVariantList", notify=breadcrumbChanged)
    def breadcrumb(self) -> list:
        return self._breadcrumb

    @Property(bool, notify=collapsedChanged)
    def collapsed(self) -> bool:
        return self._collapsed

    @Property(str, notify=projectChanged)
    def projectName(self) -> str:
        return self._project_name

    @Property(str, notify=projectChanged)
    def projectPath(self) -> str:
        return self._project_path

    @Property(str, notify=projectChanged)
    def projectInitials(self) -> str:
        return _initials(self._project_name)

    @Property("QVariantList", notify=tasksChanged)
    def tasks(self) -> list:
        return self._tasks

    @Property(int, notify=taskCountChanged)
    def taskCount(self) -> int:
        """Running tasks (the bar has no queue yet, so running + queued equals running)."""
        return self._running_count

    @Property(str, notify=footerTextChanged)
    def footerText(self) -> str:
        return self._footer_text

    @Property(bool, notify=taskCentreOpenChanged)
    def taskCentreOpen(self) -> bool:
        return self._task_centre_open

    @Property(str, notify=noticeChanged)
    def notice(self) -> str:
        return self._notice

    @Property(str, notify=noticeChanged)
    def noticeTone(self) -> str:
        return self._notice_tone

    @Property("QVariantMap", notify=stringsChanged)
    def strings(self) -> dict:
        return self._strings

    @Property(str, constant=True)
    def appVersion(self) -> str:
        return self._app_version

    @Property(str, constant=True)
    def brandIconUrl(self) -> str:
        return self._brand_icon_url

    @Property(bool, notify=exportStateChanged)
    def exportVisible(self) -> bool:
        """The top-bar export button shows on analysis result pages only."""
        return self._export_visible

    @Property(bool, notify=exportStateChanged)
    def exportEnabled(self) -> bool:
        return self._export_enabled

    @Property(bool, notify=exportStateChanged)
    def exportBusy(self) -> bool:
        return self._export_busy

    @Property(str, notify=exportStateChanged)
    def exportHint(self) -> str:
        """Tooltip: what will be exported, or why nothing can be."""
        return self._export_hint

    def set_export_state(
        self, *, visible: bool, enabled: bool, hint: str = "", busy: bool = False
    ) -> None:
        state = (bool(visible), bool(enabled) and not busy, bool(busy), str(hint or ""))
        if state == (
            self._export_visible, self._export_enabled, self._export_busy, self._export_hint
        ):
            return
        (
            self._export_visible, self._export_enabled, self._export_busy, self._export_hint
        ) = state
        self.exportStateChanged.emit()

    @Property(bool, notify=alertChanged)
    def alertOpen(self) -> bool:
        return self._alert_open

    @Property(str, notify=alertChanged)
    def alertTitle(self) -> str:
        return self._alert_title

    @Property(str, notify=alertChanged)
    def alertMessage(self) -> str:
        return self._alert_message

    @Property(str, notify=alertChanged)
    def alertActionLabel(self) -> str:
        return self._alert_action_label

    @Property(str, notify=alertChanged)
    def alertDismissLabel(self) -> str:
        return self._alert_dismiss_label

    # ------------------------------------------------------------------
    # Slots (QML and Python)
    # ------------------------------------------------------------------
    def set_navigation_lock(self, locked) -> None:
        """``locked()`` True makes sidebar page switches wait (a page tour is about to open)."""
        self._navigation_lock = locked

    @Slot(str)
    def activateFromSidebar(self, key: str) -> None:
        """A sidebar click: waits while the current page's first-visit tour is opening.

        Only user clicks are held back; programmatic navigation (guard "Go to" actions,
        tests) goes straight through ``activate``.
        """
        lock = getattr(self, "_navigation_lock", None)
        if lock is not None and lock() and key != self._current_key_for_lock():
            log_event("ui.shell_nav_locked", "Page switch ignored while the page tour opens", key=key)
            return
        self.activate(key)

    @Slot(str)
    def activate(self, key: str) -> None:
        """Open the destination of one sidebar key."""
        if key in PROJECT_SUB_PAGES:
            self._adapter.open_project_page(PROJECT_SUB_PAGES[key])
        elif key in ANALYSIS_PAGES:
            self._adapter.open_analysis_page(int(ANALYSIS_PAGES[key]))
        elif key == "statistics":
            self._adapter.open_statistics()
        elif key == "export":
            self._adapter.open_export()
        elif key == "settings":
            self._adapter.open_settings()
        elif key == "welcome" and hasattr(self._adapter, "open_welcome"):
            self._adapter.open_welcome()
        else:
            log_event("ui.shell_unknown_key", "Unknown shell key", level="WARNING", key=key)

    def _current_key_for_lock(self) -> str:
        try:
            return str(self.currentKey)
        except Exception:  # pragma: no cover - defensive: never block navigation on an error
            return ""

    @Slot(float, float, float, float)
    def showExportHint(self, x: float, y: float, width: float, height: float) -> None:
        self.topBarTooltipRequested.emit(self._export_hint, x, y, width, height)

    @Slot()
    def hideExportHint(self) -> None:
        self.topBarTooltipRequested.emit("", 0.0, 0.0, 0.0, 0.0)

    @Slot()
    def requestExportCurrentResults(self) -> None:
        """Top-bar export button; MainWindow owns the save dialog and the task."""
        if self._export_visible and self._export_enabled:
            self.exportCurrentResultsRequested.emit()

    @Slot()
    def openProjectSwitcher(self) -> None:
        self._adapter.open_project_switcher()

    @Slot()
    def openSettings(self) -> None:
        self.activate("settings")

    @Slot()
    def openRunMonitor(self) -> None:
        self._set_task_centre_open(False)
        self.activate("run-monitor")

    @Slot()
    def toggleCollapsed(self) -> None:
        self.setCollapsed(not self._collapsed)

    @Slot(float, float, float, float)
    def toggleTaskCentre(self, x: float, y: float, width: float, height: float) -> None:
        """Toggle the popup; (x, y, width, height) is the button in top-bar coordinates."""
        if self._task_centre_open:
            self._set_task_centre_open(False)
            return
        if perf_counter() - self._task_dismissed_at < TASK_TOGGLE_GUARD_S:
            return
        self._task_anchor = (float(x), float(y), float(width), float(height))
        self._set_task_centre_open(True)

    @Slot()
    def dismissTaskCentre(self) -> None:
        """Called when the popup closes by itself (outside press or Escape)."""
        if self._task_centre_open:
            self._task_dismissed_at = perf_counter()
            self._set_task_centre_open(False)

    @Slot(int)
    def retryTask(self, index: int) -> None:
        # Retry is not wired to a backend yet; record the request only.
        log_event("ui.task_retry_requested", "Task retry requested from task centre", level="INFO", index=index)

    @Slot(str, str)
    def notify(self, tone: str, text: str) -> None:
        """Show ``text`` in the top bar for NOTICE_MS.  The newest message replaces the last."""
        if not text:
            self._clear_notice()
            return
        self._notice = str(text)
        self._notice_tone = "error" if tone == "error" else "info"
        self._notice_timer.start()
        self.noticeChanged.emit()

    def _task_count_text(self, count: int) -> str:
        # self.tr with a count makes lupdate emit a plural (numerus) message.
        if count == 0:
            return self.tr("No tasks")
        return self.tr("%n task(s)", "", count)

    @Slot(str, str)
    @Slot(str, str, str)
    def showAlert(self, title: str, message: str, action_label: str = "") -> None:
        """Open a modal shell alert dialog centered over the workspace."""
        self.dismissTaskCentre()
        self._alert_open = True
        self._alert_title = str(title or "")
        self._alert_message = str(message or "")
        self._alert_action_label = str(action_label or "")
        if not self._alert_dismiss_label:
            self._alert_dismiss_label = self.tr("Close")
        self.alertChanged.emit()

    @Slot()
    def dismissAlert(self) -> None:
        """Close the modal shell alert dialog."""
        if self._alert_open:
            self._alert_open = False
            self.alertChanged.emit()

    @Slot()
    def acceptAlertAction(self) -> None:
        """Close the modal alert and trigger its primary action (e.g. open project)."""
        if self._alert_open:
            self._alert_open = False
            self.alertChanged.emit()
        self.alertActionRequested.emit()

    def show_project_required_alert(self, reason: str = "") -> None:
        """Display a styled modal alert when a project-gated route is blocked."""
        title = self.tr("Select a project first")
        msg = str(reason or "").strip() or self.tr(
            "Open or create a project before entering this workspace."
        )
        action = self.tr("Open project")
        self._alert_dismiss_label = self.tr("Got it")
        self.showAlert(title, msg, action)

    # ------------------------------------------------------------------
    # Python API
    # ------------------------------------------------------------------
    @property
    def task_anchor(self) -> tuple[float, float, float, float]:
        return self._task_anchor

    def setCollapsed(self, collapsed: bool) -> None:
        collapsed = bool(collapsed)
        if collapsed != self._collapsed:
            self._collapsed = collapsed
            self.collapsedChanged.emit()

    def on_window_width(self, width: int) -> None:
        """Auto-collapse below AUTO_COLLAPSE_BELOW_WIDTH; only at the threshold crossing."""
        low = width < AUTO_COLLAPSE_BELOW_WIDTH
        if low != self._auto_low_width:
            self._auto_low_width = low
            self.setCollapsed(low)

    def leaf_keys(self) -> tuple[str, ...]:
        return LEAF_KEYS

    def set_footer_text(self, text: str) -> None:
        if text != self._footer_text:
            self._footer_text = text
            self.footerTextChanged.emit()

    def add_change_listener(self, callback: Callable[[], None]) -> None:  # pragma: no cover - hook
        self.navModelChanged.connect(callback)

    def _clear_notice(self) -> None:
        if self._notice:
            self._notice = ""
            self.noticeChanged.emit()

    def _set_task_centre_open(self, open_: bool) -> None:
        if open_ != self._task_centre_open:
            self._task_centre_open = open_
            self.taskCentreOpenChanged.emit()
