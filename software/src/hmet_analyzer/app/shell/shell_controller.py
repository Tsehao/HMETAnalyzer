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
from typing import Any, Protocol

from PySide6.QtCore import QT_TRANSLATE_NOOP, Property, QCoreApplication, QObject, QTimer, QUrl, Signal, Slot

from hmet_analyzer.app.controllers.download_queue_controller import PYTORCH_KEY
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
    "epoch-labels": QT_TRANSLATE_NOOP("ShellController", "Frame Epoch"),
    "gps-epoch": QT_TRANSLATE_NOOP("ShellController", "GPS Epoch"),
    "epoch-review": QT_TRANSLATE_NOOP("ShellController", "Review"),
    "external-camera": QT_TRANSLATE_NOOP("ShellController", "External camera"),
    "run-monitor": QT_TRANSLATE_NOOP("ShellController", "Run Monitor"),
    "statistics": QT_TRANSLATE_NOOP("ShellController", "Statistics & export settings"),
    "export": QT_TRANSLATE_NOOP("ShellController", "Export preview"),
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


def register_page_motion(bootstrap: object) -> None:
    """Give each page host its sidebar position for the A4 page enter motion.

    The Epoch pages also switch with horizontal pill tabs, so they form a group
    that enters sideways between its own pages.
    """
    from hmet_analyzer.app.qml import page_motion

    order = {key: float(i) for i, key in enumerate(LEAF_KEYS)}

    def _register(host: object, key: str) -> None:
        if host is not None and key in order:
            group = "epoch" if PARENT_KEY.get(key) == "epoch" else ""
            page_motion.register_page(host, order[key], group)

    project_stack = getattr(getattr(bootstrap, "project_workspace", None), "stack", None)
    if project_stack is not None:
        for key, index in PROJECT_SUB_PAGES.items():
            _register(project_stack.widget(index), key)
    analysis_stack = getattr(getattr(bootstrap, "analysis_workspace", None), "stack", None)
    if analysis_stack is not None:
        for key, page in ANALYSIS_PAGES.items():
            _register(analysis_stack.widget(int(page)), key)
    # Statistics and export are steps of one page.
    _register(getattr(bootstrap, "results_workspace", None), "statistics")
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


