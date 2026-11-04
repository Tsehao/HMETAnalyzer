"""Global Application Session State."""

from __future__ import annotations

from dataclasses import dataclass
from PySide6.QtCore import QObject, Signal


@dataclass
class AppSessionStateData:
    active_project_id: str | None = None
    active_recording_id: str | None = None


class AppSessionState(QObject):
    """Central app state holder emitting change signals."""

    project_changed = Signal(object)  # str | None
    recording_changed = Signal(object)  # str | None

    def __init__(self) -> None:
        super().__init__()
        self._data = AppSessionStateData()

    @property
    def active_project_id(self) -> str | None:
        return self._data.active_project_id

    @active_project_id.setter
    def active_project_id(self, project_id: str | None) -> None:
        if self._data.active_project_id != project_id:
            self._data.active_project_id = project_id
            self.project_changed.emit(project_id)

    @property
    def active_recording_id(self) -> str | None:
        return self._data.active_recording_id

    @active_recording_id.setter
    def active_recording_id(self, recording_id: str | None) -> None:
        if self._data.active_recording_id != recording_id:
            self._data.active_recording_id = recording_id
            self.recording_changed.emit(recording_id)
