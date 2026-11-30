"""Resolve a user-selected folder to a V01 workspace and project."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.engine_factory import create_engine
from hmet_analyzer.infrastructure.v01.project_adapter import V01ProjectAdapter
from PySide6.QtCore import QCoreApplication


@dataclass(frozen=True)
class V01ProjectLocation:
    workspace_root: Path
    project_id: str


def locate_v01_project(selected_path: Path) -> V01ProjectLocation:
    """Accept a workspace root, ``projects`` folder, or concrete project folder."""
    selected = Path(selected_path).expanduser().resolve()
    candidates: list[tuple[Path, str | None]] = []
    if selected.parent.name == "projects":
        candidates.append((selected.parent.parent, selected.name))
    if selected.name == "projects":
        candidates.append((selected.parent, None))
    candidates.append((selected, None))

    seen: set[Path] = set()
    for workspace_root, requested_id in candidates:
        if workspace_root in seen or not workspace_root.is_dir():
            continue
        seen.add(workspace_root)
        try:
            projects = V01ProjectAdapter(create_engine(workspace_root)).list_projects()
        except Exception:
            continue
        if requested_id is not None:
            if any(project.project_id == requested_id for project in projects):
                return V01ProjectLocation(workspace_root, requested_id)
            # Newer projects live in name-based directories; resolve the
            # selected folder back to its project id via the store mapping.
            for project in projects:
                if Path(project.project_path).name.casefold() == requested_id.casefold():
                    return V01ProjectLocation(workspace_root, project.project_id)
            continue
        if len(projects) == 1:
            return V01ProjectLocation(workspace_root, projects[0].project_id)

    raise UserError(
        code="PROJECT_FOLDER_NOT_FOUND",
        title=QCoreApplication.translate("V01ProjectLocation", "Cannot open project"),
        message=(
            QCoreApplication.translate("V01ProjectLocation", "The selected folder is not a valid HMET project. Select the project workspace, or a specific prj_* project folder inside the projects folder.")
        ),
        retryable=True,
    )
