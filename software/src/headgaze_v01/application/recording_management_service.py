"""Safe Summary recording/source management for the V01 engine.

Deletion is intentionally a backend command.  It never exposes a path
mutation to the GUI and never removes a package in place: accepted targets
are renamed into a project-local ``.trash`` area so an operator can recover
them manually if needed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
from typing import Any, Iterable
from uuid import uuid4

from headgaze_v01.api.contracts import (
    AnalysisSourceArtifactDTO,
    AnalysisSourceArtifactInventoryDTO,
    AnalysisSourceDeletionItemDTO,
    DeleteAnalysisSourceArtifactsRequest,
    DeleteAnalysisSourcesRequest,
    DeleteRecordingRequest,
    EmptyProjectTrashRequest,
    GetAnalysisSourceArtifactInventoryRequest,
    GetRecordingDeletionPreviewRequest,
    RecordingDeletionPreviewDTO,
    RecordingDeletionReceiptDTO,
    RecordingDependencyDTO,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.analysis_source_service import AnalysisSourceService
from headgaze_v01.application.aoi.library_schema import (
    AoiLibraryRead,
    encode_aoi_library_dicts,
    read_aoi_library_file,
)
from headgaze_v01.domain.ids import IdKind, new_ulid, validate_id
from headgaze_v01.domain.manifests import ProjectManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs


_SELECTION_FILE = "analysis_source_selections.json"
_TOKEN_TTL_SECONDS = 15 * 60
_JSON_MAX_BYTES = 16 * 1024 * 1024
_METADATA_SUFFIXES = {".json", ".jsonl"}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _DependencyRecord:
    dependency_id: str
    kind: str
    display_name: str
    source_id: str | None = None
    recording_id: str | None = None
    path: Path | None = None
    artifact_count: int = 0
    size_bytes: int = 0
    source_owned: bool = False
    cleanup_supported: bool = False
    blocking: bool = True
    reason: str | None = None
    cleanup_action: str | None = None


@dataclass(frozen=True)
class _SourcePlan:
    source: Any
    root: Path | None
    size_bytes: int
    core_size_bytes: int = 0
    owned_artifact_size_bytes: int = 0
    shared_metadata_size_bytes: int = 0
    dependencies: tuple[_DependencyRecord, ...] = ()
    blocked_reasons: tuple[str, ...] = ()


@dataclass
class _MoveRecord:
    original: Path
    trashed: Path
    artifact_count: int
    size_bytes: int = 0


@dataclass(frozen=True)
class _ArtifactRecord:
    """Internal artifact inventory record with its validated path."""

    dto: AnalysisSourceArtifactDTO
    path: Path | None = None


class RecordingManagementService:
    """Application service for source and recording management commands."""

    def __init__(
        self,
        store: FilesystemStore,
        analysis_source_service: AnalysisSourceService,
    ) -> None:
        self._store = store
        self._sources = analysis_source_service
        # token -> (project_id, recording_id, source_id, scope, expires_at)
        self._confirmation_tokens: dict[str, tuple[str, str, str | None, str, float]] = {}

    # ------------------------------------------------------------------
    # Public read/command API
    # ------------------------------------------------------------------

    def get_deletion_preview(
        self,
        request: GetRecordingDeletionPreviewRequest,
    ) -> RecordingDeletionPreviewDTO:
        recording_dir = self._recording_dir(request.project_id, request.recording_id)
        manifest = self._read_recording_manifest(recording_dir)
        source_catalog = self._sources.list_sources(
            self._list_sources_request(request.project_id, request.recording_id)
        ).sources
        source_plans = tuple(
            self._source_plan(request.project_id, request.recording_id, source)
            for source in source_catalog
        )
        source_items = tuple(self._source_item(plan) for plan in source_plans)
        recording_dependencies = tuple(
            self._recording_dependencies(
                request.project_id,
                request.recording_id,
                recording_dir,
            )
        )
        blocked_reasons = list(
            dict.fromkeys(
                reason
                for plan in source_plans
                for reason in plan.blocked_reasons
            )
        )
        blocked_reasons.extend(
            dependency.reason or dependency.display_name
            for dependency in recording_dependencies
            if dependency.blocking
        )
        token = self._issue_confirmation_token(request.project_id, request.recording_id)
        derived_items = tuple(
            item for item in source_items if item.source_id != "original_scene"
        )
        # Source deletion is a per-source operation.  A source-owned AOI or
        # pointer dependency is safe when the command explicitly cascades it;
        # one unrelated blocked source must not disable all other source rows.
        can_delete_sources = bool(derived_items) and any(
            item.deletable for item in derived_items
        )
        # ``original_scene`` is intentionally excluded from source deletion;
        # its presence must not make a recording with no derived sources look
        # broken.  Recording deletion is independently gated below.
        can_delete_recording = recording_dir.is_dir() and not any(
            dependency.blocking for dependency in recording_dependencies
        )
        trash_size_bytes, trash_item_count = self._trash_inventory(request.project_id)
        trash_confirmation_token = self._issue_confirmation_token(
            request.project_id,
            "",
            scope="project_trash",
        )
        return RecordingDeletionPreviewDTO(
            project_id=request.project_id,
            recording_id=request.recording_id,
            participant_id=self._participant_id(manifest),
            sources=list(source_items),
            recording_dependencies=[
                self._dependency_dto(item) for item in recording_dependencies
            ],
            can_delete_sources=can_delete_sources,
            can_delete_recording=can_delete_recording,
            blocked_reasons=list(dict.fromkeys(blocked_reasons)),
            confirmation_token=token,
            recoverable=True,
            trash_size_bytes=trash_size_bytes,
            trash_item_count=trash_item_count,
            can_empty_trash=trash_size_bytes > 0,
            trash_confirmation_token=trash_confirmation_token,
        )

    def get_source_artifact_inventory(
        self,
        request: GetAnalysisSourceArtifactInventoryRequest,
    ) -> AnalysisSourceArtifactInventoryDTO:
        """Return a source-scoped, allow-listed artifact inventory.

        The source root is intentionally represented by one protected
        ``source_core`` item.  A READY Sync v2 bundle is authenticated as one
        immutable dataset; exposing its internal files as independent delete
        targets would invalidate its manifest/checksum contract.
        """

        recording_dir = self._recording_dir(request.project_id, request.recording_id)
        self._read_recording_manifest(recording_dir)
        source_catalog = self._sources.list_sources(
            self._list_sources_request(request.project_id, request.recording_id)
        ).sources
        source = next(
            (item for item in source_catalog if str(item.source_id) == str(request.analysis_source_id)),
            None,
        )
        if source is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Analysis source '{request.analysis_source_id}' is not part of this recording.",
            )

        source_id = str(source.source_id)
        source_root = self._source_owned_root(
            request.project_id, request.recording_id, source
        )
        immutable_core = True
        records: list[_ArtifactRecord] = []
        blocked: list[str] = []
        if source_root is not None:
            relative_root = self._relative_to_recording(recording_dir, source_root)
            records.append(
                _ArtifactRecord(
                    AnalysisSourceArtifactDTO(
                        artifact_id=f"source_core:{source_id}",
                        project_id=request.project_id,
                        recording_id=request.recording_id,
                        analysis_source_id=source_id,
                        kind="source_core",
                        display_name="完整数据集核心（视频、gaze、event、对齐与 manifest）",
                        root_relative_path=relative_root,
                        created_at_utc=str(getattr(source, "created_at_utc", "") or ""),
                        file_count=self._tree_file_count(source_root),
                        size_bytes=self._tree_size(source_root),
                        deletable=False,
                        protected_reason=(
                            "同步数据集是不可变的完整包；manifest/READY/checksum 与核心文件必须一起删除。"
                        ),
                    ),
                    source_root,
                )
            )
        else:
            blocked.append(f"Source '{source_id}' has no safe owned package root.")
            records.append(
                _ArtifactRecord(
                    AnalysisSourceArtifactDTO(
                        artifact_id=f"source_core:{source_id}",
                        project_id=request.project_id,
                        recording_id=request.recording_id,
                        analysis_source_id=source_id,
                        kind="source_core",
                        display_name="原始 Scene 数据集核心",
                        root_relative_path="source/",
                        created_at_utc=str(getattr(source, "created_at_utc", "") or ""),
                        file_count=0,
                        size_bytes=0,
                        deletable=False,
                        protected_reason=(
                            "原始 Scene 只能随整个 recording 删除，不能单独删除数据集文件。"
                        ),
                    ),
                    None,
                )
            )

        records.extend(
            self._enumerate_owned_aoi_artifacts(
                request.project_id,
                request.recording_id,
                source_id,
                recording_dir,
                blocked,
            )
        )
        records.extend(
            self._enumerate_owned_library_artifacts(
                request.project_id,
                request.recording_id,
                source_id,
                recording_dir,
                blocked,
            )
        )
        records.extend(
            self._enumerate_owned_epoch_artifacts(
                request.project_id,
                request.recording_id,
                source_id,
                recording_dir,
                blocked,
            )
        )
        records.extend(
            self._enumerate_protected_history_artifacts(
                request.project_id,
                request.recording_id,
                source_id,
                recording_dir,
                source_root,
                blocked,
            )
        )
        token = self._issue_confirmation_token(
            request.project_id,
            request.recording_id,
            source_id=source_id,
            scope="source_artifacts",
        )
        dto_items = tuple(item.dto for item in records)
        core_size = self._tree_size(source_root) if source_root is not None else 0
        owned_size = self._unique_record_size(
            item.path
            for item in records
            if (
                (item.dto.deletable or item.dto.kind == "aoi_library_reference")
                and item.path is not None
            )
        )
        protected_size = self._unique_record_size(
            item.path
            for item in records
            if not item.dto.deletable
            and item.dto.kind != "source_core"
            and item.dto.kind != "aoi_library_reference"
            and item.path is not None
        )
        return AnalysisSourceArtifactInventoryDTO(
            project_id=request.project_id,
            recording_id=request.recording_id,
            analysis_source_id=source_id,
            source_display_name=str(getattr(source, "display_name", source_id)),
            source_kind=str(getattr(source, "kind", "")),
            source_status=str(getattr(source, "status", "")),
            source_created_at_utc=str(getattr(source, "created_at_utc", "") or ""),
            source_root_relative_path=(
                self._relative_to_recording(recording_dir, source_root)
                if source_root is not None
                else None
            ),
            # Full source footprint is core plus independently source-owned
            # history.  Shared/protected metadata is reported separately and
            # is deliberately not counted as reclaimable.
            source_size_bytes=core_size + owned_size,
            source_file_count=self._tree_file_count(source_root) if source_root is not None else 0,
            source_core_size_bytes=core_size,
            source_owned_artifact_size_bytes=owned_size,
            protected_shared_size_bytes=protected_size,
            reclaimable_size_bytes=core_size + owned_size,
            immutable_source_core=immutable_core,
            artifacts=list(dto_items),
            blocked_reasons=list(dict.fromkeys(blocked)),
            can_delete_artifacts=any(item.deletable for item in dto_items),
            confirmation_token=token,
        )

    def delete_source_artifacts(
        self,
        request: DeleteAnalysisSourceArtifactsRequest,
    ) -> RecordingDeletionReceiptDTO:
        """Move selected, explicitly source-owned history to recoverable trash."""

        self._consume_confirmation_token(
            request.project_id,
            request.recording_id,
            request.confirmation_token,
            source_id=request.analysis_source_id,
            scope="source_artifacts",
        )
        if str(request.analysis_source_id) == "original_scene":
            raise HeadGazeError(
                ErrorCode.ORIGINAL_SOURCE_PROTECTED,
                "Original Scene artifacts can only be removed with the whole recording.",
            )
        inventory = self.get_source_artifact_inventory(
            GetAnalysisSourceArtifactInventoryRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
                analysis_source_id=request.analysis_source_id,
            )
        )
        by_id = {item.artifact_id: item for item in inventory.artifacts}
        artifact_ids = tuple(dict.fromkeys(str(value).strip() for value in request.artifact_ids))
        if not artifact_ids or any(not value for value in artifact_ids):
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "At least one artifact ID is required.")
        missing = [value for value in artifact_ids if value not in by_id]
        if missing:
            raise HeadGazeError(
                ErrorCode.SOURCE_DELETE_BLOCKED,
                "Artifact is not part of the fresh source inventory: " + ", ".join(missing),
                recoverable=True,
            )
        selected = [by_id[value] for value in artifact_ids]
        blocked = [
            f"{item.display_name}: {item.protected_reason or 'protected or unsupported'}"
            for item in selected
            if not item.deletable
        ]
        if blocked:
            raise HeadGazeError(
                ErrorCode.SOURCE_DELETE_BLOCKED,
                "Artifact deletion is blocked: " + " ".join(blocked),
                recoverable=True,
            )

        recording_dir = self._recording_dir(request.project_id, request.recording_id)
        operation_id = f"trash_{new_ulid()}"
        trash_root = self._trash_root(
            request.project_id,
            operation_id,
            "source_artifacts",
            request.recording_id,
            planned_labels=(item.artifact_id for item in selected),
        )
        moved: list[_MoveRecord] = []
        aoi_pointer = recording_dir / "derived" / "aoi"
        aoi_pointer_paths = tuple(
            path for path in aoi_pointer.rglob("active_tracking_runs.json")
            if path.is_file() and not path.is_symlink()
        ) if aoi_pointer.is_dir() and not aoi_pointer.is_symlink() else ()
        epoch_pointer = recording_dir / "derived" / "epochs" / "active_revision.json"
        snapshots = {
            path: self._read_bytes(path)
            for path in (*aoi_pointer_paths, epoch_pointer)
        }
        try:
            # Rewrite pointers while the selected revision/run manifests are
            # still available. The move itself remains the final filesystem
            # mutation; any later failure restores these byte snapshots.
            for path in aoi_pointer_paths:
                self._cleanup_aoi_tracking_pointer(
                    path,
                    {item.artifact_id.split(":", 1)[1] for item in selected if item.kind == "aoi_tracking_run"},
                )
            self._cleanup_epoch_artifact_pointer(
                epoch_pointer,
                request.analysis_source_id,
                {item.artifact_id.split(":", 1)[1] for item in selected if item.kind == "epoch_revision"},
                recording_dir / "derived" / "epochs" / "revisions",
            )
            for item in selected:
                path = self._artifact_path_from_inventory(
                    request.project_id,
                    request.recording_id,
                    request.analysis_source_id,
                    item,
                )
                if path is None:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_DELETE_BLOCKED,
                        f"Artifact '{item.artifact_id}' has no safe owned path.",
                        recoverable=True,
                    )
                moved.append(self._move_to_trash(path, trash_root, item.artifact_id))
            return RecordingDeletionReceiptDTO(
                operation_id=operation_id,
                project_id=request.project_id,
                recording_id=request.recording_id,
                status="trashed",
                deleted_artifact_ids=list(artifact_ids),
                trashed_paths=[str(item.trashed) for item in moved],
                deleted_artifact_count=sum(item.artifact_count for item in moved),
                recoverable=True,
                moved_bytes=sum(item.size_bytes for item in moved),
                reclaimed_bytes=0,
            )
        except Exception as error:
            self._rollback_moves(moved)
            for path, content in snapshots.items():
                try:
                    self._restore_file_bytes(path, content)
                except Exception:
                    pass
            if isinstance(error, HeadGazeError):
                raise
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                f"Artifact deletion was rolled back because the cleanup failed: {error}",
                recoverable=True,
            ) from error

    def delete_analysis_sources(
        self,
        request: DeleteAnalysisSourcesRequest,
    ) -> RecordingDeletionReceiptDTO:
        self._recording_dir(request.project_id, request.recording_id)
        source_ids = tuple(dict.fromkeys(str(value).strip() for value in request.source_ids))
        if not source_ids or any(not value for value in source_ids):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "At least one analysis source ID is required.",
            )
        catalog = self._sources.list_sources(
            self._list_sources_request(request.project_id, request.recording_id)
        ).sources
        by_id = {str(source.source_id): source for source in catalog}
        missing = [source_id for source_id in source_ids if source_id not in by_id]
        if missing:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "Analysis source is not part of this recording: " + ", ".join(missing),
            )
        if "original_scene" in source_ids:
            raise HeadGazeError(
                ErrorCode.ORIGINAL_SOURCE_PROTECTED,
                "The original_scene source cannot be deleted separately; delete the whole recording instead.",
            )

        plans = tuple(
            self._source_plan(request.project_id, request.recording_id, by_id[source_id])
            for source_id in source_ids
        )
        blocked: list[str] = []
        for plan in plans:
            if not plan.root:
                blocked.extend(plan.blocked_reasons or (f"Source '{plan.source.source_id}' has no safe owned root.",))
            if not plan.source.provenance.get("diagnostic_only", False) and not plan.source.available:
                # A blocked source can be removed only if it has a concrete
                # owned root (for example a failed legacy run).  A synthetic
                # diagnostic row has no owned data and is not a delete target.
                pass
            if plan.source.provenance.get("diagnostic_only", False):
                blocked.append(f"Source '{plan.source.source_id}' is diagnostic-only and has no deletable source package.")
            if plan.dependencies and not request.cascade_source_artifacts:
                blocked.extend(
                    f"Source '{plan.source.source_id}' has dependency: {dependency.display_name}."
                    for dependency in plan.dependencies
                )
            if request.cascade_source_artifacts:
                blocked.extend(
                    f"Dependency '{dependency.display_name}' is not an explicitly source-owned artifact."
                    for dependency in plan.dependencies
                    if not dependency.cleanup_supported
                )
            blocked.extend(plan.blocked_reasons)
        if blocked:
            raise HeadGazeError(
                ErrorCode.SOURCE_DELETE_BLOCKED,
                "Source deletion is blocked: " + " ".join(dict.fromkeys(blocked)),
                recoverable=True,
                suggested_action="Review the deletion preview and explicitly enable cascade for source-owned artifacts.",
            )

        operation_id = f"trash_{new_ulid()}"
        planned_labels = [str(plan.source.source_id) for plan in plans]
        if request.cascade_source_artifacts:
            for plan in plans:
                for dependency in plan.dependencies:
                    if (
                        dependency.path is not None
                        and dependency.cleanup_supported
                        and not self._is_managed_pointer_path(
                            request.project_id,
                            request.recording_id,
                            dependency.path,
                        )
                        and dependency.cleanup_action != "cleanup_source_metadata"
                        and not self._is_nested(dependency.path, plan.root)
                        and dependency.path.exists()
                    ):
                        planned_labels.append(dependency.dependency_id)
        trash_root = self._trash_root(
            request.project_id,
            operation_id,
            "sources",
            request.recording_id,
            planned_labels=planned_labels,
        )
        moved: list[_MoveRecord] = []
        old_selections = self._sources.read_active_selections(request.project_id)
        selection_path = self._project_dir(request.project_id) / "derived" / _SELECTION_FILE
        old_selection_bytes = self._read_bytes(selection_path)
        epoch_pointer = (
            self._recording_dir(request.project_id, request.recording_id)
            / "derived"
            / "epochs"
            / "active_revision.json"
        )
        old_epoch_pointer = self._read_bytes(epoch_pointer)
        metadata_paths = tuple(
            sorted(
                {
                    dependency.path.resolve()
                    for plan in plans
                    for dependency in plan.dependencies
                    if dependency.cleanup_action == "cleanup_source_metadata"
                    and dependency.path is not None
                },
                key=str,
            )
        )
        old_metadata_bytes = {
            path: self._read_bytes(path)
            for path in metadata_paths
        }
        try:
            for plan in plans:
                self._cleanup_source_scoped_metadata(
                    request.project_id,
                    request.recording_id,
                    str(plan.source.source_id),
                )
            for plan in plans:
                assert plan.root is not None
                moved.append(self._move_to_trash(plan.root, trash_root, plan.source.source_id))
                if request.cascade_source_artifacts:
                    for dependency in plan.dependencies:
                        if dependency.path is None or not dependency.cleanup_supported:
                            continue
                        # Shared pointer files are rewritten from a snapshot
                        # below. Moving the project-level selection file would
                        # otherwise discard selections belonging to other
                        # recordings before the replacement is written.
                        if self._is_managed_pointer_path(
                            request.project_id,
                            request.recording_id,
                            dependency.path,
                        ):
                            continue
                        if dependency.cleanup_action == "cleanup_source_metadata":
                            continue
                        if self._is_nested(dependency.path, plan.root):
                            continue
                        if dependency.path.exists():
                            moved.append(
                                self._move_to_trash(
                                    dependency.path,
                                    trash_root,
                                    dependency.dependency_id,
                                )
                            )

            cleaned_sources: list[str] = []
            if any(old_selections.get(request.recording_id) == source_id for source_id in source_ids):
                self._sources.set_active_selection(
                    request.project_id,
                    request.recording_id,
                    "original_scene",
                )
                cleaned_sources.append(request.recording_id)
            if request.cascade_source_artifacts:
                self._cleanup_epoch_source_pointers(
                    request.project_id,
                    request.recording_id,
                    source_ids,
                )
            return RecordingDeletionReceiptDTO(
                operation_id=operation_id,
                project_id=request.project_id,
                recording_id=request.recording_id,
                status="trashed",
                deleted_source_ids=list(source_ids),
                trashed_paths=[str(item.trashed) for item in moved],
                cleaned_selection_recording_ids=cleaned_sources,
                cleaned_selection_source_ids=list(source_ids) if cleaned_sources else [],
                deleted_artifact_count=sum(item.artifact_count for item in moved),
                recoverable=True,
                moved_bytes=sum(item.size_bytes for item in moved),
                reclaimed_bytes=0,
            )
        except Exception as error:
            self._rollback_moves(moved)
            # Restore metadata pointers if a move or pointer update failed.
            # This keeps a failed command recoverable and avoids dangling
            # source IDs after the filesystem rollback.
            try:
                self._restore_selections(request.project_id, old_selections)
            except Exception:
                # Rollback logic itself must never raise here, so a failing
                # rollback step is only observable through this log.
                logger.critical(
                    "Deletion already failed and rollback did not complete; "
                    "data may remain in a partially moved state "
                    "(rollback_step=restore_selections, project_id=%s, recording_id=%s)",
                    request.project_id,
                    request.recording_id,
                    exc_info=True,
                )
            try:
                self._restore_file_bytes(selection_path, old_selection_bytes)
            except Exception:
                logger.critical(
                    "Deletion already failed and rollback did not complete; "
                    "data may remain in a partially moved state "
                    "(rollback_step=restore_selection_file, project_id=%s, recording_id=%s)",
                    request.project_id,
                    request.recording_id,
                    exc_info=True,
                )
            try:
                self._restore_bytes(epoch_pointer, old_epoch_pointer)
            except Exception:
                logger.critical(
                    "Deletion already failed and rollback did not complete; "
                    "data may remain in a partially moved state "
                    "(rollback_step=restore_epoch_pointer, project_id=%s, recording_id=%s)",
                    request.project_id,
                    request.recording_id,
                    exc_info=True,
                )
            for path, content in old_metadata_bytes.items():
                try:
                    self._restore_file_bytes(path, content)
                except Exception:
                    logger.critical(
                        "Deletion already failed and rollback did not complete; "
                        "data may remain in a partially moved state "
                        "(rollback_step=restore_source_metadata, path=%s, "
                        "project_id=%s, recording_id=%s)",
                        path,
                        request.project_id,
                        request.recording_id,
                        exc_info=True,
                    )
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                f"Source deletion was rolled back because the trash operation failed: {error}",
                recoverable=True,
            ) from error

    def delete_recording(
        self,
        request: DeleteRecordingRequest,
    ) -> RecordingDeletionReceiptDTO:
        self._consume_confirmation_token(
            request.project_id,
            request.recording_id,
            request.confirmation_token,
        )
        recording_dir = self._recording_dir(request.project_id, request.recording_id)
        # Re-audit after confirmation so a dependency created after the
        # preview cannot be silently removed.
        fresh = self.get_deletion_preview(
            GetRecordingDeletionPreviewRequest(
                project_id=request.project_id,
                recording_id=request.recording_id,
            )
        )
        if not fresh.can_delete_recording:
            raise HeadGazeError(
                ErrorCode.RECORDING_DELETE_BLOCKED,
                "Recording deletion is blocked: "
                + " ".join(fresh.blocked_reasons or ["a dependent artifact is still referenced"]),
                recoverable=True,
                suggested_action="Remove or explicitly resolve the listed dependencies before deleting the recording.",
            )
        operation_id = f"trash_{new_ulid()}"
        trash_root = self._trash_root(
            request.project_id,
            operation_id,
            "recordings",
            planned_labels=(request.recording_id,),
        )
        moved: list[_MoveRecord] = []
        selection_path = self._project_dir(request.project_id) / "derived" / _SELECTION_FILE
        old_selection_bytes = self._read_bytes(selection_path)
        old_selection = self._sources.read_active_selections(request.project_id).get(request.recording_id)
        project_manifest_path = self._project_dir(request.project_id) / "project.json"
        old_project_manifest_bytes = self._read_bytes(project_manifest_path)
        try:
            moved.append(self._move_to_trash(recording_dir, trash_root, request.recording_id))
            self._sources.remove_recording_selection(
                request.project_id,
                request.recording_id,
            )
            self._update_project_after_recording_delete(
                request.project_id,
                request.recording_id,
            )
            return RecordingDeletionReceiptDTO(
                operation_id=operation_id,
                project_id=request.project_id,
                recording_id=request.recording_id,
                status="trashed",
                deleted_source_ids=[
                    item.source_id
                    for item in fresh.sources
                    if item.source_id != "original_scene"
                ],
                trashed_paths=[str(item.trashed) for item in moved],
                cleaned_selection_recording_ids=[request.recording_id],
                cleaned_selection_source_ids=[old_selection] if old_selection else [],
                deleted_artifact_count=sum(item.artifact_count for item in moved),
                recoverable=True,
                moved_bytes=sum(item.size_bytes for item in moved),
                reclaimed_bytes=0,
            )
        except Exception as error:
            self._rollback_moves(moved)
            try:
                self._restore_file_bytes(selection_path, old_selection_bytes)
            except Exception:
                pass
            try:
                self._restore_file_bytes(project_manifest_path, old_project_manifest_bytes)
            except Exception:
                pass
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                f"Recording deletion was rolled back because the trash operation failed: {error}",
                recoverable=True,
            ) from error

    def empty_project_trash(
        self,
        request: EmptyProjectTrashRequest,
    ) -> RecordingDeletionReceiptDTO:
        """Permanently purge only the active project's recoverable trash.

        Source/recording commands intentionally rename packages into
        ``project/.trash`` so they can be recovered.  This explicit second
        command is the only operation that removes those entries and reports
        actual reclaimed bytes.  It never follows symlinks and never accepts
        a caller-provided filesystem path.
        """

        valid_project_id = self._store._validated_project_id(request.project_id)
        planned_project_dir = self._store.workspace_root / "projects" / valid_project_id
        planned_trash_root = planned_project_dir / ".trash"
        ensure_path_budget(
            (planned_project_dir, planned_trash_root),
            operation="purge project trash",
        )
        self._consume_confirmation_token(
            request.project_id,
            "",
            request.confirmation_token,
            scope="project_trash",
        )
        project_dir = self._project_dir(request.project_id)
        trash_root = project_dir / ".trash"
        if trash_root.is_symlink() or not trash_root.exists():
            return RecordingDeletionReceiptDTO(
                operation_id=f"purge_{uuid4().hex}",
                project_id=request.project_id,
                recording_id="",
                status="purged",
                recoverable=False,
            )
        if not trash_root.is_dir():
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                "Project trash path is not a directory; refusing to purge it.",
                recoverable=True,
            )
        before_bytes, before_count = self._trash_inventory(request.project_id)
        try:
            # Only children of the validated project-local .trash directory
            # are eligible.  A symlink is unlinked as a link, never followed.
            for child in tuple(trash_root.iterdir()):
                if child.is_symlink():
                    child.unlink()
                elif child.is_dir():
                    shutil.rmtree(child)
                elif child.is_file():
                    child.unlink()
            return RecordingDeletionReceiptDTO(
                operation_id=f"purge_{uuid4().hex}",
                project_id=request.project_id,
                recording_id="",
                status="purged",
                recoverable=False,
                deleted_artifact_count=before_count,
                moved_bytes=before_bytes,
                reclaimed_bytes=before_bytes,
            )
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                f"Project trash purge failed after a partial cleanup: {error}",
                recoverable=False,
            ) from error

    # ------------------------------------------------------------------
    # Preview planning and dependency ownership
    # ------------------------------------------------------------------

    def _enumerate_owned_aoi_artifacts(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        recording_dir: Path,
        blocked: list[str],
    ) -> list[_ArtifactRecord]:
        """Enumerate only AOI run directories with both owner fields."""

        if not source_id or source_id == "original_scene":
            return []
        runs_roots = tuple(
            root / "tracking_runs"
            for root in source_aoi_dirs(recording_dir, source_id)
            if (root / "tracking_runs").is_dir()
            and not (root / "tracking_runs").is_symlink()
        )
        records: list[_ArtifactRecord] = []
        run_dirs = sorted(
            (run_dir for runs_root in runs_roots for run_dir in runs_root.iterdir()),
            key=lambda item: str(item),
        )
        for run_dir in run_dirs:
            if not run_dir.is_dir() or run_dir.is_symlink() or run_dir.name.startswith("."):
                continue
            manifest = self._read_json(run_dir / "manifest.json")
            summary = self._read_json(run_dir / "summary.json")
            run_payload = self._read_json(run_dir / "run.json")
            owner_source = str(
                manifest.get("analysis_source_id")
                or summary.get("analysis_source_id")
                or run_payload.get("analysis_source_id")
                or ""
            ).strip()
            owner_recording = str(
                manifest.get("recording_id")
                or summary.get("recording_id")
                or run_payload.get("recording_id")
                or ""
            ).strip()
            artifact_id = f"aoi_tracking_run:{run_dir.name}"
            if owner_source != source_id or owner_recording != recording_id:
                reason = (
                    "AOI run owner is missing or does not match the selected recording/source; "
                    "manual deletion is blocked."
                )
                blocked.append(f"{run_dir.name}: {reason}")
                records.append(
                    _ArtifactRecord(
                        AnalysisSourceArtifactDTO(
                            artifact_id=artifact_id,
                            project_id=project_id,
                            recording_id=recording_id,
                            analysis_source_id=source_id,
                            kind="aoi_tracking_run",
                            display_name=f"AOI tracking run {run_dir.name}",
                            root_relative_path=self._relative_to_recording(recording_dir, run_dir),
                            created_at_utc=str(
                                run_payload.get("created_at_utc")
                                or summary.get("created_at_utc")
                                or ""
                            ),
                            file_count=self._tree_file_count(run_dir),
                            size_bytes=self._tree_size(run_dir),
                            deletable=False,
                            protected_reason=reason,
                        ),
                        run_dir,
                    )
                )
                continue
            records.append(
                _ArtifactRecord(
                    AnalysisSourceArtifactDTO(
                        artifact_id=artifact_id,
                        project_id=project_id,
                        recording_id=recording_id,
                        analysis_source_id=source_id,
                        kind="aoi_tracking_run",
                        display_name=f"AOI tracking run {run_dir.name}",
                        root_relative_path=self._relative_to_recording(recording_dir, run_dir),
                        created_at_utc=str(
                            run_payload.get("created_at_utc")
                            or summary.get("created_at_utc")
                            or ""
                        ),
                        file_count=self._tree_file_count(run_dir),
                        size_bytes=self._tree_size(run_dir),
                        deletable=True,
                        dependencies=("active_tracking_runs.json",),
                    ),
                    run_dir,
                )
            )
        return records

    def _enumerate_owned_library_artifacts(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        recording_dir: Path,
        blocked: list[str],
    ) -> list[_ArtifactRecord]:
        """Show source-pinned AOI reference assets in the full footprint.

        The assets live at project scope and are removed together with the
        source package after ``library.json`` is rewritten.  They are not
        independently selectable because the history-delete command is
        deliberately limited to recording-local AOI/Epoch runs.
        """

        library_path = self._project_dir(project_id) / "derived" / "aoi_library" / "library.json"
        try:
            library = self._read_aoi_library(library_path)
        except HeadGazeError as exc:
            blocked.append(f"AOI library cannot be read safely: {exc}")
            return []
        records: list[_ArtifactRecord] = []
        for aoi in library.aois:
            aoi_id = aoi.aoi_id.strip()
            for reference in aoi.references:
                if reference.analysis_source_id != source_id:
                    continue
                reference_id = reference.reference_id.strip()
                if not aoi_id or not reference_id:
                    continue
                candidate = (
                    self._project_dir(project_id)
                    / "derived"
                    / "aoi_library"
                    / aoi_id
                    / "references"
                    / reference_id
                )
                root = self._safe_library_reference_root(project_id, candidate)
                if root is None:
                    blocked.append(
                        f"AOI reference {reference_id}: source-owned reference path is unsafe or missing."
                    )
                    continue
                records.append(
                    _ArtifactRecord(
                        AnalysisSourceArtifactDTO(
                            artifact_id=f"aoi_library_reference:{aoi_id}:{reference_id}",
                            project_id=project_id,
                            recording_id=recording_id,
                            analysis_source_id=source_id,
                            kind="aoi_library_reference",
                            display_name=f"AOI library reference {reference_id}",
                            root_relative_path=str(
                                root.relative_to(self._project_dir(project_id))
                            ),
                            created_at_utc=reference.created_at_utc,
                            file_count=self._tree_file_count(root),
                            size_bytes=self._tree_size(root),
                            deletable=False,
                            protected_reason="随完整数据源一起移至回收站；不能单独删除。",
                        ),
                        root,
                    )
                )
        return records

    def _enumerate_owned_epoch_artifacts(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        recording_dir: Path,
        blocked: list[str],
    ) -> list[_ArtifactRecord]:
        revisions_root = recording_dir / "derived" / "epochs" / "revisions"
        if not revisions_root.is_dir() or revisions_root.is_symlink():
            return []
        records: list[_ArtifactRecord] = []
        manifests: dict[str, dict[str, Any]] = {}
        for revision_dir in sorted(revisions_root.iterdir(), key=lambda item: item.name):
            if not revision_dir.is_dir() or revision_dir.is_symlink() or revision_dir.name.startswith("."):
                continue
            manifest = self._read_json(revision_dir / "manifest.json")
            manifests[revision_dir.name] = manifest
            owner_source = str(manifest.get("analysis_source_id") or "original_scene").strip()
            owner_recording = str(manifest.get("recording_id") or "").strip()
            if owner_source != source_id:
                continue
            artifact_id = f"epoch_revision:{revision_dir.name}"
            reason = None
            deletable = owner_recording == recording_id and source_id != "original_scene"
            if owner_recording != recording_id:
                reason = "Epoch revision recording owner does not match the selected recording."
            elif source_id == "original_scene":
                reason = "Original Scene artifacts can only be removed with the whole recording."
            if reason:
                blocked.append(f"{revision_dir.name}: {reason}")
            records.append(
                _ArtifactRecord(
                    AnalysisSourceArtifactDTO(
                        artifact_id=artifact_id,
                        project_id=project_id,
                        recording_id=recording_id,
                        analysis_source_id=source_id,
                        kind="epoch_revision",
                        display_name=f"Epoch revision {revision_dir.name}",
                        root_relative_path=self._relative_to_recording(recording_dir, revision_dir),
                        created_at_utc=str(manifest.get("created_at_utc") or ""),
                        file_count=self._tree_file_count(revision_dir),
                        size_bytes=self._tree_size(revision_dir),
                        deletable=deletable,
                        protected_reason=reason,
                        dependencies=("active_revision.json",),
                    ),
                    revision_dir,
                )
            )
        # A child revision depends on its parent; deleting only the parent
        # would leave the immutable lineage unreadable.
        for record in records:
            if not record.dto.deletable:
                continue
            revision_id = record.dto.artifact_id.split(":", 1)[1]
            has_child = any(
                str(payload.get("parent_revision_id") or "") == revision_id
                and str(payload.get("analysis_source_id") or "original_scene") == source_id
                for payload in manifests.values()
            )
            if has_child:
                reason = "Epoch revision has child revisions and cannot be removed independently."
                blocked.append(f"{revision_id}: {reason}")
                updated = record.dto.model_copy(update={"deletable": False, "protected_reason": reason})
                records[records.index(record)] = _ArtifactRecord(updated, record.path)
        return records

    def _enumerate_protected_history_artifacts(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        recording_dir: Path,
        source_root: Path | None,
        blocked: list[str],
    ) -> list[_ArtifactRecord]:
        """Expose history that is visible but not safe to delete yet."""

        records: list[_ArtifactRecord] = []
        scoped_metadata_paths = {
            (recording_dir / "derived" / "aoi" / "anchors.json").resolve(),
            (self._project_dir(project_id) / "derived" / "aoi_library" / "library.json").resolve(),
            (recording_dir / "derived" / "aoi" / "review" / "mapping_graph.json").resolve(),
        }
        events_roots = (
            recording_dir / "derived" / "events",
            recording_dir / "derived" / "event_runs",
        )
        seen_event_ids: set[str] = set()
        for events_root in events_roots:
            if not events_root.is_dir() or events_root.is_symlink():
                continue
            for run_dir in sorted(events_root.iterdir(), key=lambda item: item.name):
                if not run_dir.is_dir() or run_dir.is_symlink() or run_dir.name in seen_event_ids:
                    continue
                run_manifest = self._read_json(run_dir / "run.json")
                if not run_manifest:
                    continue
                run_id = str(run_manifest.get("event_run_id") or run_dir.name)
                seen_event_ids.add(run_dir.name)
                owner_source = str(run_manifest.get("analysis_source_id") or "").strip()
                reason = (
                    "Event run has no explicit analysis_source_id; its source ownership and dependent pointers cannot be proven."
                    if owner_source != source_id
                    else "Event run cleanup is not implemented because event consumers/pointers are shared."
                )
                blocked.append(f"Event run {run_id}: {reason}")
                records.append(
                    _ArtifactRecord(
                        AnalysisSourceArtifactDTO(
                            artifact_id=f"event_run:{run_id}",
                            project_id=project_id,
                            recording_id=recording_id,
                            analysis_source_id=source_id,
                            kind="event_run",
                            display_name=f"Event run {run_id}",
                            root_relative_path=self._relative_to_recording(recording_dir, run_dir),
                            created_at_utc=str(run_manifest.get("created_at_utc") or ""),
                            file_count=self._tree_file_count(run_dir),
                            size_bytes=self._tree_size(run_dir),
                            deletable=False,
                            protected_reason=reason,
                        ),
                        run_dir,
                    )
                )

        graph_path = recording_dir / "derived" / "aoi" / "review" / "mapping_graph.json"
        if graph_path.is_file() and not graph_path.is_symlink() and graph_path.resolve() not in scoped_metadata_paths:
            graph = self._read_json(graph_path)
            versions = graph.get("versions") if isinstance(graph, dict) else None
            if isinstance(versions, list):
                for version in versions:
                    if not isinstance(version, dict):
                        continue
                    if str(version.get("analysis_source_id") or "original_scene") != source_id:
                        continue
                    version_id = str(version.get("version_id") or "")
                    if not version_id:
                        continue
                    reason = "Mapping history is stored in a shared graph/index; source-specific pointer cleanup is not implemented."
                    blocked.append(f"Mapping version {version_id}: {reason}")
                    records.append(
                        _ArtifactRecord(
                            AnalysisSourceArtifactDTO(
                                artifact_id=f"mapping_version:{version_id}",
                                project_id=project_id,
                                recording_id=recording_id,
                                analysis_source_id=source_id,
                                kind="mapping_version",
                                display_name=f"Mapping version {version_id}",
                                root_relative_path=self._relative_to_recording(recording_dir, graph_path),
                                created_at_utc=str(version.get("created_at_utc") or ""),
                                file_count=1,
                                size_bytes=self._file_size(graph_path),
                                deletable=False,
                                protected_reason=reason,
                            ),
                            graph_path,
                        )
                    )

        # JSON pin scanning is diagnostic only. It is intentionally never used
        # as a deletion target; the owner-specific allow-list above is the sole
        # source of deletable artifacts.
        excluded = (source_root,) if source_root is not None else ()
        for reference in self._json_references(
            project_id,
            recording_id,
            source_id,
            excluded_roots=excluded,
        ):
            path = reference.path
            if path is None:
                continue
            try:
                if path.resolve() in scoped_metadata_paths:
                    continue
            except OSError:
                pass
            reason = reference.reason or "A source reference has no dedicated cleanup handler."
            blocked.append(f"{path.name}: {reason}")
            records.append(
                _ArtifactRecord(
                    AnalysisSourceArtifactDTO(
                        artifact_id=f"reference:{reference.dependency_id}",
                        project_id=project_id,
                        recording_id=recording_id,
                        analysis_source_id=source_id,
                        kind="protected_reference",
                        display_name=reference.display_name,
                        root_relative_path=self._relative_to_recording(recording_dir, path),
                        file_count=1,
                        size_bytes=self._file_size(path),
                        deletable=False,
                        protected_reason=reason,
                    ),
                    path,
                )
            )
        return records

    def _artifact_path_from_inventory(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        item: AnalysisSourceArtifactDTO,
    ) -> Path | None:
        recording_dir = self._recording_dir(project_id, recording_id)
        path = (recording_dir / item.root_relative_path).resolve()
        if item.kind == "aoi_tracking_run":
            allowed_roots = tuple(
                root / "tracking_runs"
                for root in source_aoi_dirs(recording_dir, source_id)
            )
        elif item.kind == "epoch_revision":
            allowed_roots = (recording_dir / "derived" / "epochs" / "revisions",)
        else:
            return None
        allowed_match = False
        for allowed in allowed_roots:
            try:
                path.relative_to(allowed.resolve())
                allowed_match = True
                break
            except ValueError:
                continue
        if not allowed_match:
            return None
        if path.is_symlink() or not path.is_dir():
            return None
        # Re-read owner metadata at command time, not only at preview time.
        if item.kind == "aoi_tracking_run":
            payload = self._read_json(path / "manifest.json")
            summary = self._read_json(path / "summary.json")
            run_payload = self._read_json(path / "run.json")
            if not (
                str(payload.get("analysis_source_id") or summary.get("analysis_source_id") or run_payload.get("analysis_source_id") or "") == source_id
                and str(payload.get("recording_id") or summary.get("recording_id") or run_payload.get("recording_id") or "") == recording_id
            ):
                return None
        else:
            payload = self._read_json(path / "manifest.json")
            if str(payload.get("analysis_source_id") or "original_scene") != source_id or str(payload.get("recording_id") or "") != recording_id:
                return None
        return path

    @staticmethod
    def _relative_to_recording(recording_dir: Path, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(recording_dir.resolve()))
        except (OSError, ValueError):
            return str(path.name)

    @staticmethod
    def _cleanup_aoi_tracking_pointer(path: Path, deleted_run_ids: set[str]) -> None:
        if not deleted_run_ids or not path.is_file() or path.is_symlink():
            return
        payload = RecordingManagementService._read_json(path)
        if not isinstance(payload, dict):
            return
        changed = False
        for aoi_id, value in list(payload.items()):
            if not isinstance(value, dict):
                continue
            updated = dict(value)
            for key in ("active_run_id", "approved_run_id"):
                if str(updated.get(key) or "") in deleted_run_ids:
                    updated.pop(key, None)
                    changed = True
            if updated:
                payload[aoi_id] = updated
            elif value:
                payload.pop(aoi_id, None)
                changed = True
        if changed:
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            temporary.replace(path)

    @staticmethod
    def _cleanup_epoch_artifact_pointer(
        path: Path,
        source_id: str,
        deleted_revision_ids: set[str],
        revisions_root: Path,
    ) -> None:
        if not deleted_revision_ids or not path.is_file() or path.is_symlink():
            return
        payload = RecordingManagementService._read_json(path)
        if not isinstance(payload, dict):
            return
        by_source = payload.get("by_source")
        if not isinstance(by_source, dict):
            return
        active = str(by_source.get(source_id) or "")
        if active not in deleted_revision_ids:
            return
        replacement = None
        active_manifest = RecordingManagementService._read_json(revisions_root / active / "manifest.json")
        parent = str(active_manifest.get("parent_revision_id") or "")
        while parent:
            if parent not in deleted_revision_ids and (revisions_root / parent).is_dir():
                parent_manifest = RecordingManagementService._read_json(revisions_root / parent / "manifest.json")
                if str(parent_manifest.get("analysis_source_id") or "original_scene") == source_id:
                    replacement = parent
                    break
                parent = str(parent_manifest.get("parent_revision_id") or "")
            else:
                break
        if replacement:
            by_source[source_id] = replacement
        else:
            by_source.pop(source_id, None)
        if source_id == "original_scene" and replacement:
            payload["revision_id"] = replacement
        elif source_id == "original_scene":
            payload.pop("revision_id", None)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _list_sources_request(project_id: str, recording_id: str):
        from headgaze_v01.api.contracts import ListAnalysisSourcesRequest

        return ListAnalysisSourcesRequest(project_id=project_id, recording_id=recording_id)

    def _source_plan(self, project_id: str, recording_id: str, source: Any) -> _SourcePlan:
        if str(source.source_id) == "original_scene":
            return _SourcePlan(source=source, root=None, size_bytes=0, blocked_reasons=(
                "original_scene is protected from individual source deletion.",
            ))
        root = self._source_owned_root(project_id, recording_id, source)
        if root is None:
            return _SourcePlan(
                source=source,
                root=None,
                size_bytes=0,
                blocked_reasons=(
                    f"No safe source-owned package was found for '{source.source_id}'.",
                ),
            )
        dependencies = tuple(self._source_dependencies(project_id, recording_id, source, root))
        core_size = self._tree_size(root)
        owned_size = self._unique_record_size(
            dependency.path
            for dependency in dependencies
            if dependency.source_owned and dependency.cleanup_supported and dependency.path is not None
        )
        shared_size = self._unique_record_size(
            dependency.path
            for dependency in dependencies
            if not dependency.source_owned and dependency.path is not None
        )
        return _SourcePlan(
            source=source,
            root=root,
            size_bytes=core_size + owned_size,
            core_size_bytes=core_size,
            owned_artifact_size_bytes=owned_size,
            shared_metadata_size_bytes=shared_size,
            dependencies=dependencies,
            blocked_reasons=(),
        )

    def _source_owned_root(self, project_id: str, recording_id: str, source: Any) -> Path | None:
        recording_dir = self._recording_dir(project_id, recording_id)
        source_id = str(source.source_id)
        candidates: list[Path] = []
        if source_id == "sync:action_external":
            candidates.append(recording_dir / "views" / "action_external")
        manifest_path = getattr(source, "manifest_path", None)
        if manifest_path:
            candidates.append(Path(str(manifest_path)).parent)
        transfer_id = str(getattr(source, "transfer_run_id", "") or "").strip()
        if transfer_id:
            try:
                project_runs = self._store.project_derived_runs_recording_dir(
                    project_id, recording_id
                )
                candidates.extend(
                    (
                        project_runs / "sync" / "motion_dtw" / "gaze_transfer" / transfer_id,
                        project_runs / "sync" / "gaze_transfer" / transfer_id,
                        project_runs / "sync" / transfer_id,
                    )
                )
            except Exception:
                pass
            candidates.extend(
                (
                    recording_dir / "derived" / "analysis_sources" / transfer_id,
                    recording_dir / "derived" / "sync" / transfer_id,
                    self._project_dir(project_id) / "derived" / "sync" / transfer_id,
                    self._store.workspace_root
                    / "derived_runs"
                    / project_id
                    / recording_id
                    / "sync"
                    / transfer_id,
                )
            )
        for candidate in candidates:
            safe = self._validate_source_root(project_id, recording_id, candidate)
            if safe is not None and safe.is_dir() and not safe.is_symlink():
                return safe
        return None

    def _validate_source_root(
        self,
        project_id: str,
        recording_id: str,
        candidate: Path,
    ) -> Path | None:
        """Accept only known derived source package namespaces.

        The source catalog contains paths from several compatibility
        generations.  This allow-list deliberately excludes ``source/`` and
        the recording root, so a malformed manifest cannot turn a source
        deletion into a raw-data deletion.
        """

        try:
            if candidate.is_symlink() or not candidate.exists():
                return None
            candidate_resolved = candidate.resolve(strict=True)
            recording_dir = self._recording_dir(project_id, recording_id)
            project_dir = self._project_dir(project_id)
            canonical_sync_root = (
                self._store.project_derived_runs_recording_dir(project_id, recording_id)
                / "sync"
            )
            allowed_children = (
                recording_dir / "derived" / "analysis_sources",
                recording_dir / "derived" / "sync",
                project_dir / "derived" / "sync",
                canonical_sync_root,
                self._store.workspace_root
                / "derived_runs"
                / project_id
                / recording_id
                / "sync",
            )
            for parent in allowed_children:
                if parent.is_symlink():
                    continue
                parent_resolved = parent.resolve()
                try:
                    relative = candidate_resolved.relative_to(parent_resolved)
                except ValueError:
                    continue
                if relative.parts:
                    return candidate_resolved

            # The historical materialized view is a separately named source
            # package.  No arbitrary child of ``views`` may be deleted.
            legacy_view = (recording_dir / "views" / "action_external").resolve()
            if not (recording_dir / "views").is_symlink() and candidate_resolved == legacy_view:
                return candidate_resolved
        except (OSError, ValueError):
            return None
        return None

    def _source_dependencies(
        self,
        project_id: str,
        recording_id: str,
        source: Any,
        source_root: Path,
    ) -> Iterable[_DependencyRecord]:
        source_id = str(source.source_id)
        recording_dir = self._recording_dir(project_id, recording_id)
        owned_roots: list[Path] = [source_root]
        if source_id and source_id != "original_scene":
            for aoi_root in source_aoi_dirs(recording_dir, source_id):
                if not aoi_root.is_dir() or aoi_root.is_symlink():
                    continue
                owned_roots.append(aoi_root.resolve())
                yield _DependencyRecord(
                    dependency_id=f"aoi:{aoi_root.name}",
                    kind="aoi_artifacts",
                    display_name="source-specific AOI artifacts",
                    source_id=source_id,
                    recording_id=recording_id,
                    path=aoi_root.resolve(),
                    artifact_count=self._tree_file_count(aoi_root),
                    size_bytes=self._tree_size(aoi_root),
                    source_owned=True,
                    cleanup_supported=True,
                    reason="AOI artifacts are pinned to this analysis source.",
                )

        epochs_root = recording_dir / "derived" / "epochs" / "revisions"
        if epochs_root.is_dir():
            for revision_dir in sorted(epochs_root.iterdir(), key=lambda item: item.name):
                if not revision_dir.is_dir() or revision_dir.is_symlink():
                    continue
                payload = self._read_json(revision_dir / "manifest.json")
                if str(payload.get("analysis_source_id") or "original_scene") != source_id:
                    continue
                owned_roots.append(revision_dir.resolve())
                yield _DependencyRecord(
                    dependency_id=f"epoch:{revision_dir.name}",
                    kind="epoch_revision",
                    display_name=f"Epoch revision {revision_dir.name}",
                    source_id=source_id,
                    recording_id=recording_id,
                    path=revision_dir.resolve(),
                    artifact_count=self._tree_file_count(revision_dir),
                    size_bytes=self._tree_size(revision_dir),
                    source_owned=True,
                    cleanup_supported=True,
                    reason="Epoch revision is pinned to this analysis source.",
                )

        known_metadata_paths: set[Path] = set()
        for dependency in self._source_scoped_metadata_dependencies(
            project_id,
            recording_id,
            source_id,
        ):
            if dependency.path is not None:
                known_metadata_paths.add(dependency.path.resolve())
            yield dependency

        for reference in self._json_references(
            project_id,
            recording_id,
            source_id,
            excluded_roots=tuple(owned_roots),
        ):
            if reference.path is not None:
                try:
                    if reference.path.resolve() in known_metadata_paths:
                        continue
                except OSError:
                    pass
            if reference.path is not None and self._is_pointer_path(project_id, recording_id, reference.path):
                # Active selection and epoch by-source pointers can be safely
                # rewritten by this service when cascade is explicit.  They
                # remain blocking by default so a normal source delete cannot
                # leave a dangling source ID.
                yield replace(
                    reference,
                    cleanup_supported=True,
                    cleanup_action=(
                        "remove_recording_selection"
                        if reference.path.name == _SELECTION_FILE
                        else "cleanup_epoch_source_pointers"
                    ),
                )
            else:
                yield reference

    def _source_scoped_metadata_dependencies(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
    ) -> Iterable[_DependencyRecord]:
        """Return metadata that can be rewritten without deleting siblings.

        These files are shared indexes, not source packages.  The command
        removes only entries pinned to the requested source and retains AOI
        definitions, anchors, mappings, and selections belonging to other
        sources.  Unknown metadata continues through the generic scanner and
        remains a real blocker.
        """

        recording_dir = self._recording_dir(project_id, recording_id)
        anchors_path = recording_dir / "derived" / "aoi" / "anchors.json"
        anchors = self._read_json_list(anchors_path)
        if any(
            isinstance(item, dict)
            and str(item.get("analysis_source_id") or "original_scene") == source_id
            for item in anchors
        ):
            yield _DependencyRecord(
                dependency_id=f"aoi_metadata:anchors:{recording_id}",
                kind="aoi_source_metadata",
                display_name="AOI anchors.json（仅移除本数据源记录）",
                source_id=source_id,
                recording_id=recording_id,
                path=anchors_path.resolve(),
                artifact_count=1,
                size_bytes=self._file_size(anchors_path),
                source_owned=False,
                cleanup_supported=True,
                blocking=True,
                reason="anchors.json 可按数据源精确重写，其他数据源的 anchor 会保留。",
                cleanup_action="cleanup_source_metadata",
            )

        library_path = self._project_dir(project_id) / "derived" / "aoi_library" / "library.json"
        try:
            library = self._read_aoi_library(library_path)
        except HeadGazeError as exc:
            yield self._unreadable_metadata_dependency(
                library_path,
                recording_id,
                f"AOI library is unreadable or unsupported; source deletion is blocked: {exc}",
            )
            library = None
        removed_reference_paths: set[Path] = set()
        has_library_pin = False
        if library is not None:
            for aoi in library.aois:
                for reference in aoi.references:
                    if reference.analysis_source_id != source_id:
                        continue
                    has_library_pin = True
                    reference_id = reference.reference_id.strip()
                    if reference_id:
                        candidate = (
                            self._project_dir(project_id)
                            / "derived"
                            / "aoi_library"
                            / aoi.aoi_id
                            / "references"
                            / reference_id
                        )
                        if self._safe_library_reference_root(project_id, candidate) is not None:
                            removed_reference_paths.add(candidate.resolve())
                if any(
                    variant.analysis_source_id == source_id
                    for variant in aoi.variants
                ):
                    has_library_pin = True
        if has_library_pin:
            yield _DependencyRecord(
                dependency_id=f"aoi_metadata:library:{project_id}",
                kind="aoi_library_metadata",
                display_name="AOI library.json（仅移除本数据源链接）",
                source_id=source_id,
                recording_id=recording_id,
                path=library_path.resolve(),
                artifact_count=1,
                size_bytes=self._file_size(library_path),
                source_owned=False,
                cleanup_supported=True,
                blocking=True,
                reason="library.json 可按数据源精确重写，AOI 定义和其他来源链接会保留。",
                cleanup_action="cleanup_source_metadata",
            )
            for reference_root in sorted(removed_reference_paths, key=str):
                yield _DependencyRecord(
                    dependency_id=f"aoi_reference:{reference_root.name}",
                    kind="aoi_library_reference",
                    display_name=f"AOI reference {reference_root.name}",
                    source_id=source_id,
                    recording_id=recording_id,
                    path=reference_root,
                    artifact_count=self._tree_file_count(reference_root),
                    size_bytes=self._tree_size(reference_root),
                    source_owned=True,
                    cleanup_supported=True,
                    blocking=True,
                    reason="该 AOI reference 仅属于被删除的数据源。",
                    cleanup_action="move_source_owned_artifact",
                )

        graph_path = recording_dir / "derived" / "aoi" / "review" / "mapping_graph.json"
        graph = self._read_json(graph_path)
        versions = graph.get("versions") if isinstance(graph, dict) else None
        if isinstance(versions, list) and any(
            isinstance(item, dict)
            and str(item.get("analysis_source_id") or "original_scene") == source_id
            for item in versions
        ):
            yield _DependencyRecord(
                dependency_id=f"aoi_metadata:mapping_graph:{recording_id}",
                kind="mapping_graph_metadata",
                display_name="mapping_graph.json（仅移除本数据源版本）",
                source_id=source_id,
                recording_id=recording_id,
                path=graph_path.resolve(),
                artifact_count=1,
                size_bytes=self._file_size(graph_path),
                source_owned=False,
                cleanup_supported=True,
                blocking=True,
                reason="mapping graph 可按数据源精确重写，其他 mapping lineage 会保留。",
                cleanup_action="cleanup_source_metadata",
            )

    def _safe_library_reference_root(self, project_id: str, candidate: Path) -> Path | None:
        try:
            root = (self._project_dir(project_id) / "derived" / "aoi_library").resolve(strict=True)
            resolved = candidate.resolve(strict=True)
            relative = resolved.relative_to(root)
            if len(relative.parts) == 3 and relative.parts[-2] == "references":
                return resolved
        except (OSError, ValueError):
            return None
        return None

    @staticmethod
    def _read_aoi_library(path: Path) -> AoiLibraryRead:
        """Read a legacy or versioned AOI library with strict diagnostics."""

        try:
            info = path.lstat()
        except FileNotFoundError:
            return read_aoi_library_file(path)
        except OSError as exc:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library cannot be read: {exc}",
            ) from exc
        if path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "AOI library cannot be read: symbolic-link paths are not supported.",
            )
        if info.st_size > _JSON_MAX_BYTES:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"AOI library exceeds the {_JSON_MAX_BYTES}-byte read limit.",
            )
        return read_aoi_library_file(path)

    @staticmethod
    def _read_json_list(path: Path) -> list[Any]:
        try:
            if not path.is_file() or path.is_symlink() or path.stat().st_size > _JSON_MAX_BYTES:
                return []
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return []
        return payload if isinstance(payload, list) else []

    def _recording_dependencies(
        self,
        project_id: str,
        recording_id: str,
        recording_dir: Path,
    ) -> Iterable[_DependencyRecord]:
        project_dir = self._project_dir(project_id)
        manifest_path = project_dir / "project.json"
        manifest_ok, manifest_payload = self._read_json_payload(manifest_path)
        if not manifest_ok:
            yield self._unreadable_metadata_dependency(
                manifest_path,
                recording_id,
                "Project manifest is unreadable; recording deletion is blocked.",
            )
            manifest_payload = {}
        if str(manifest_payload.get("last_active_recording_id") or "") == recording_id:
            yield _DependencyRecord(
                dependency_id="project:last_active_recording",
                kind="active_recording_selection",
                display_name="project active recording selection",
                recording_id=recording_id,
                path=project_dir / "project.json",
                artifact_count=1,
                size_bytes=self._file_size(project_dir / "project.json"),
                cleanup_supported=True,
                blocking=False,
                reason="The active recording pointer will be cleared.",
                cleanup_action="clear_project_active_recording",
            )
        selection_path = project_dir / "derived" / _SELECTION_FILE
        selection_ok, selections = self._read_json_payload(selection_path)
        if selection_path.exists() and not selection_ok:
            yield self._unreadable_metadata_dependency(
                selection_path,
                recording_id,
                "Analysis source selections are unreadable; deletion is blocked.",
            )
            selections = {}
        selection_map = selections.get("selections", selections) if isinstance(selections, dict) else {}
        if isinstance(selection_map, dict) and recording_id in selection_map:
            yield _DependencyRecord(
                dependency_id="project:analysis_source_selection",
                kind="active_source_selection",
                display_name="recording analysis source selection",
                recording_id=recording_id,
                path=selection_path,
                artifact_count=1,
                size_bytes=self._file_size(selection_path),
                cleanup_supported=True,
                blocking=False,
                reason="The recording source selection will be removed.",
                cleanup_action="remove_recording_selection",
            )

        for reference in self._json_references(
            project_id,
            recording_id,
            recording_id,
            recording_reference=True,
        ):
            if reference.dependency_id in {
                "project:last_active_recording",
                "project:analysis_source_selection",
            }:
                continue
            yield reference

    def _json_references(
        self,
        project_id: str,
        recording_id: str,
        needle: str,
        *,
        excluded_roots: tuple[Path, ...] = (),
        recording_reference: bool = False,
    ) -> Iterable[_DependencyRecord]:
        """Find explicit source/recording pins without scanning binary data."""

        project_dir = self._project_dir(project_id)
        # Scan project metadata and every recording's derived namespace. A
        # source/recording can be pinned by AOI, Review, Epoch, Statistics,
        # mapping, recipe, dataset, or export artifacts belonging to another
        # recording. Raw ``source/`` files are intentionally excluded.
        roots = [project_dir / "project.json", project_dir / "derived"]
        recordings_dir = project_dir / "recordings"
        if recordings_dir.is_dir() and not recordings_dir.is_symlink():
            for child in sorted(recordings_dir.iterdir(), key=lambda item: item.name):
                if child.is_dir() and not child.is_symlink():
                    roots.append(child / "derived")

        seen: set[Path] = set()
        for root in roots:
            if root.is_file():
                file_candidates = (root,)
            elif root.is_dir():
                file_candidates = self._metadata_files(root)
            else:
                continue
            for path in file_candidates:
                if path.is_symlink():
                    continue
                if (
                    path.parent == project_dir / "derived" / "aoi_library"
                    and path.name.startswith("library.backup-")
                    and path.suffix.casefold() == ".json"
                ):
                    # These immutable snapshots are recovery copies, not
                    # active source metadata for dependency planning.
                    continue
                try:
                    resolved = path.resolve(strict=True)
                    if resolved in seen or any(
                        self._is_nested(resolved, root_path) for root_path in excluded_roots
                    ):
                        continue
                    seen.add(resolved)
                    if path.stat().st_size > _JSON_MAX_BYTES:
                        yield self._unreadable_metadata_dependency(
                            resolved,
                            recording_id,
                            f"Metadata file '{path.name}' exceeds the safe audit limit.",
                        )
                        continue
                except OSError:
                    yield self._unreadable_metadata_dependency(
                        path,
                        recording_id,
                        f"Metadata file '{path.name}' could not be inspected.",
                    )
                    continue

                ok, payload = self._read_json_payload(path)
                if not ok:
                    yield self._unreadable_metadata_dependency(
                        resolved,
                        recording_id,
                        f"Metadata file '{path.name}' is unreadable; deletion is blocked.",
                    )
                    continue
                if not self._contains_pin(payload, needle, recording_reference=recording_reference):
                    continue
                kind = "recording_dependency" if recording_reference else "source_dependency"
                yield _DependencyRecord(
                    dependency_id=f"json:{resolved}",
                    kind=kind,
                    display_name=f"pinned artifact {path.name}",
                    source_id=None if recording_reference else needle,
                    recording_id=recording_id,
                    path=resolved,
                    artifact_count=1,
                    size_bytes=self._file_size(resolved),
                    source_owned=False,
                    cleanup_supported=False,
                    blocking=True,
                    reason=(
                        f"{path.name} explicitly references recording '{needle}'."
                        if recording_reference
                        else f"{path.name} explicitly references source '{needle}'."
                    ),
                )

    @staticmethod
    def _contains_pin(payload: Any, needle: str, *, recording_reference: bool) -> bool:
        if isinstance(payload, dict):
            for key, value in payload.items():
                key_name = str(key).casefold()
                if recording_reference:
                    relevant = key_name in {
                        "recording_id",
                        "recording_ids",
                        "source_recording_id",
                        "recording",
                        "recordings",
                        "scope_recording_ids",
                        "recording_parent_versions",
                    }
                else:
                    relevant = key_name in {
                        "analysis_source_id",
                        "source_id",
                        "source_ids",
                        "analysis_source_ids",
                        "source_snapshot_id",
                        "source_version_id",
                        "video_source_id",
                        "selections",
                    }
                if relevant and RecordingManagementService._value_contains(value, needle):
                    return True
                if RecordingManagementService._contains_pin(
                    value,
                    needle,
                    recording_reference=recording_reference,
                ):
                    return True
        elif isinstance(payload, list):
            return any(
                RecordingManagementService._contains_pin(
                    item,
                    needle,
                    recording_reference=recording_reference,
                )
                for item in payload
            )
        return False

    @staticmethod
    def _value_contains(value: Any, needle: str) -> bool:
        if isinstance(value, str):
            return value == needle
        if isinstance(value, (list, tuple, set)):
            return any(str(item) == needle for item in value)
        if isinstance(value, dict):
            return str(needle) in {str(key) for key in value} or any(
                RecordingManagementService._value_contains(item, needle)
                for item in value.values()
            )
        return False

    def _is_pointer_path(self, project_id: str, recording_id: str, path: Path) -> bool:
        """Return whether ``path`` is one of the two managed pointer files."""

        try:
            resolved = path.resolve(strict=False)
            project_dir = self._project_dir(project_id)
            expected = {
                (project_dir / "derived" / _SELECTION_FILE).resolve(strict=False),
                (
                    self._recording_dir(project_id, recording_id)
                    / "derived"
                    / "epochs"
                    / "active_revision.json"
                ).resolve(strict=False),
            }
        except (HeadGazeError, OSError):
            return False
        return resolved in expected

    def _is_managed_pointer_path(
        self,
        project_id: str,
        recording_id: str,
        path: Path,
    ) -> bool:
        """Return whether a path is shared metadata updated in place.

        Source-owned artifacts may be moved to the recoverable trash area
        during an explicit cascade. Shared selection/epoch pointers must stay
        in place so unrelated recording/source selections are preserved.
        """

        return self._is_pointer_path(project_id, recording_id, path)

    def _source_item(self, plan: _SourcePlan) -> AnalysisSourceDeletionItemDTO:
        source = plan.source
        source_id = str(source.source_id)
        protected = source_id == "original_scene"
        blocked_reasons = list(plan.blocked_reasons)
        if protected:
            blocked_reasons.append(
                "original_scene cannot be deleted individually; use whole-recording deletion."
            )
        if source.provenance.get("diagnostic_only", False):
            blocked_reasons.append("Diagnostic-only rows do not own a source package.")
        blocked_reasons.extend(
            dependency.reason or dependency.display_name
            for dependency in plan.dependencies
            if dependency.blocking and not dependency.cleanup_supported
        )
        unsupported = any(
            dependency.blocking and not dependency.cleanup_supported
            for dependency in plan.dependencies
        )
        return AnalysisSourceDeletionItemDTO(
            source_id=source_id,
            display_name=str(source.display_name),
            kind=str(source.kind),
            status=str(source.status),
            created_at_utc=str(getattr(source, "created_at_utc", "") or ""),
            available=bool(source.available),
            deletable=bool(
                plan.root is not None
                and not protected
                and not source.provenance.get("diagnostic_only", False)
                and not unsupported
                and not blocked_reasons
            ),
            size_bytes=plan.size_bytes,
            core_size_bytes=plan.core_size_bytes,
            owned_artifact_size_bytes=plan.owned_artifact_size_bytes,
            shared_metadata_size_bytes=plan.shared_metadata_size_bytes,
            reclaimable_size_bytes=plan.size_bytes if not unsupported else 0,
            dependencies=[self._dependency_dto(item) for item in plan.dependencies],
            blocked_reasons=list(dict.fromkeys(blocked_reasons)),
        )

    @staticmethod
    def _dependency_dto(dependency: _DependencyRecord) -> RecordingDependencyDTO:
        return RecordingDependencyDTO(
            dependency_id=dependency.dependency_id,
            kind=dependency.kind,
            display_name=dependency.display_name,
            source_id=dependency.source_id,
            recording_id=dependency.recording_id,
            artifact_count=dependency.artifact_count,
            size_bytes=dependency.size_bytes,
            source_owned=dependency.source_owned,
            cleanup_supported=dependency.cleanup_supported,
            blocking=dependency.blocking,
            reason=dependency.reason,
        )

    # ------------------------------------------------------------------
    # Safe paths, tokens, selection cleanup, and recoverable trash
    # ------------------------------------------------------------------

    def _project_dir(self, project_id: str) -> Path:
        """Resolve an existing project without creating a missing package."""

        try:
            valid_project_id = validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
        projects_dir = self._store.workspace_root / "projects"
        project_dir = projects_dir / valid_project_id
        if project_dir.is_symlink() or not project_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{project_id}' was not found.",
            )
        try:
            resolved = project_dir.resolve(strict=True)
            resolved.relative_to(projects_dir.resolve(strict=True))
        except (OSError, ValueError) as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Project path escapes the workspace projects directory.",
            ) from error
        manifest_path = resolved / "project.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{project_id}' has no valid manifest.",
            )
        return resolved

    def _recording_dir(self, project_id: str, recording_id: str) -> Path:
        try:
            validate_id(str(project_id), IdKind.PROJECT)
            validate_id(str(recording_id), IdKind.RECORDING)
        except ValueError as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
        project_dir = self._project_dir(project_id)
        recordings_dir = project_dir / "recordings"
        recording_dir = recordings_dir / recording_id
        if recordings_dir.is_symlink() or not recordings_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Recording '{recording_id}' was not found in project '{project_id}'.",
            )
        if recording_dir.is_symlink() or not recording_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Recording '{recording_id}' was not found in project '{project_id}'.",
            )
        try:
            resolved_recording_dir = recording_dir.resolve(strict=True)
            resolved_recording_dir.relative_to(recordings_dir.resolve(strict=True))
        except (OSError, ValueError) as error:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Recording path escapes recordings directory.") from error
        manifest_path = resolved_recording_dir / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise HeadGazeError(
                ErrorCode.RECORDING_NOT_FOUND,
                f"Recording '{recording_id}' has no valid manifest.",
            )
        return resolved_recording_dir

    def _read_recording_manifest(self, recording_dir: Path) -> dict[str, Any]:
        payload = self._read_json(recording_dir / "manifest.json")
        if not payload:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Recording manifest is unreadable: '{recording_dir / 'manifest.json'}'.",
            )
        return payload

    @staticmethod
    def _participant_id(manifest: dict[str, Any]) -> str | None:
        value = manifest.get("participant_id")
        return str(value) if value is not None and str(value).strip() else None

    def _issue_confirmation_token(
        self,
        project_id: str,
        recording_id: str,
        *,
        source_id: str | None = None,
        scope: str = "recording",
    ) -> str:
        now = datetime.now(timezone.utc).timestamp()
        token = f"confirm_{secrets.token_urlsafe(24)}"
        self._confirmation_tokens[token] = (
            project_id,
            recording_id,
            source_id,
            scope,
            now + _TOKEN_TTL_SECONDS,
        )
        # Keep the in-memory map bounded when a user opens many dialogs.
        self._confirmation_tokens = {
            key: value for key, value in self._confirmation_tokens.items() if value[4] > now
        }
        return token

    def _consume_confirmation_token(
        self,
        project_id: str,
        recording_id: str,
        token: str,
        *,
        source_id: str | None = None,
        scope: str = "recording",
    ) -> None:
        now = datetime.now(timezone.utc).timestamp()
        record = self._confirmation_tokens.pop(str(token or ""), None)
        if (
            record is None
            or record[0] != project_id
            or record[1] != recording_id
            or record[2] != source_id
            or record[3] != scope
            or record[4] <= now
        ):
            raise HeadGazeError(
                ErrorCode.RECORDING_DELETE_CONFIRMATION_REQUIRED,
                "A fresh confirmation token for this exact recording/source operation is required.",
                recoverable=True,
            )

    def _trash_root(
        self,
        project_id: str,
        operation_id: str,
        category: str,
        recording_id: str | None = None,
        *,
        planned_labels: Iterable[str] = (),
    ) -> Path:
        project_dir = self._project_dir(project_id)
        root = project_dir / ".trash" / category / operation_id
        if recording_id:
            root /= recording_id
        labels = tuple(str(label) for label in planned_labels)
        planned_paths: list[Path] = [root]
        collision_suffix = f"_{max(1, len(labels))}"
        for label in labels:
            target_name = self._safe_trash_name(label, label)
            target = root / target_name
            planned_paths.extend((target, root / f"{target_name}{collision_suffix}"))
        ensure_path_budget(planned_paths, operation="stage recording management trash")
        root.mkdir(parents=True, exist_ok=False)
        return root

    def _move_to_trash(self, path: Path, trash_root: Path, label: str) -> _MoveRecord:
        if path.is_symlink() or not path.exists():
            raise HeadGazeError(
                ErrorCode.DELETE_OPERATION_FAILED,
                f"Refusing to trash missing or symbolic-link path: '{path}'.",
            )
        target_name = self._safe_trash_name(label, path.name)
        target = trash_root / target_name
        suffix = 0
        while target.exists():
            suffix += 1
            target = trash_root / f"{target_name}_{suffix}"
        artifact_count = self._tree_file_count(path) if path.is_dir() else 1
        size_bytes = self._tree_size(path)
        path.rename(target)
        return _MoveRecord(
            original=path,
            trashed=target,
            artifact_count=artifact_count,
            size_bytes=size_bytes,
        )

    @staticmethod
    def _safe_trash_name(label: str, fallback: str) -> str:
        raw = str(label or fallback)
        sanitized = "".join(char if char.isalnum() or char in "._-" else "_" for char in raw)
        return sanitized.strip("._") or "artifact"

    @staticmethod
    def _rollback_moves(moved: list[_MoveRecord]) -> None:
        for item in reversed(moved):
            if not item.trashed.exists() or item.original.exists():
                continue
            try:
                item.original.parent.mkdir(parents=True, exist_ok=True)
                item.trashed.rename(item.original)
            except OSError:
                # The original command is already reported as recoverable;
                # leave the item in .trash instead of risking overwrite.
                continue

    def _update_project_after_recording_delete(
        self,
        project_id: str,
        recording_id: str,
    ) -> None:
        """Update the project manifest after a recording is moved to trash.

        ``recording_count`` is persisted metadata, not merely a display value.
        Recompute it from the remaining validated recording directories so a
        stale count cannot survive a successful delete. The active recording
        pointer is cleared only when it points at the deleted recording.
        """

        manifest_path = self._project_dir(project_id) / "project.json"
        manifest = self._store.read_json_model(manifest_path, ProjectManifest)
        recordings_dir = self._project_dir(project_id) / "recordings"
        remaining = 0
        if recordings_dir.is_dir() and not recordings_dir.is_symlink():
            for child in recordings_dir.iterdir():
                if (
                    child.is_dir()
                    and not child.is_symlink()
                    and child.name != str(recording_id)
                    and (child / "manifest.json").is_file()
                    and not (child / "manifest.json").is_symlink()
                ):
                    remaining += 1
        updated = manifest.model_copy(
            update={
                "recording_count": remaining,
                "last_active_recording_id": (
                    None
                    if manifest.last_active_recording_id == recording_id
                    else manifest.last_active_recording_id
                ),
                "updated_at_utc": datetime.now(timezone.utc),
            }
        )
        self._store.write_json_atomic(manifest_path, updated)

    def _restore_selections(self, project_id: str, selections: dict[str, str]) -> None:
        restore = getattr(self._sources, "restore_active_selections", None)
        if callable(restore):
            restore(project_id, selections)
            return
        # Keep compatibility with a narrow test/future catalog that only
        # exposes per-recording selection methods.
        current = self._sources.read_active_selections(project_id)
        for recording_id in set(current) - set(selections):
            remover = getattr(self._sources, "remove_recording_selection", None)
            if callable(remover):
                remover(project_id, recording_id)
        for recording_id, source_id in selections.items():
            self._sources.set_active_selection(project_id, recording_id, source_id)

    def _cleanup_epoch_source_pointers(
        self,
        project_id: str,
        recording_id: str,
        source_ids: tuple[str, ...],
    ) -> None:
        path = self._recording_dir(project_id, recording_id) / "derived" / "epochs" / "active_revision.json"
        payload = self._read_json(path)
        by_source = payload.get("by_source") if isinstance(payload, dict) else None
        if not isinstance(by_source, dict):
            return
        changed = False
        for source_id in source_ids:
            if source_id in by_source:
                by_source.pop(source_id, None)
                changed = True
        if changed:
            path_tmp = path.with_suffix(".tmp")
            path_tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            path_tmp.replace(path)

    def _cleanup_source_scoped_metadata(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
    ) -> None:
        """Rewrite known shared indexes while preserving other source rows."""

        recording_dir = self._recording_dir(project_id, recording_id)
        library_path = self._project_dir(project_id) / "derived" / "aoi_library" / "library.json"
        library_read = self._read_aoi_library(library_path)
        library = [aoi.model_dump(mode="json") for aoi in library_read.aois]

        anchors_path = recording_dir / "derived" / "aoi" / "anchors.json"
        anchors = self._read_json_list(anchors_path)
        filtered_anchors = [
            item
            for item in anchors
            if not (
                isinstance(item, dict)
                and str(item.get("analysis_source_id") or "original_scene") == source_id
            )
        ]
        if len(filtered_anchors) != len(anchors):
            self._write_json_atomic(anchors_path, filtered_anchors)

        library_changed = False
        for aoi in library:
            if not isinstance(aoi, dict):
                continue
            references = aoi.get("references")
            if isinstance(references, list):
                filtered = [
                    item
                    for item in references
                    if not (
                        isinstance(item, dict)
                        and str(item.get("analysis_source_id") or "original_scene") == source_id
                    )
                ]
                if len(filtered) != len(references):
                    aoi["references"] = filtered
                    library_changed = True
            variants = aoi.get("variants")
            if isinstance(variants, list):
                filtered = [
                    item
                    for item in variants
                    if not (
                        isinstance(item, dict)
                        and str(item.get("analysis_source_id") or "original_scene") == source_id
                    )
                ]
                if len(filtered) != len(variants):
                    aoi["variants"] = filtered
                    library_changed = True
        if library_changed:
            self._write_aoi_library_atomic(
                library_path,
                encode_aoi_library_dicts(library, library_read),
            )

        graph_path = recording_dir / "derived" / "aoi" / "review" / "mapping_graph.json"
        graph = self._read_json(graph_path)
        versions = graph.get("versions") if isinstance(graph, dict) else None
        if isinstance(versions, list):
            kept_versions = [
                item
                for item in versions
                if not (
                    isinstance(item, dict)
                    and str(item.get("analysis_source_id") or "original_scene") == source_id
                )
            ]
            if len(kept_versions) != len(versions):
                graph["versions"] = kept_versions
                remaining_run_ids = {
                    str(item.get("mapping_run_id") or "")
                    for item in kept_versions
                    if isinstance(item, dict)
                }
                branches = graph.get("branches")
                if isinstance(branches, list):
                    remaining_version_ids = {
                        str(item.get("version_id") or "")
                        for item in kept_versions
                        if isinstance(item, dict)
                    }
                    repaired_branches: list[Any] = []
                    for branch in branches:
                        if not isinstance(branch, dict):
                            continue
                        run_id = str(branch.get("mapping_run_id") or "")
                        if run_id not in remaining_run_ids:
                            continue
                        if str(branch.get("head_version_id") or "") not in remaining_version_ids:
                            candidates = [
                                item
                                for item in kept_versions
                                if isinstance(item, dict)
                                and str(item.get("mapping_run_id") or "") == run_id
                                and str(item.get("branch_name") or "main")
                                == str(branch.get("name") or "main")
                            ]
                            if not candidates:
                                candidates = [
                                    item
                                    for item in kept_versions
                                    if isinstance(item, dict)
                                    and str(item.get("mapping_run_id") or "") == run_id
                                ]
                            if not candidates:
                                continue
                            head = max(
                                candidates,
                                key=lambda item: int(item.get("version_number") or 0),
                            )
                            branch["head_version_id"] = head.get("version_id")
                        if str(branch.get("base_version_id") or "") not in remaining_version_ids:
                            candidates = [
                                item
                                for item in kept_versions
                                if isinstance(item, dict)
                                and str(item.get("mapping_run_id") or "") == run_id
                            ]
                            if candidates:
                                branch["base_version_id"] = min(
                                    candidates,
                                    key=lambda item: int(item.get("version_number") or 0),
                                ).get("version_id")
                        repaired_branches.append(branch)
                    graph["branches"] = repaired_branches
                published = str(graph.get("published_version_id") or "")
                if published and not any(
                    isinstance(item, dict) and str(item.get("version_id") or "") == published
                    for item in kept_versions
                ):
                    graph["published_version_id"] = None
                self._write_json_atomic(graph_path, graph)

    @staticmethod
    def _write_json_atomic(path: Path, payload: Any) -> None:
        if path.is_symlink():
            raise OSError(f"Refusing to rewrite symbolic-link metadata: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _write_aoi_library_atomic(path: Path, payload: Any) -> Path | None:
        """Replace the shared library only after retaining its prior bytes."""

        if path.is_symlink():
            raise OSError(f"Refusing to rewrite symbolic-link metadata: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / f"library.{uuid4().hex[:12]}.tmp"
        backup_file: Path | None = None
        backup_temporary: Path | None = None
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())

            if path.is_file():
                token = uuid4().hex[:12]
                backup_file = path.parent / f"library.backup-{token}.json"
                backup_temporary = path.parent / f"library.backup-{token}.json.tmp"
                ensure_path_budget(
                    (backup_file, backup_temporary),
                    operation="backup AOI library",
                )
                shutil.copy2(path, backup_temporary)
                os.replace(backup_temporary, backup_file)
                backup_temporary = None

            os.replace(temporary, path)
            return backup_file
        finally:
            for candidate in (temporary, backup_temporary):
                if candidate is None:
                    continue
                try:
                    candidate.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _read_bytes(path: Path) -> bytes | None:
        try:
            if not path.is_file() or path.is_symlink():
                return None
            return path.read_bytes()
        except OSError:
            return None

    @staticmethod
    def _restore_bytes(path: Path, content: bytes | None) -> None:
        if content is None:
            return
        if path.is_symlink():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".restore.tmp")
        temporary.write_bytes(content)
        temporary.replace(path)

    @staticmethod
    def _restore_file_bytes(path: Path, content: bytes | None) -> None:
        """Restore an exact file snapshot, including the absent-file case."""

        if content is None:
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
            except OSError:
                pass
            return
        RecordingManagementService._restore_bytes(path, content)

    @staticmethod
    def _is_nested(path: Path, parent: Path) -> bool:
        try:
            path.resolve().relative_to(parent.resolve())
            return True
        except (OSError, ValueError):
            return False

    @staticmethod
    def _file_size(path: Path) -> int:
        try:
            return int(path.lstat().st_size)
        except OSError:
            return 0

    @classmethod
    def _tree_size(cls, path: Path) -> int:
        if path.is_file() and not path.is_symlink():
            return cls._file_size(path)
        total = 0
        if not path.is_dir() or path.is_symlink():
            return 0
        for current, directories, files in os.walk(path, followlinks=False):
            current_path = Path(current)
            directories[:] = [name for name in directories if not (current_path / name).is_symlink()]
            for filename in files:
                total += cls._file_size(current_path / filename)
        return total

    @classmethod
    def _tree_file_count(cls, path: Path) -> int:
        if path.is_file() and not path.is_symlink():
            return 1
        count = 0
        if not path.is_dir() or path.is_symlink():
            return 0
        for current, directories, files in os.walk(path, followlinks=False):
            current_path = Path(current)
            directories[:] = [name for name in directories if not (current_path / name).is_symlink()]
            count += sum(1 for filename in files if not (current_path / filename).is_symlink())
        return count

    @classmethod
    def _unique_record_size(cls, paths: Iterable[Path | None]) -> int:
        """Sum disjoint file/directory footprints without double counting."""

        resolved_paths: list[Path] = []
        for path in paths:
            if path is None:
                continue
            try:
                resolved = path.resolve(strict=True)
            except (OSError, ValueError):
                continue
            if not resolved.exists() or resolved.is_symlink():
                continue
            if any(cls._is_nested(resolved, parent) for parent in resolved_paths):
                continue
            resolved_paths = [
                parent for parent in resolved_paths if not cls._is_nested(parent, resolved)
            ]
            resolved_paths.append(resolved)
        return sum(cls._tree_size(path) for path in resolved_paths)

    def _trash_inventory(self, project_id: str) -> tuple[int, int]:
        """Return bytes and file count in the validated project-local trash."""

        project_dir = self._project_dir(project_id)
        trash_root = project_dir / ".trash"
        if trash_root.is_symlink() or not trash_root.is_dir():
            return 0, 0
        total = 0
        count = 0
        for child in trash_root.iterdir():
            if child.is_symlink():
                # A symlink has no owned payload; purge treats it as one link.
                count += 1
                continue
            total += self._tree_size(child)
            count += self._tree_file_count(child) if child.is_dir() else 1
        return total, count

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            if not path.is_file() or path.is_symlink():
                return {}
            if path.stat().st_size > _JSON_MAX_BYTES:
                return {}
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _read_json_payload(path: Path) -> tuple[bool, Any]:
        """Read metadata without conflating an empty object and parse failure."""

        try:
            if not path.is_file() or path.is_symlink():
                return False, None
            text = path.read_text(encoding="utf-8")
            if path.suffix.casefold() == ".jsonl":
                payload = [json.loads(line) for line in text.splitlines() if line.strip()]
            else:
                payload = json.loads(text)
        except (OSError, TypeError, ValueError):
            return False, None
        return True, payload

    @staticmethod
    def _metadata_files(root: Path) -> tuple[Path, ...]:
        """Yield bounded-audit metadata files below *root* without symlinks."""

        values: list[Path] = []
        for current, directories, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            directories[:] = [
                name
                for name in directories
                if not (current_path / name).is_symlink()
            ]
            for filename in files:
                path = current_path / filename
                if path.suffix.casefold() in _METADATA_SUFFIXES and not path.is_symlink():
                    values.append(path)
        return tuple(sorted(values, key=lambda item: str(item)))

    @staticmethod
    def _unreadable_metadata_dependency(
        path: Path,
        recording_id: str,
        reason: str,
    ) -> _DependencyRecord:
        return _DependencyRecord(
            dependency_id=f"metadata_unreadable:{path}",
            kind="unreadable_metadata",
            display_name=f"unreadable metadata {path.name}",
            recording_id=recording_id,
            path=path,
            artifact_count=1,
            size_bytes=RecordingManagementService._file_size(path),
            source_owned=False,
            cleanup_supported=False,
            blocking=True,
            reason=reason,
        )
