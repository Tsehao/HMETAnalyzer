"""Project Notes Port — Protocol for saving and retrieving analysis notes."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.analysis import RunNoteView


class ProjectNotesPort(Protocol):
    """Protocol for persisting user notes on recordings and analysis runs."""

    def save_note(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None,
        text: str,
    ) -> RunNoteView:
        """Save or update user note."""
        ...

    def get_note(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None = None,
    ) -> RunNoteView | None:
        """Retrieve user note if exists."""
        ...