def _duration_text(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return QCoreApplication.translate("TaskHistory", "{h} h {m} min").format(h=hours, m=minutes)
    if minutes:
        return QCoreApplication.translate("TaskHistory", "{m} min {s} s").format(m=minutes, s=secs)
    return QCoreApplication.translate("TaskHistory", "{s} s").format(s=secs)


def task_time_meta(started_at: object, ended_at: object) -> str:
    """``14:02:11 · 3 min 20 s`` for a finished task, ``14:02:11`` for an active one."""
    from datetime import datetime

    try:
        start = float(started_at or 0.0)
        end = float(ended_at or 0.0)
    except (TypeError, ValueError):
        return ""
    if start <= 0:
        return ""
    clock = datetime.fromtimestamp(start).strftime("%H:%M:%S")
    if end > start:
        return f"{clock} · {_duration_text(end - start)}"
    return clock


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
                "meta": task_time_meta(snapshot.get("started_at"), snapshot.get("ended_at")),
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
    # AI assist (U1): the switch, the bubble's open state and whether its widget is shown.
    aiEnabledChanged = Signal()
    askOpenChanged = Signal()
    askShownChanged = Signal()
    # Batch agreed in Settings: count plus global start point (ShellView animates it).
    downloadLaunchRequested = Signal(int, float, float)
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
        self._download_queue: Any = None
        self._network_hint_source: Any = None
        self._download_summary: dict[str, Any] = {}
        self._task_alert = False
        self._activity_running = 0
        # AiAssistController of the app (None in tests and in builds without it).
        self._ai_assist: Any = getattr(bootstrap, "ai_assist", None)
        self._ask_open = False
        self._ask_shown = False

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
        if self._ai_assist is not None:
            self._ai_assist.enabledChanged.connect(self._on_ai_enabled_changed)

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
        # Download rows and the summary build their text with self.tr when read.
        self._refresh_tasks()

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
                    "count": self._activity_running if key == "run-monitor" else 0,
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
        activity = activity_task_rows(self._activity_bar)
        for row in activity:
            row.update(kind="task", indeterminate=False, canSkip=False, canRetry=row["state"] == "failed")
        downloads = self._download_task_rows()
        live = [row for row in activity if row["state"] in ("running", "queued")]
        other = [row for row in activity if row["state"] not in ("running", "queued")]
        rows = [*live, *downloads, *other]
        summary = self._compute_download_summary()
        alert = not live and self._compute_task_alert()
        changed = False
        if rows != self._tasks:
            self._tasks = rows
            changed = True
        if summary != self._download_summary:
            self._download_summary = summary
            changed = True
        if alert != self._task_alert:
            self._task_alert = alert
            changed = True
        if changed:
            self.tasksChanged.emit()
        activity_running = sum(1 for row in activity if row["state"] == "running")
        if activity_running != self._activity_running:
            self._activity_running = activity_running
            self._refresh_nav()
        running = activity_running + sum(
            1 for row in downloads if row["state"] in ("running", "queued")
        )
        if running != self._running_count:
            self._running_count = running
            self.taskCountChanged.emit()
            self._build_strings()

    # ------------------------------------------------------------------
    # Batch download rows and summary
    # ------------------------------------------------------------------
    def set_download_queue(self, queue: Any) -> None:
        """Attach the batch download queue; without one the shell shows activity only."""
        if self._download_queue is queue:
            return
        if self._download_queue is not None:
            self._download_queue.changed.disconnect(self._refresh_tasks)
        self._download_queue = queue
        if queue is not None:
            queue.changed.connect(self._refresh_tasks)
        self._refresh_tasks()

    def set_network_hint_source(self, vm: Any) -> None:
        """Attach the settings view-model whose network hint the task centre shows."""
        if self._network_hint_source is vm:
            return
        if self._network_hint_source is not None:
            self._network_hint_source.networkCheckChanged.disconnect(self._refresh_tasks)
        self._network_hint_source = vm
        if vm is not None:
            vm.networkCheckChanged.connect(self._refresh_tasks)
        self._refresh_tasks()

    def _download_task_rows(self) -> list[dict]:
        if self._download_queue is None:
            return []
        rows: list[dict] = []
        for item in self._download_queue.items():
            state = str(item.state)
            rows.append(
                {
                    "id": f"download:{item.key}",
                    "kind": "download",
                    "title": QCoreApplication.translate("SettingsViewModel", str(item.name)),
                    "detail": self._download_detail(item),
                    "state": state,
                    "progress": 1.0 if state == "done" else float(item.progress),
                    "indeterminate": bool(
                        state == "running"
                        and (int(item.total_bytes) <= 0 or item.phase in ("verifying", "extracting"))
                    ),
                    "canSkip": state == "running" and not self._download_queue.cancelling,
                    "canRetry": state == "failed",
                }
            )
        return rows

    def _download_detail(self, item: Any) -> str:
        state = str(item.state)
        if state == "queued":
            return self.tr("Waiting to download")
        if state == "running":
            if self._download_queue is not None and self._download_queue.cancelling:
                return self.tr("Cancelling…")
            if item.phase == "verifying":
                return self.tr("Verifying…")
            if item.phase == "extracting":
                return self.tr("Extracting…")
            done_mb = float(item.done_bytes) / (1024.0 * 1024.0)
            if int(item.total_bytes) > 0:
                total_mb = float(item.total_bytes) / (1024.0 * 1024.0)
                return self.tr("{done:.1f} / {total:.1f} MB").format(done=done_mb, total=total_mb)
            return self.tr("{done:.1f} MB downloaded").format(done=done_mb)
        if state == "done":
            if item.key == PYTORCH_KEY:
                return self.tr("Installed; takes effect after restart")
            return self.tr("Downloaded")
        if state == "skipped":
            return self.tr("Skipped")
        if state == "stopped":
            return self.tr("Stopped")
        if state == "failed":
            return self._failure_text(str(item.reason or ""))
        return ""

    def _failure_text(self, reason: str) -> str:
        if reason == "network_error":
            return self.tr("Network problem; check the connection and retry")
        if reason == "certificate_error":
            return self.tr("Secure connection failed; check the system date and security software")
        if reason == "http_error":
            return self.tr("The server could not provide the file; retry later")
        if reason == "install_error":
            return self.tr("Downloaded, but could not be installed; please retry")
        if reason == "verify_failed":
            return self.tr("Downloaded, but it did not pass the check; please retry")
        if reason == "disk_full":
            return self.tr("Not enough disk space")
        if reason == "permission_error":
            return self.tr("The folder is not writable")
        if reason in ("hash_mismatch", "size_mismatch"):
            return self.tr("The file failed the checksum or size check")
        if reason == "unsafe_url":
            return self.tr("The download address was refused")
        return self.tr("Download failed")

    def _compute_download_summary(self) -> dict[str, Any]:
        queue = self._download_queue
        items = tuple(queue.items()) if queue is not None else ()
        if not items:
            return {
                "visible": False,
                "active": False,
                "clean": False,
                "title": "",
                "detail": "",
                "progress": 0.0,
                "canStop": False,
                "canRetry": False,
                "retryText": "",
                "restartHint": "",
                "networkHint": "",
            }
        active = bool(queue.active)
        total = len(items)
        counts = {state: sum(1 for item in items if item.state == state)
                  for state in ("done", "failed", "skipped", "stopped")}
        resumable = sum(1 for item in items if item.state == "stopped" and item.resumable)
        finished = sum(counts.values())
        progress_total = 0.0
        for item in items:
            if item.state in counts:
                progress_total += 1.0
            elif item.state == "running":
                progress_total += float(item.progress) * 0.95
        if queue.stopping:
            title = self.tr("Stopping downloads…")
            detail = ""
        elif active:
            title = self.tr("Downloading item {index} of {total}").format(
                index=min(total, finished + 1), total=total
            )
            detail = self.tr("You can switch pages; please keep the app open")
        else:
            if counts["done"] == total:
                title = self.tr("All downloads finished")
            elif queue.fatal_reason == "disk_full":
                title = self.tr("Download stopped: not enough disk space")
            elif queue.fatal_reason == "permission_error":
                title = self.tr("Download stopped: folder is not writable")
            else:
                title = self.tr("Batch download ended")
            parts: list[str] = []
            if counts["done"]:
                parts.append(self.tr("{count} succeeded").format(count=counts["done"]))
            if counts["failed"]:
                parts.append(self.tr("{count} failed").format(count=counts["failed"]))
            if counts["skipped"]:
                parts.append(self.tr("{count} skipped").format(count=counts["skipped"]))
            if counts["stopped"]:
                parts.append(self.tr("{count} stopped").format(count=counts["stopped"]))
            detail = self.tr(", ").join(parts)
        restarted = any(item.key == PYTORCH_KEY and item.state == "done" for item in items)
        retry_possible = (not active) and (counts["failed"] > 0 or resumable > 0)
        return {
            "visible": True,
            "active": active,
            "clean": (not active) and counts["done"] == total,
            "title": title,
            "detail": detail,
            "progress": float(progress_total) / float(total),
            "canStop": active and not queue.stopping,
            "canRetry": retry_possible,
            "retryText": self.tr("Retry unfinished items") if resumable > 0 else self.tr("Retry failed items"),
            "restartHint": self.tr("PyTorch is installed. Restart HMET to use it.") if (restarted and not active) else "",
            "networkHint": self._network_hint_text() if not active else "",
        }

    def _network_hint_text(self) -> str:
        return str(getattr(self._network_hint_source, "networkHint", "") or "")

    def _compute_task_alert(self) -> bool:
        queue = self._download_queue
        if queue is None or queue.active:
            return False
        return any(item.state == "failed" for item in queue.items())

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
        """Running activity tasks plus running and queued batch downloads."""
        return self._running_count

    @Property("QVariantMap", notify=tasksChanged)
    def downloadSummary(self) -> dict:
        return dict(self._download_summary)

    @Property(bool, notify=tasksChanged)
    def taskAlert(self) -> bool:
        """True when nothing is active and at least one download failed."""
        return self._task_alert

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

    def _task_row(self, index: int) -> dict | None:
        if 0 <= int(index) < len(self._tasks):
            return self._tasks[int(index)]
        return None

    @Slot(int)
    def skipTask(self, index: int) -> None:
        """Skip the running download row; activity rows have no skip."""
        row = self._task_row(index)
        if row is None or row.get("kind") != "download" or not row.get("canSkip"):
            return
        if self._download_queue is not None:
            self._download_queue.skip_current()

    @Slot(int)
    def retryTask(self, index: int) -> None:
        row = self._task_row(index)
        if row is not None and row.get("kind") == "download":
            if row.get("canRetry") and self._download_queue is not None:
                self._download_queue.retry(str(row["id"])[len("download:"):])
            return
        # Activity retry is not wired to a backend yet; record the request only.
        log_event("ui.task_retry_requested", "Task retry requested from task centre", level="INFO", index=index)

    @Slot()
    def stopDownloads(self) -> None:
        if self._download_queue is not None:
            self._download_queue.stop_all()

    @Slot()
    def retryDownloads(self) -> None:
        if self._download_queue is not None:
            self._download_queue.retry_unfinished()

    @Slot(float, float, float, float)
    def openTaskCentre(self, x: float, y: float, width: float, height: float) -> None:
        """Open the task panel at the button; unlike toggleTaskCentre it never closes it."""
        self._task_anchor = (float(x), float(y), float(width), float(height))
        self._set_task_centre_open(True)

    @Slot(int, float, float)
    def launchDownloads(self, count: int, gx: float, gy: float) -> None:
        self.downloadLaunchRequested.emit(int(count), float(gx), float(gy))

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

    # ------------------------------------------------------------------
    # AI assist: top-bar ask field and bubble
    # ------------------------------------------------------------------
    def _on_ai_enabled_changed(self, enabled: bool) -> None:
        if not enabled:
            self._set_ask_open(False)
        self.aiEnabledChanged.emit()

    @Property(bool, notify=aiEnabledChanged)
    def aiEnabled(self) -> bool:
        return bool(self._ai_assist is not None and self._ai_assist.enabled)

    @Property(QObject, notify=aiEnabledChanged)
    def ask(self) -> QObject | None:
        """The conversation (AskViewModel) while AI assist is on, else None."""
        if not self.aiEnabled:
            return None
        return getattr(self._ai_assist, "ask_vm", None)

    @Property(bool, notify=askOpenChanged)
    def askOpen(self) -> bool:
        return self._ask_open

    @Property(bool, notify=askShownChanged)
    def askShown(self) -> bool:
        """True while the bubble widget is on screen (opening, open or closing)."""
        return self._ask_shown

    @Slot()
    def openAsk(self) -> None:
        if self.aiEnabled:
            self._set_ask_open(True)

    @Slot()
    def dismissAsk(self) -> None:
        self._set_ask_open(False)

    def set_ask_shown(self, shown: bool) -> None:
        shown = bool(shown)
        if shown != self._ask_shown:
            self._ask_shown = shown
            self.askShownChanged.emit()

    def _set_ask_open(self, open_: bool) -> None:
        open_ = bool(open_)
        if open_ != self._ask_open:
            self._ask_open = open_
            self.askOpenChanged.emit()

    def _set_task_centre_open(self, open_: bool) -> None:
        if open_ != self._task_centre_open:
            self._task_centre_open = open_
            self.taskCentreOpenChanged.emit()
