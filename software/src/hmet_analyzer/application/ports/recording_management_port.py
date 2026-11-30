"""Port for source/recording deletion previews and commands."""

from __future__ import annotations

from typing import Protocol, Sequence

from hmet_analyzer.application.dto.summary_recording import (
    AnalysisSourceArtifactInventoryView,
    ProjectTrashView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
)


class RecordingManagementPort(Protocol):
    """Backend-owned management boundary; widgets never delete paths."""

    def get_recording_deletion_preview(
        self,
        project_id: str,
        recording_id: str,
    ) -> RecordingDeletionPreviewView:
        ...

    def get_source_artifact_inventory(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> AnalysisSourceArtifactInventoryView:
        ...

    def delete_source_artifacts(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        artifact_ids: Sequence[str],
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        ...

    def delete_analysis_sources(
        self,
        project_id: str,
        recording_id: str,
        source_ids: Sequence[str],
        *,
        cascade_source_artifacts: bool = False,
    ) -> RecordingDeletionReceiptView:
        ...

    def delete_recording(
        self,
        project_id: str,
        recording_id: str,
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        ...

    def empty_project_trash(
        self,
        project_id: str,
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        """Permanently remove only this project's recoverable trash."""
        ...

    def list_project_trash(self, project_id: str) -> ProjectTrashView:
        """List whole recordings that can be restored from project trash."""
        ...

    def restore_recording(
        self,
        project_id: str,
        trash_id: str,
        recording_id: str,
    ) -> RecordingDeletionReceiptView:
        """Move one trashed recording back without overwriting anything."""
        ...
