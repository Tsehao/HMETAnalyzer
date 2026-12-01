"""Port for the project-level Summary recording read model."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.summary_recording import SummaryRecordingsView


class SummaryRecordingPort(Protocol):
    """Read-only source-aware Summary aggregation boundary."""

    def list_summary_recordings(
        self,
        project_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> SummaryRecordingsView:
        """Return all Summary rows in one project-level request."""
        ...
