"""Project management, source inspection/import and model-link verification."""
from __future__ import annotations

from typing import Any, Callable, Mapping, Optional
from headgaze_v01.api.contracts import (
    ImportStoragePreflightRequest,
    ImportStoragePreflightResponse,
    CreateProjectRequest,
    GetProjectRequest,
    InspectSourceRequest,
    JobSummary,
    ListProjectsRequest,
    MoveProjectReceipt,
    MoveProjectRequest,
    ProgressEvent,
    QuickInspectSourceFilesRequest,
    QuickSourceFileInspection,
    ProjectListResponse,
    ProjectSummary,
    SourceInspection,
    StartImportRequest,
)
from headgaze_v01.application.jobs import CancellationToken
from headgaze_v01.application.model_asset_import_service import verified_link_paths
from headgaze_v01.domain.manifests import RecordingManifest


class ProjectFacade:
    """Mixin for ``HeadGazeEngine``: Project management, source inspection/import and model-link verification. Methods use the engine's ``self.<service>`` attributes."""

    @staticmethod
    def verified_model_link_paths(links: Mapping[str, Any]) -> dict[str, str]:
        """Project saved model-import links to ``asset_key -> path`` for resolvers.

        Only ``sha256_verified=True`` entries are returned; nothing is written to
        the environment, so a moved file surfaces as a missing checkpoint.
        """
        return verified_link_paths(links)

    # Project Management
    def create_project(self, request: CreateProjectRequest) -> ProjectSummary:
        return self.project_service.create_project(request)

    def project_name_exists(self, name: str) -> bool:
        return self.project_service.project_name_exists(name)

    def project_storage_mode(self, project_id: str) -> str:
        """Return ``relative_link`` for a uniformly relative-linked project, else ``copy_all``.

        Preserves a project's import mode on metadata edits.  An empty project,
        mixed modes, or any read failure (including one malformed old manifest)
        yields ``copy_all``.
        """
        try:
            project_recordings = self.store.project_path(project_id) / "recordings"
            manifests = sorted(
                project_recordings.glob("*/manifest.json"),
                key=lambda path: path.parent.name.casefold(),
            )
            if not manifests:
                return "copy_all"
            modes: set[str] = set()
            for path in manifests:
                model = self.store.read_json_model(path, RecordingManifest)
                modes.add(model.source_summary.storage_mode)
            return "relative_link" if modes == {"relative_link"} else "copy_all"
        except Exception:
            # Metadata edits and legacy source re-imports must remain usable
            # even if one old recording manifest is malformed.
            return "copy_all"

    def get_project(self, request: GetProjectRequest) -> ProjectSummary:
        return self.project_service.get_project(request)

    def list_projects(self, request: Optional[ListProjectsRequest] = None) -> ProjectListResponse:
        req = request or ListProjectsRequest(limit=50, offset=0)
        return self.project_service.list_projects(req)

    def set_active_recording(self, project_id: str, recording_id: str) -> None:
        self.project_service.set_active_recording(project_id, recording_id)

    def update_project(
        self, project_id: str, name: Optional[str] = None, description: Optional[str] = None
    ) -> ProjectSummary:
        return self.project_service.update_project(project_id, name=name, description=description)

    def move_project(self, request: MoveProjectRequest) -> MoveProjectReceipt:
        return self.project_service.move_project(request)

    def delete_project(self, project_id: str) -> None:
        self.project_service.delete_project(project_id)

    # Source Inspection & Import
    def inspect_source(self, request: InspectSourceRequest) -> SourceInspection:
        return self.import_service.inspect_source(request)

    def preflight_import_storage(
        self, request: ImportStoragePreflightRequest
    ) -> ImportStoragePreflightResponse:
        return self.import_service.preflight_storage(request)

    def quick_inspect_source_files(
        self, request: QuickInspectSourceFilesRequest
    ) -> QuickSourceFileInspection:
        return self.source_file_inspection_service.quick_inspect(request)

    def start_import(
        self,
        request: StartImportRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> JobSummary:
        return self.import_service.execute_import_job(
            request=request,
            cancellation=cancellation,
            progress_callback=progress_callback,
        )
