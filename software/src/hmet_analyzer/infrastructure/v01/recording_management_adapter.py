"""V01 adapter for Summary recording/source management commands."""

from __future__ import annotations

from pathlib import Path
from collections.abc import Sequence

from headgaze_v01.api.contracts import (
    DeleteAnalysisSourcesRequest,
    DeleteAnalysisSourceArtifactsRequest,
    DeleteRecordingRequest,
    GetAnalysisSourceArtifactInventoryRequest,
    GetRecordingDeletionPreviewRequest,
    EmptyProjectTrashRequest,
    ListProjectTrashRequest,
    RestoreRecordingRequest,
)
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.summary_recording import (
    AnalysisSourceArtifactInventoryView,
    AnalysisSourceArtifactView,
    AnalysisSourceDeletionItemView,
    ProjectTrashView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
    RecordingDependencyView,
    TrashedRecordingView,
)
from hmet_analyzer.application.ports.recording_management_port import RecordingManagementPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.application.core_text import translate_core


class V01RecordingManagementAdapter(RecordingManagementPort):
    """Expose only DTOs and intents to the application/UI layer."""

    def __init__(self, engine) -> None:
        self._engine = engine

    @staticmethod
    def _dependency(item) -> RecordingDependencyView:
        return RecordingDependencyView(
            dependency_id=item.dependency_id,
            kind=item.kind,
            display_name=translate_core(item.display_name),
            source_id=item.source_id,
            recording_id=item.recording_id,
            artifact_count=item.artifact_count,
            size_bytes=item.size_bytes,
            source_owned=item.source_owned,
            cleanup_supported=item.cleanup_supported,
            blocking=item.blocking,
            reason=item.reason,
        )

    @classmethod
    def _source_item(cls, item) -> AnalysisSourceDeletionItemView:
        return AnalysisSourceDeletionItemView(
            source_id=item.source_id,
            display_name=translate_core(item.display_name),
            kind=item.kind,
            status=item.status,
            created_at_utc=getattr(item, "created_at_utc", "") or "",
            available=item.available,
            deletable=item.deletable,
            size_bytes=item.size_bytes,
            core_size_bytes=getattr(item, "core_size_bytes", 0),
            owned_artifact_size_bytes=getattr(item, "owned_artifact_size_bytes", 0),
            shared_metadata_size_bytes=getattr(item, "shared_metadata_size_bytes", 0),
            reclaimable_size_bytes=getattr(item, "reclaimable_size_bytes", 0),
            dependencies=tuple(cls._dependency(dep) for dep in item.dependencies),
            blocked_reasons=tuple(item.blocked_reasons),
        )

    @classmethod
    def _preview(cls, result) -> RecordingDeletionPreviewView:
        return RecordingDeletionPreviewView(
            project_id=result.project_id,
            recording_id=result.recording_id,
            participant_id=result.participant_id,
            sources=tuple(cls._source_item(item) for item in result.sources),
            recording_dependencies=tuple(
                cls._dependency(item) for item in result.recording_dependencies
            ),
            can_delete_sources=result.can_delete_sources,
            can_delete_recording=result.can_delete_recording,
            blocked_reasons=tuple(result.blocked_reasons),
            confirmation_token=result.confirmation_token,
            recoverable=result.recoverable,
            trash_size_bytes=getattr(result, "trash_size_bytes", 0),
            trash_item_count=getattr(result, "trash_item_count", 0),
            can_empty_trash=getattr(result, "can_empty_trash", False),
            trash_confirmation_token=getattr(result, "trash_confirmation_token", None),
        )

    @staticmethod
    def _artifact(item) -> AnalysisSourceArtifactView:
        return AnalysisSourceArtifactView(
            artifact_id=item.artifact_id,
            project_id=item.project_id,
            recording_id=item.recording_id,
            analysis_source_id=item.analysis_source_id,
            kind=item.kind,
            display_name=translate_core(item.display_name),
            root_relative_path=item.root_relative_path,
            created_at_utc=item.created_at_utc,
            file_count=item.file_count,
            size_bytes=item.size_bytes,
            deletable=item.deletable,
            protected_reason=translate_core(item.protected_reason),
            dependencies=tuple(item.dependencies),
        )

    @classmethod
    def _artifact_inventory(cls, result) -> AnalysisSourceArtifactInventoryView:
        return AnalysisSourceArtifactInventoryView(
            project_id=result.project_id,
            recording_id=result.recording_id,
            analysis_source_id=result.analysis_source_id,
            source_display_name=result.source_display_name,
            source_kind=result.source_kind,
            source_status=result.source_status,
            source_created_at_utc=getattr(result, "source_created_at_utc", "") or "",
            source_root_relative_path=result.source_root_relative_path,
            source_size_bytes=result.source_size_bytes,
            source_core_size_bytes=getattr(result, "source_core_size_bytes", result.source_size_bytes),
            source_owned_artifact_size_bytes=getattr(result, "source_owned_artifact_size_bytes", 0),
            protected_shared_size_bytes=getattr(result, "protected_shared_size_bytes", 0),
            reclaimable_size_bytes=getattr(result, "reclaimable_size_bytes", result.source_size_bytes),
            source_file_count=result.source_file_count,
            immutable_source_core=result.immutable_source_core,
            artifacts=tuple(cls._artifact(item) for item in result.artifacts),
            blocked_reasons=tuple(result.blocked_reasons),
            can_delete_artifacts=result.can_delete_artifacts,
            confirmation_token=result.confirmation_token,
        )

    @staticmethod
    def _receipt(result) -> RecordingDeletionReceiptView:
        return RecordingDeletionReceiptView(
            operation_id=result.operation_id,
            project_id=result.project_id,
            recording_id=result.recording_id,
            status=result.status,
            deleted_source_ids=tuple(result.deleted_source_ids),
            trashed_paths=tuple(Path(path) for path in result.trashed_paths),
            cleaned_selection_recording_ids=tuple(result.cleaned_selection_recording_ids),
            cleaned_selection_source_ids=tuple(result.cleaned_selection_source_ids),
            deleted_artifact_ids=tuple(result.deleted_artifact_ids),
            deleted_artifact_count=result.deleted_artifact_count,
            recoverable=result.recoverable,
            reason=result.reason,
            moved_bytes=getattr(result, "moved_bytes", 0),
            reclaimed_bytes=getattr(result, "reclaimed_bytes", 0),
        )

    def get_recording_deletion_preview(
        self,
        project_id: str,
        recording_id: str,
    ) -> RecordingDeletionPreviewView:
        try:
            result = self._engine.get_recording_deletion_preview(
                GetRecordingDeletionPreviewRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                )
            )
            return self._preview(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def get_source_artifact_inventory(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> AnalysisSourceArtifactInventoryView:
        try:
            result = self._engine.get_analysis_source_artifact_inventory(
                GetAnalysisSourceArtifactInventoryRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                )
            )
            return self._artifact_inventory(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def delete_source_artifacts(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        artifact_ids: Sequence[str],
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        try:
            result = self._engine.delete_analysis_source_artifacts(
                DeleteAnalysisSourceArtifactsRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    artifact_ids=list(artifact_ids),
                    confirmation_token=confirmation_token,
                )
            )
            return self._receipt(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def delete_analysis_sources(
        self,
        project_id: str,
        recording_id: str,
        source_ids: Sequence[str],
        *,
        cascade_source_artifacts: bool = False,
    ) -> RecordingDeletionReceiptView:
        try:
            result = self._engine.delete_analysis_sources(
                DeleteAnalysisSourcesRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_ids=list(source_ids),
                    cascade_source_artifacts=cascade_source_artifacts,
                )
            )
            return self._receipt(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def delete_recording(
        self,
        project_id: str,
        recording_id: str,
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        try:
            result = self._engine.delete_recording(
                DeleteRecordingRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    confirmation_token=confirmation_token,
                )
            )
            return self._receipt(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def empty_project_trash(
        self,
        project_id: str,
        confirmation_token: str,
    ) -> RecordingDeletionReceiptView:
        try:
            result = self._engine.empty_project_trash(
                EmptyProjectTrashRequest(
                    project_id=project_id,
                    confirmation_token=confirmation_token,
                )
            )
            return self._receipt(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def list_project_trash(self, project_id: str) -> ProjectTrashView:
        try:
            result = self._engine.list_project_trash(
                ListProjectTrashRequest(project_id=project_id)
            )
            return ProjectTrashView(
                project_id=result.project_id,
                recordings=tuple(
                    TrashedRecordingView(
                        trash_id=item.trash_id,
                        recording_id=item.recording_id,
                        participant_id=item.participant_id,
                        trashed_at_utc=item.trashed_at_utc,
                        size_bytes=item.size_bytes,
                        can_restore=item.can_restore,
                        blocked_reason=item.blocked_reason,
                    )
                    for item in result.recordings
                ),
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def restore_recording(
        self,
        project_id: str,
        trash_id: str,
        recording_id: str,
    ) -> RecordingDeletionReceiptView:
        try:
            result = self._engine.restore_recording(
                RestoreRecordingRequest(
                    project_id=project_id,
                    trash_id=trash_id,
                    recording_id=recording_id,
                )
            )
            return self._receipt(result)
        except HeadGazeError as error:
            raise map_v01_error(error) from error
