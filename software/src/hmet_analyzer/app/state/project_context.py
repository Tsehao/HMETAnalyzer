"""Project Context state management for Project Workspace."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.project import ProjectContext


class ProjectContextManager(QObject):
    """Manages active ProjectContext and emits state change signals."""

    context_changed = Signal(object)  # ProjectContext

    def __init__(self) -> None:
        super().__init__()
        self._current_context: ProjectContext | None = None

    @property
    def current_context(self) -> ProjectContext | None:
        return self._current_context

    def set_context(self, context: ProjectContext) -> None:
        self._current_context = context
        self.context_changed.emit(context)

    def clear_context(self, *, expected_project_id: str | None = None) -> bool:
        """Clear the active project, optionally only if it matches an ID."""
        current = self._current_context
        if current is None:
            return False
        if expected_project_id is not None and current.project_id != expected_project_id:
            return False
        self._current_context = None
        self.context_changed.emit(None)
        return True
