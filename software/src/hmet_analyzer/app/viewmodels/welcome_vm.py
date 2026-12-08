"""View-model for the QML Welcome page (Q5.13, T4 standalone launch surface)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QSettings, QUrl, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.app.workspace_paths import resolve_recent_project_path
from hmet_analyzer.version import app_version_display, app_version_tag

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"


def _app_version() -> str:
    """``v0.1.5``-style version, from ``hmet_analyzer.version``."""
    return app_version_tag()


def _initials(name: str) -> str:
    parts = [p for p in name.replace("_", " ").replace("-", " ").split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (name[:2] or "PR").upper()


class WelcomeViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``WelcomePage``'s contract."""

    create_requested = Signal()
    open_requested = Signal(object)  # Path
    settings_requested = Signal()

    recentChanged = Signal()
    loadingChanged = Signal()
    pageVisibleChanged = Signal()

    LAST_PROJECT_DIR_KEY = "recent/last_opened_project_directory"
    RECENT_PROJECTS_KEY = "recent/opened_project_paths"
    MAX_RECENT_PROJECTS = 3

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        settings: QSettings | None = None,
        project_path_map_file: Path | None = None,
        repository_root: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings or QSettings("HMET", "HMET Analyzer")
        self._project_path_map_file = project_path_map_file
        self._repository_root = repository_root
        self._recent_project_paths = self._load_recent_project_paths()
        self._demo_recent_projects: list[dict[str, str]] | None = None
        self._opening = False
        self._card_elsewhere = False
        self._stage_text = ""
        self._progress_value = -1.0  # < 0 means indeterminate
        self._page_visible = False

    # ------------------------------------------------------------------
    # Public methods matching WelcomePage
    # ------------------------------------------------------------------
    @property
    def recent_project_entries(self) -> tuple[Path, ...]:
        return tuple(self._recent_project_paths)

    def _load_recent_project_paths(self) -> list[Path]:
        raw = self._settings.value(self.RECENT_PROJECTS_KEY, [])
        if isinstance(raw, str):
            raw = [raw]
        paths: list[Path] = []
        for value in raw or []:
            candidate = resolve_recent_project_path(
                str(value),
                mapping_file=self._project_path_map_file,
                repository_root=self._repository_root,
            )
            if candidate.is_dir() and candidate not in paths:
                paths.append(candidate)
            if len(paths) >= self.MAX_RECENT_PROJECTS:
                break
        return paths

    def remember_opened_project(self, selected_path: Path) -> None:
        resolved = Path(selected_path).expanduser().resolve()
        if resolved.parent.name == "projects":
            resolved = resolved.parent.parent
        elif resolved.name == "projects":
            resolved = resolved.parent
        self._settings.setValue(self.LAST_PROJECT_DIR_KEY, str(resolved))
        project_path = Path(selected_path).expanduser().resolve()
        self._recent_project_paths = [
            project_path,
            *[path for path in self._recent_project_paths if path != project_path],
        ][: self.MAX_RECENT_PROJECTS]
        self._settings.setValue(
            self.RECENT_PROJECTS_KEY,
            [str(path) for path in self._recent_project_paths],
        )
        self._settings.sync()
        self.recentChanged.emit()

    def forget_project_path(self, selected_path: Path) -> None:
        project_path = Path(selected_path).expanduser().resolve()
        filtered = [
            p
            for p in self._recent_project_paths
            if p.expanduser().resolve() != project_path
        ]
        if len(filtered) == len(self._recent_project_paths):
            return
        self._recent_project_paths = filtered
        self._settings.setValue(
            self.RECENT_PROJECTS_KEY,
            [str(path) for path in self._recent_project_paths],
        )
        self._settings.sync()
        self.recentChanged.emit()

    def set_project_opening(
        self, opening: bool, stage_text: str | None = None
    ) -> None:
        self._opening = bool(opening)
        if stage_text:
            self._stage_text = stage_text
        if not self._opening:
            self._progress_value = -1.0
        self.loadingChanged.emit()

    def set_loading_stage(self, stage_text: str) -> None:
        self._stage_text = stage_text
        self.loadingChanged.emit()

    def set_stage_busy(self, stage_text: str) -> None:
        self._stage_text = stage_text
        self._progress_value = -1.0
        self.loadingChanged.emit()

    def set_stage_progress(
        self, completed: int, total: int, stage_text: str
    ) -> None:
        self._stage_text = stage_text
        if total > 0:
            self._progress_value = max(0.0, min(1.0, completed / float(total)))
        else:
            self._progress_value = -1.0
        self.loadingChanged.emit()

    def set_demo_recent_projects(self, rows: list[dict[str, str]]) -> None:
        self._demo_recent_projects = [dict(r) for r in (rows or ())]
        self.recentChanged.emit()

    def _on_open_clicked(self) -> None:
        self.browseAndOpen()

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    @Property(str, constant=True)
    def appVersion(self) -> str:
        return _app_version()

    @Property(str, constant=True)
    def appVersionDisplay(self) -> str:
        return app_version_display(with_v=True, separator=" · ")

    @Property("QVariantList", notify=recentChanged)
    def recentProjects(self) -> list[dict[str, str]]:
        if self._demo_recent_projects is not None:
            return list(self._demo_recent_projects)
        rows: list[dict[str, str]] = []
        for idx, p in enumerate(self._recent_project_paths[: self.MAX_RECENT_PROJECTS]):
            name = p.name or str(p)
            try:
                mtime = datetime.fromtimestamp(p.stat().st_mtime)
                date_str = mtime.strftime("%b %d")
            except OSError:
                date_str = ""
            rows.append(
                {
                    "index": str(idx),
                    "name": name,
                    "initials": _initials(name),
                    "path": str(p),
                    "date": date_str,
                }
            )
        return rows

    @Property(bool, notify=loadingChanged)
    def opening(self) -> bool:
        return self._opening

    @Property(bool, notify=loadingChanged)
    def loadingCardElsewhere(self) -> bool:
        """True while the project-open card is drawn by its own view (loading_overlay)."""
        return self._card_elsewhere

    def set_loading_card_elsewhere(self, elsewhere: bool) -> None:
        if self._card_elsewhere != bool(elsewhere):
            self._card_elsewhere = bool(elsewhere)
            self.loadingChanged.emit()

    @Property(str, notify=loadingChanged)
    def stageText(self) -> str:
        return self._stage_text or self.tr("Opening project…")

    @Property(float, notify=loadingChanged)
    def progressValue(self) -> float:
        return self._progress_value

    def set_page_visible(self, visible: bool) -> None:
        if self._page_visible != bool(visible):
            self._page_visible = bool(visible)
            self.pageVisibleChanged.emit()

    @Property(bool, notify=pageVisibleChanged)
    def pageVisible(self) -> bool:
        return self._page_visible

    @Property(str, constant=True)
    def heroAssetsUrl(self) -> str:
        return QUrl.fromLocalFile(str(_ASSETS_DIR / "welcome")).toString()

    @Property(str, constant=True)
    def logoImageUrl(self) -> str:
        p = _ASSETS_DIR / "hmet_mono_256.png"
        return QUrl.fromLocalFile(str(p)).toString() if p.is_file() else ""

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot()
    def requestCreate(self) -> None:
        if not self._opening:
            self.create_requested.emit()

    @Slot()
    def browseAndOpen(self) -> None:
        if self._opening:
            return
        initial_dir = str(self._settings.value(self.LAST_PROJECT_DIR_KEY, ""))
        if not initial_dir or not Path(initial_dir).is_dir():
            initial_dir = str(Path.home())
        dir_path = QFileDialog.getExistingDirectory(
            None, self.tr("Open Project Directory"), initial_dir
        )
        if dir_path:
            self.open_requested.emit(Path(dir_path))

    @Slot(str)
    def openRecent(self, path_str: str) -> None:
        if not self._opening and path_str:
            self.open_requested.emit(Path(path_str))

    @Slot()
    def openSettings(self) -> None:
        self.settings_requested.emit()
