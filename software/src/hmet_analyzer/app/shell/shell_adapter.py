"""Adapter bridging ShellController navigation requests to MainWindow."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from typing import TYPE_CHECKING

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute

if TYPE_CHECKING:
    from hmet_analyzer.app.windows.main_window import MainWindow


class MainWindowShellAdapter:
    """Routes shell navigation keys through MainWindow's existing guards."""

    def __init__(self, window: MainWindow) -> None:
        self._window = window

    @property
    def _bootstrap(self):
        return self._window.bootstrap

    def open_welcome(self) -> None:
        if self._window._block_route_for_settings_draft(PrimaryRoute.WELCOME):
            return
        self._window.router.navigate(PrimaryRoute.WELCOME)

    def open_project_page(self, index: int) -> None:
        if self._window._block_route_for_settings_draft(PrimaryRoute.PROJECT):
            return
        if not getattr(self._bootstrap.state, "active_project_id", None):
            self._window._on_route_blocked(
                PrimaryRoute.PROJECT.value,
                QCoreApplication.translate(
                    "ShellController",
                    "Open or create a project before entering this workspace.",
                ),
            )
            return
        self._window.router.navigate(PrimaryRoute.PROJECT)
        if self._window.router.current_route != PrimaryRoute.PROJECT:
            return
        self._bootstrap.project_workspace.switch_sub_page(index)

    def open_analysis_page(self, index: int) -> None:
        if self._window.router.current_route == PrimaryRoute.ANALYSIS:
            self._window._on_analysis_dock_tab_selected(index)
            return
        if self._window._block_route_for_settings_draft(PrimaryRoute.ANALYSIS):
            return
        stack = self._bootstrap.analysis_workspace.stack
        if 0 <= index < stack.count():
            stack.setCurrentIndex(index)
        self._window._request_primary_route(PrimaryRoute.ANALYSIS)
        if self._window.router.current_route != PrimaryRoute.ANALYSIS:
            return
        self._bootstrap.analysis_workspace.switch_sub_page(index, force=True)

    def open_statistics(self) -> None:
        self._window._request_primary_route(PrimaryRoute.RESULTS)
        if self._window.router.current_route != PrimaryRoute.RESULTS:
            return
        results = getattr(self._bootstrap, "results_workspace", None)
        step_stack = getattr(results, "page9_step_stack", None)
        steps = getattr(results, "_PAGE9_STEPS", ())
        apply_step = getattr(results, "_apply_page9_step", None)
        if (
            step_stack is not None
            and steps
            and callable(apply_step)
            and step_stack.currentIndex() == len(steps) - 1
        ):
            apply_step(0)

    def open_export(self) -> None:
        self._window._request_primary_route(PrimaryRoute.RESULTS)
        if self._window.router.current_route != PrimaryRoute.RESULTS:
            return
        results = getattr(self._bootstrap, "results_workspace", None)
        steps = getattr(results, "_PAGE9_STEPS", ())
        apply_step = getattr(results, "_apply_page9_step", None)
        if steps and callable(apply_step):
            apply_step(len(steps) - 1)

    def open_settings(self) -> None:
        self._window._request_primary_route(PrimaryRoute.SETTINGS)

    def open_project_switcher(self) -> None:
        if self._window._block_route_for_settings_draft(PrimaryRoute.PROJECT):
            return
        self._window._request_primary_route(PrimaryRoute.PROJECT)

    def project_name(self) -> str:
        project_id = getattr(self._bootstrap.state, "active_project_id", None)
        context = getattr(self._bootstrap.project_context, "current_context", None)
        if project_id and context is not None:
            return str(getattr(context, "name", "") or "")
        return ""

    def project_path(self) -> str:
        project_id = getattr(self._bootstrap.state, "active_project_id", None)
        if not project_id:
            return ""
        project_ws = getattr(self._bootstrap, "project_workspace", None)
        selection_page = getattr(project_ws, "project_selection_page", None)
        if selection_page is not None and hasattr(selection_page, "project_path_for_id"):
            path = selection_page.project_path_for_id(project_id)
            if path is not None:
                return str(path)
        return ""
