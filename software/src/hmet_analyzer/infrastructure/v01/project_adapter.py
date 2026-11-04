"""V01 Project Adapter implementing ProjectPort."""

from __future__ import annotations

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import (
    CreateProjectRequest,
    GetProjectRequest,
    ListProjectsRequest,
    MoveProjectRequest,
)
from headgaze_v01.api.errors import HeadGazeError

from pathlib import Path

from hmet_analyzer.application.ports.project_port import (
    ProjectMoveView,
    ProjectPort,
    ProjectView,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class V01ProjectAdapter(ProjectPort):
    """Adapts HeadGazeEngine project services to ProjectPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def create_project(self, name: str, description: str | None = None) -> ProjectView:
        try:
            req = CreateProjectRequest(project_name=name, description=description)
            summary = self._engine.create_project(req)
            return ProjectView(
                project_id=summary.project_id,
                name=summary.name,
                created_at_utc=summary.created_at_utc,
                recording_count=summary.recording_count,
                last_active_recording_id=summary.last_active_recording_id,
                description=summary.description,
                project_path=str(self._engine.filesystem_store.project_path(summary.project_id)),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def project_name_exists(self, name: str) -> bool:
        return self._engine.project_name_exists(name)

    def list_projects(self, limit: int = 50, offset: int = 0) -> list[ProjectView]:
        try:
            req = ListProjectsRequest(limit=limit, offset=offset)
            res = self._engine.list_projects(req)
            return [
                ProjectView(
                    project_id=p.project_id,
                    name=p.name,
                    created_at_utc=p.created_at_utc,
                    recording_count=p.recording_count,
                    last_active_recording_id=p.last_active_recording_id,
                    description=p.description,
                    project_path=str(self._engine.filesystem_store.project_path(p.project_id)),
                )
                for p in res.projects
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_project(self, project_id: str) -> ProjectView:
        try:
            req = GetProjectRequest(project_id=project_id)
            summary = self._engine.get_project(req)
            return ProjectView(
                project_id=summary.project_id,
                name=summary.name,
                created_at_utc=summary.created_at_utc,
                recording_count=summary.recording_count,
                last_active_recording_id=summary.last_active_recording_id,
                description=summary.description,
                project_path=str(self._engine.filesystem_store.project_path(summary.project_id)),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def set_active_recording(self, project_id: str, recording_id: str) -> None:
        try:
            self._engine.set_active_recording(project_id, recording_id)
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def update_project(
        self, project_id: str, name: str | None = None, description: str | None = None
    ) -> ProjectView:
        try:
            summary = self._engine.update_project(project_id, name=name, description=description)
            return ProjectView(
                project_id=summary.project_id,
                name=summary.name,
                created_at_utc=summary.created_at_utc,
                recording_count=summary.recording_count,
                last_active_recording_id=summary.last_active_recording_id,
                description=summary.description,
                project_path=str(self._engine.filesystem_store.project_path(summary.project_id)),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def move_project(
        self, project_id: str, destination_workspace_root: Path
    ) -> ProjectMoveView:
        try:
            receipt = self._engine.move_project(
                MoveProjectRequest(
                    project_id=project_id,
                    destination_workspace_root=str(destination_workspace_root),
                )
            )
            return ProjectMoveView(
                project_id=receipt.project_id,
                old_workspace_root=Path(receipt.old_workspace_root),
                new_workspace_root=Path(receipt.new_workspace_root),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def delete_project(self, project_id: str) -> None:
        try:
            self._engine.delete_project(project_id)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
