"""Project port — protocol contract for project-level operations.

Controllers depend on this protocol; concrete implementations live in
``infrastructure/v01/project_adapter.py`` (CP2) or a future fake.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ProjectView:
    """Immutable, GUI-friendly summary of one project.

    Attributes:
        project_id: Unique project identifier (e.g. ``"prj_my-experiment"``).
        name: Human-readable project display name.
        created_at_utc: Project creation timestamp in UTC.
        recording_count: Number of imported recordings.
        last_active_recording_id: Optional ID of the last active recording.
    """

    project_id: str
    name: str
    created_at_utc: datetime
    recording_count: int
    last_active_recording_id: str | None = None
    description: str | None = None
    project_path: str | None = None


@dataclass(frozen=True)
class ProjectMoveView:
    """Application-level receipt for a completed single-project migration."""

    project_id: str
    old_workspace_root: Path
    new_workspace_root: Path


class ProjectPort(Protocol):
    """Defines what the GUI needs from any project backend."""

    def create_project(
        self,
        name: str,
        description: str | None = None,
    ) -> ProjectView:
        """Create a new project and return its summary."""
        ...

    def project_name_exists(self, name: str) -> bool:
        """Return whether a display name is already used in this workspace."""
        ...

    def list_projects(
        self,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ProjectView]:
        """Return a paginated list of projects, newest first."""
        ...

    def get_project(self, project_id: str) -> ProjectView:
        """Return the summary for a single project.

        Raises ``UserError`` if the project does not exist.
        """
        ...

    def set_active_recording(
        self,
        project_id: str,
        recording_id: str,
    ) -> None:
        """Persist the last active recording ID for the given project."""
        ...

    def update_project(
        self,
        project_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> ProjectView:
        """Update an existing project name or description."""
        ...

    def move_project(
        self,
        project_id: str,
        destination_workspace_root: Path,
    ) -> ProjectMoveView:
        """Move exactly one complete project package to a new workspace root."""
        ...

    def delete_project(self, project_id: str) -> None:
        """Delete a project workspace directory and its contents."""
        ...
