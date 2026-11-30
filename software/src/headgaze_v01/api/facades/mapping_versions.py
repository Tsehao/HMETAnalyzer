"""Mapping version graph, branch, publish and artifact accessors for ``HeadGazeEngine``."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from headgaze_v01.application.aoi.models import MappingBranch, MappingVersion


class MappingVersionsFacade:
    """Mixin for ``HeadGazeEngine``: mapping version and branch operations. Methods delegate to ``self.mapping_version_service`` without changing its semantics."""

    def list_mapping_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        analysis_source_id: str | None = None,
    ) -> list[MappingVersion]:
        """List the mapping versions of one mapping run."""
        return self.mapping_version_service.list_versions(
            project_id,
            recording_id,
            mapping_run_id,
            analysis_source_id=analysis_source_id,
        )

    def get_mapping_run_display_metadata(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> dict[str, str]:
        """Return manifest-backed display metadata for one mapping run."""
        return self.mapping_version_service.get_mapping_run_display_metadata(
            project_id, recording_id, mapping_run_id
        )

    def get_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> MappingVersion:
        """Return one mapping version; raises when it does not exist."""
        return self.mapping_version_service.get_version(project_id, recording_id, version_id)

    def list_mapping_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingBranch]:
        """List the branches of one mapping run."""
        return self.mapping_version_service.list_branches(project_id, recording_id, mapping_run_id)

    def get_mapping_branch(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
    ) -> MappingBranch:
        """Return one mapping branch; raises when it does not exist."""
        return self.mapping_version_service.get_branch(project_id, recording_id, branch_id)

    def create_mapping_branch(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        from_version_id: str,
        branch_name: str,
        *,
        created_by: str | None = None,
    ) -> MappingBranch:
        """Create a named branch forked from an existing mapping version."""
        return self.mapping_version_service.create_branch(
            project_id,
            recording_id,
            mapping_run_id,
            from_version_id,
            branch_name,
            created_by=created_by,
        )

    def ensure_mapping_edit_branch(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        from_version_id: str,
        *,
        created_by: str | None = None,
    ) -> MappingBranch:
        """Return an active edit branch whose head is ``from_version_id``."""
        return self.mapping_version_service.ensure_edit_branch(
            project_id,
            recording_id,
            mapping_run_id,
            from_version_id,
            created_by=created_by,
        )

    def commit_recomputed_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        parent_version_id: str,
        staging_path: Path,
        *,
        created_by: str | None = None,
        idempotency_key: str | None = None,
        source_bundle_hash: str | None = None,
        operation_manifest_ref: str | None = None,
        analysis_source_id: str | None = None,
        analysis_source_kind: str | None = None,
        source_video_sha256: str | None = None,
        transfer_run_id: str | None = None,
        alignment_id: str | None = None,
        event_projection_id: str | None = None,
    ) -> MappingVersion:
        """Commit a staged recompute result as a new child mapping version."""
        return self.mapping_version_service.commit_recomputed_version(
            project_id,
            recording_id,
            branch_id,
            parent_version_id,
            staging_path,
            created_by=created_by,
            idempotency_key=idempotency_key,
            source_bundle_hash=source_bundle_hash,
            operation_manifest_ref=operation_manifest_ref,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
        )

    def mapping_artifact_file(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        filename: str,
    ) -> Path:
        """Resolve one immutable artifact file for a selected mapping version."""
        return self.mapping_version_service.artifact_file(
            project_id, recording_id, version_id, filename
        )

    def recover_mapping_staging(self, project_id: str, recording_id: str) -> list[str]:
        """Remove uncommitted recompute staging directories for one recording."""
        return self.mapping_version_service.recover_staging(project_id, recording_id)

    def delete_mapping_version(self, project_id: str, recording_id: str, version_id: str) -> None:
        """Delete one mapping version and its persisted artifacts."""
        self.mapping_version_service.delete_version(project_id, recording_id, version_id)

    def published_mapping_path(self, project_id: str, recording_id: str) -> Path:
        """Return the published-mapping record path without reading it."""
        return self.mapping_version_service.published_mapping_path(project_id, recording_id)
