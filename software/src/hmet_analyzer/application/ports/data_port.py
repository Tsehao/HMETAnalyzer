"""Data Port — Protocol for recording listings and gaze data access."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.project import RecordingDetailView


class DataPort(Protocol):
    """Protocol decoupling project controllers from V01 data service."""

    def list_recordings(
        self,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RecordingDetailView]:
        """Return paginated recordings for a project."""
        ...

    def list_recordings_lightweight(
        self,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[RecordingDetailView]:
        """Return fast manifest-only recordings for project activation without source scanning."""
        return self.list_recordings(project_id, limit=limit, offset=offset)

    def get_recording_detail(
        self,
        project_id: str,
        recording_id: str,
    ) -> RecordingDetailView:
        """Return detail for a single recording."""
        ...

