"""Mapping version and branch listing, plus version approve/delete.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.application.dto.review import MappingBranchView, MappingVersionView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class MappingVersionsMixin:
    """Mapping version and branch listing, plus version approve/delete."""

    def list_mapping_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingVersionView]:
        try:
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            metadata_getter = getattr(
                self._engine,
                "get_mapping_run_display_metadata",
                None,
            )
            run_metadata = (
                metadata_getter(project_id, recording_id, mapping_run_id)
                if callable(metadata_getter)
                else {}
            )
            run_created_at = str(
                (run_metadata or {}).get("created_at_utc") or ""
            ).strip() or None
            run_node_id = str(
                (run_metadata or {}).get("node_id") or ""
            ).strip() or None
            return [
                self._version_view(
                    version,
                    mapping_run_created_at_utc=run_created_at,
                    mapping_run_node_id=run_node_id,
                )
                for version in versions
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_mapping_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingBranchView]:
        try:
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            return [self._branch_view(branch) for branch in branches]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def approve_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> MappingVersionView:
        try:
            version = self._engine.approve_mapping_version(
                project_id,
                recording_id,
                version_id,
            )
            return self._version_view(version)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title=QCoreApplication.translate("MappingVersionsMixin", "Mapping version cannot be approved"),
                message=str(e),
                retryable=False,
            ) from e

    def delete_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> None:
        try:
            self._engine.delete_mapping_version(
                project_id,
                recording_id,
                version_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_VERSION_DELETE_FAILED",
                title=QCoreApplication.translate("MappingVersionsMixin", "Cannot delete the mapping version"),
                message=str(e),
                retryable=False,
            ) from e
