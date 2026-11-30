"""Application service for immutable AOI mapping versions and branches."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.models import (
    MappingBranch,
    MappingVersion,
    MappingVersionStatus,
    PublishedMappingPointer,
)
from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_dirs
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.mapping_version_store import MappingGraph, MappingVersionStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


class MappingVersionService:
    """Own the mapping version graph and its statistics approval pointer."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = MappingVersionStore(store)
        self._filesystem_store = store

    def ensure_original_version(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        created_by: str | None = None,
        source: str = "legacy_mapping",
        analysis_source_id: str | None = None,
        analysis_source_kind: str = "original_scene",
        source_video_sha256: str | None = None,
        transfer_run_id: str | None = None,
        alignment_id: str | None = None,
        event_projection_id: str | None = None,
    ) -> MappingVersion:
        with self._store.graph_lock(project_id, recording_id):
            # A lazy version lookup often knows only the mapping run ID.  Do
            # the source resolution while holding the same graph lock used by
            # the read/create sequence, so two callers cannot observe a
            # different manifest set and publish competing source pins.
            if analysis_source_id is None:
                manifest_metadata = self._mapping_run_source_metadata(
                    project_id,
                    recording_id,
                    mapping_run_id,
                )
                analysis_source_id = str(
                    manifest_metadata.get("analysis_source_id") or "original_scene"
                ).strip() or "original_scene"
                analysis_source_kind = str(
                    manifest_metadata.get("analysis_source_kind")
                    or analysis_source_kind
                    or "original_scene"
                ).strip() or "original_scene"
                source_video_sha256 = (
                    manifest_metadata.get("source_video_sha256") or source_video_sha256
                )
                transfer_run_id = manifest_metadata.get("transfer_run_id") or transfer_run_id
                alignment_id = manifest_metadata.get("alignment_id") or alignment_id
                event_projection_id = (
                    manifest_metadata.get("event_projection_id") or event_projection_id
                )
            else:
                analysis_source_id = str(analysis_source_id).strip() or "original_scene"
            graph = self._store.load_graph(project_id, recording_id)
            existing = next(
                (
                    version
                    for version in graph.versions
                    if version.mapping_run_id == mapping_run_id
                    and version.version_number == 0
                    and version.parent_version_id is None
                ),
                None,
            )
            if existing is not None:
                requested_source_id = str(analysis_source_id or "original_scene")
                existing_source_id = str(
                    getattr(existing, "analysis_source_id", "original_scene")
                    or "original_scene"
                )
                if requested_source_id != existing_source_id:
                    raise ValueError(
                        "mapping run already belongs to a different analysis source"
                    )
                if not any(
                    branch.mapping_run_id == mapping_run_id and branch.name == "main"
                    for branch in graph.branches
                ):
                    graph.branches.append(
                        MappingBranch(
                            branch_id=f"BRANCH_{new_ulid()}",
                            mapping_run_id=mapping_run_id,
                            name="main",
                            base_version_id=existing.version_id,
                            head_version_id=existing.version_id,
                            created_by=created_by,
                        )
                    )
                    self._store.save_graph(project_id, recording_id, graph)
                return existing

            original = MappingVersion(
                version_id=f"MV_{new_ulid()}",
                mapping_run_id=mapping_run_id,
                branch_name="main",
                version_number=0,
                status=MappingVersionStatus.ORIGINAL,
                created_by=created_by,
                source=source,
                analysis_source_id=str(analysis_source_id or "original_scene"),
                analysis_source_kind=str(analysis_source_kind or "original_scene"),
                source_video_sha256=source_video_sha256,
                transfer_run_id=transfer_run_id,
                alignment_id=alignment_id,
                event_projection_id=event_projection_id,
            )
            graph.versions.append(original)
            graph.branches.append(
                MappingBranch(
                    branch_id=f"BRANCH_{new_ulid()}",
                    mapping_run_id=mapping_run_id,
                    name="main",
                    base_version_id=original.version_id,
                    head_version_id=original.version_id,
                    created_by=created_by,
                )
            )
            self._store.save_graph(project_id, recording_id, graph)
            return original

    def list_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        analysis_source_id: str | None = None,
    ) -> list[MappingVersion]:
        versions = self._store.list_versions(project_id, recording_id, mapping_run_id)
        if not versions and self._legacy_mapping_exists(project_id, recording_id, mapping_run_id):
            versions = [
                self.ensure_original_version(
                    project_id,
                    recording_id,
                    mapping_run_id,
                    source="legacy_mapping",
                    analysis_source_id=analysis_source_id,
                )
            ]
        return sorted(versions, key=lambda version: (version.branch_name, version.version_number, version.created_at_utc))

    def get_mapping_run_display_metadata(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> dict[str, str]:
        """Return manifest-backed display metadata for one mapping run.

        The version graph may be lazily initialized during Review, so its V0
        ``created_at_utc`` can be newer than the mapping computation itself.
        The completed run manifest is the source of truth for the run time.
        """
        return self._mapping_run_source_metadata(
            project_id,
            recording_id,
            mapping_run_id,
        )

    def get_version(self, project_id: str, recording_id: str, version_id: str) -> MappingVersion:
        version = self._store.get_version(project_id, recording_id, version_id)
        if version is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Mapping version '{version_id}' was not found.")
        return version

    def list_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingBranch]:
        return sorted(
            self._store.list_branches(project_id, recording_id, mapping_run_id),
            key=lambda branch: branch.created_at_utc,
        )

    def get_branch(self, project_id: str, recording_id: str, branch_id: str) -> MappingBranch:
        branch = self._store.get_branch(project_id, recording_id, branch_id)
        if branch is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Mapping branch '{branch_id}' was not found.")
        return branch

    def get_branch_by_name(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_name: str,
    ) -> MappingBranch:
        branch = next(
            (
                branch
                for branch in self._store.list_branches(project_id, recording_id, mapping_run_id)
                if branch.name == branch_name
            ),
            None,
        )
        if branch is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Mapping branch '{branch_name}' was not found.")
        return branch

    def create_branch(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        from_version_id: str,
        branch_name: str,
        *,
        created_by: str | None = None,
    ) -> MappingBranch:
        if not branch_name.strip():
            raise ValueError("branch name must not be empty")
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            base = self._find_version(graph, from_version_id)
            if base.mapping_run_id != mapping_run_id:
                raise ValueError("branch base version belongs to a different mapping run")
            if any(branch.mapping_run_id == mapping_run_id and branch.name == branch_name for branch in graph.branches):
                raise ValueError(f"mapping branch name '{branch_name}' is already in use")

            branch = MappingBranch(
                branch_id=f"BRANCH_{new_ulid()}",
                mapping_run_id=mapping_run_id,
                name=branch_name,
                base_version_id=base.version_id,
                head_version_id=base.version_id,
                created_by=created_by,
            )
            graph.branches.append(branch)
            self._store.save_graph(project_id, recording_id, graph)
            return branch

    def ensure_edit_branch(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        from_version_id: str,
        *,
        created_by: str | None = None,
    ) -> MappingBranch:
        """Return an active branch whose head is ``from_version_id``.

        Review can intentionally start from any immutable version in the
        history.  The normal ``main`` branch may already have advanced past
        that version, so using it would fail the commit CAS check.  Reuse an
        existing active fork when possible; otherwise create a uniquely named
        review fork anchored at the selected version.  The selected version
        and every older artifact remain immutable.
        """
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            parent = self._find_version(graph, from_version_id)
            if parent.mapping_run_id != mapping_run_id:
                raise ValueError("edit parent version belongs to a different mapping run")

            matching_heads = [
                branch
                for branch in graph.branches
                if branch.mapping_run_id == mapping_run_id
                and not branch.archived
                and branch.head_version_id == parent.version_id
            ]
            preferred = next(
                (
                    branch
                    for branch in matching_heads
                    if branch.name == parent.branch_name
                ),
                None,
            )
            if preferred is not None:
                return preferred
            if matching_heads:
                return sorted(matching_heads, key=lambda branch: branch.created_at_utc)[0]

            name_stem = f"review-v{parent.version_number}-from-{parent.version_id[-8:]}"
            existing_names = {
                branch.name
                for branch in graph.branches
                if branch.mapping_run_id == mapping_run_id
            }
            branch_name = name_stem
            suffix = 2
            while branch_name in existing_names:
                branch_name = f"{name_stem}-{suffix}"
                suffix += 1

            branch = MappingBranch(
                branch_id=f"BRANCH_{new_ulid()}",
                mapping_run_id=mapping_run_id,
                name=branch_name,
                base_version_id=parent.version_id,
                head_version_id=parent.version_id,
                created_by=created_by,
            )
            graph.branches.append(branch)
            self._store.save_graph(project_id, recording_id, graph)
            return branch

    @staticmethod
    def _next_version_number(graph: MappingGraph, mapping_run_id: str) -> int:
        """Allocate a monotonic display number across all active/history forks."""
        return max(
            (
                version.version_number
                for version in graph.versions
                if version.mapping_run_id == mapping_run_id
            ),
            default=-1,
        ) + 1

    def create_child_version(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        parent_version_id: str,
        branch_name: str,
        *,
        source: str = "recomputed",
        created_by: str | None = None,
        status: MappingVersionStatus = MappingVersionStatus.NEEDS_VERIFICATION,
        artifact_ref: str | None = None,
        analysis_source_id: str | None = None,
        analysis_source_kind: str | None = None,
        source_video_sha256: str | None = None,
        transfer_run_id: str | None = None,
        alignment_id: str | None = None,
        event_projection_id: str | None = None,
    ) -> MappingVersion:
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            parent = self._find_version(graph, parent_version_id)
            if parent.mapping_run_id != mapping_run_id:
                raise ValueError("parent version belongs to a different mapping run")
            branch = next(
                (
                    branch
                    for branch in graph.branches
                    if branch.mapping_run_id == mapping_run_id and branch.name == branch_name
                ),
                None,
            )
            if branch is None:
                raise ValueError(f"mapping branch '{branch_name}' was not found")
            if branch.archived:
                raise ValueError(f"mapping branch '{branch_name}' is archived")
            if branch.head_version_id != parent_version_id:
                raise ValueError("parent version is not the selected branch head")

            child = MappingVersion(
                version_id=f"MV_{new_ulid()}",
                mapping_run_id=mapping_run_id,
                parent_version_id=parent.version_id,
                branch_name=branch.name,
                version_number=self._next_version_number(graph, mapping_run_id),
                status=status,
                created_by=created_by,
                source=source,
                artifact_ref=artifact_ref,
                analysis_source_id=str(
                    analysis_source_id
                    if analysis_source_id is not None
                    else getattr(parent, "analysis_source_id", "original_scene")
                ) or "original_scene",
                analysis_source_kind=str(
                    analysis_source_kind
                    if analysis_source_kind is not None
                    else getattr(parent, "analysis_source_kind", "original_scene")
                ) or "original_scene",
                source_video_sha256=(
                    source_video_sha256
                    if source_video_sha256 is not None
                    else getattr(parent, "source_video_sha256", None)
                ),
                transfer_run_id=(
                    transfer_run_id
                    if transfer_run_id is not None
                    else getattr(parent, "transfer_run_id", None)
                ),
                alignment_id=(
                    alignment_id
                    if alignment_id is not None
                    else getattr(parent, "alignment_id", None)
                ),
                event_projection_id=(
                    event_projection_id
                    if event_projection_id is not None
                    else getattr(parent, "event_projection_id", None)
                ),
            )
            graph.versions.append(child)
            graph.branches[
                next(index for index, item in enumerate(graph.branches) if item.branch_id == branch.branch_id)
            ] = branch.model_copy(update={"head_version_id": child.version_id})
            self._store.save_graph(project_id, recording_id, graph)
            return child

    def commit_recomputed_version(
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
        """Commit a staged child under a cross-instance, retryable transaction.

        ``MappingVersionStore.load_graph`` and ``save_graph`` are deliberately
        small persistence primitives, not a compare-and-swap operation.  The
        lock below therefore covers the complete critical section: graph
        re-read, expected-head validation, idempotency lookup, artifact move,
        and graph save.  A commit intent remains on disk until the graph save
        succeeds so a process crash cannot cause a retry to create a second
        child version.
        """
        stage = Path(staging_path).resolve()
        try:
            stage.relative_to(self._filesystem_store.workspace_root)
        except ValueError as error:
            raise ValueError("staging path is outside the workspace") from error
        requested_key = str(idempotency_key or "").strip()
        # Older callers did not provide a key.  The staging path is stable for
        # that request and gives those callers the same crash-retry behavior;
        # new Review callers must pass their durable operation/batch key.
        commit_key = requested_key or f"staging:{stage}"
        intent_path = self._commit_intent_path(project_id, recording_id, commit_key)

        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            existing = next(
                (version for version in graph.versions if version.idempotency_key == commit_key),
                None,
            )
            if existing is not None:
                self._validate_existing_commit(
                    existing,
                    project_id=project_id,
                    recording_id=recording_id,
                    parent_version_id=parent_version_id,
                    branch_id=branch_id,
                    staging_path=stage,
                    source_bundle_hash=source_bundle_hash,
                    operation_manifest_ref=operation_manifest_ref,
                    analysis_source_id=analysis_source_id,
                    analysis_source_kind=analysis_source_kind,
                    source_video_sha256=source_video_sha256,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
                if intent_path.exists():
                    self._remove_commit_intent(intent_path)
                return existing

            intent = self._read_commit_intent(intent_path)
            if intent is None:
                self._validate_recompute_stage(stage)
                required_hashes = self._artifact_content_hashes(stage)
                parent = self._find_version(graph, parent_version_id)
                branch = self._find_branch(graph, branch_id)
                if branch.mapping_run_id != parent.mapping_run_id:
                    raise ValueError("branch and parent version belong to different mapping runs")
                if branch.archived or branch.head_version_id != parent_version_id:
                    raise ValueError("recompute parent is not the active branch head")
                child_id = f"MV_{new_ulid()}"
                artifact_ref = (Path("derived") / "aoi" / "mapping_versions" / child_id).as_posix()
                intent = {
                    "schema_version": "1.0",
                    "project_id": project_id,
                    "recording_id": recording_id,
                    "branch_id": branch_id,
                    "parent_version_id": parent_version_id,
                    "mapping_run_id": parent.mapping_run_id,
                    "branch_name": branch.name,
                    "child_id": child_id,
                    "artifact_ref": artifact_ref,
                    "staging_path": str(stage),
                    "created_by": created_by,
                    "idempotency_key": commit_key,
                    "artifact_content_hashes": required_hashes,
                    "source_bundle_hash": source_bundle_hash,
                    "operation_manifest_ref": operation_manifest_ref,
                    "analysis_source_id": analysis_source_id,
                    "analysis_source_kind": analysis_source_kind,
                    "source_video_sha256": source_video_sha256,
                    "transfer_run_id": transfer_run_id,
                    "alignment_id": alignment_id,
                    "event_projection_id": event_projection_id,
                }
                self._write_commit_intent(intent_path, intent)
            else:
                requested_stage = stage
                self._validate_commit_intent(
                    intent,
                    project_id=project_id,
                    recording_id=recording_id,
                    branch_id=branch_id,
                    parent_version_id=parent_version_id,
                    idempotency_key=commit_key,
                    staging_path=requested_stage,
                    source_bundle_hash=source_bundle_hash,
                    operation_manifest_ref=operation_manifest_ref,
                    analysis_source_id=analysis_source_id,
                    analysis_source_kind=analysis_source_kind,
                    source_video_sha256=source_video_sha256,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
                # The intent is authoritative after a crash.  Do not let a
                # retry silently point it at another staging directory.
                stage = Path(str(intent["staging_path"])).resolve()
                try:
                    stage.relative_to(self._filesystem_store.workspace_root)
                except ValueError as error:
                    raise ValueError("commit intent staging path is outside the workspace") from error

            parent = self._find_version(graph, str(intent["parent_version_id"]))
            branch = self._find_branch(graph, str(intent["branch_id"]))
            if branch.mapping_run_id != parent.mapping_run_id:
                raise ValueError("branch and parent version belong to different mapping runs")
            if branch.archived or branch.head_version_id != parent.version_id:
                raise ValueError("recompute parent is not the active branch head")
            child_id = str(intent["child_id"])
            artifact_ref = str(intent["artifact_ref"])
            final_dir = self._resolve_artifact_dir(project_id, recording_id, artifact_ref)
            existing_id = next(
                (version for version in graph.versions if version.version_id == child_id),
                None,
            )
            if existing_id is not None:
                raise ValueError(f"mapping version artifact intent collides with existing child: {child_id}")

            if final_dir.exists():
                if not final_dir.is_dir():
                    raise FileExistsError(f"mapping version artifact is not a directory: {child_id}")
                self._validate_artifact_directory(
                    final_dir,
                    expected_hashes=intent.get("artifact_content_hashes") or None,
                )
            else:
                self._validate_recompute_stage(stage)
                final_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(stage), str(final_dir))
                self._validate_artifact_directory(
                    final_dir,
                    expected_hashes=intent.get("artifact_content_hashes") or None,
                )

            artifact_content_hashes = self._artifact_content_hashes(final_dir)
            expected_payload_hash = self._commit_payload_hash(
                project_id=project_id,
                recording_id=recording_id,
                branch_id=branch.branch_id,
                parent_version_id=parent.version_id,
                mapping_run_id=parent.mapping_run_id,
                artifact_content_hashes=artifact_content_hashes,
                source_bundle_hash=intent.get("source_bundle_hash"),
                operation_manifest_ref=intent.get("operation_manifest_ref"),
            )
            intent_payload_hash = intent.get("commit_payload_hash")
            if intent_payload_hash and intent_payload_hash != expected_payload_hash:
                raise ValueError("commit intent content hash does not match the staged artifact")
            if intent.get("commit_payload_hash") != expected_payload_hash:
                intent["commit_payload_hash"] = expected_payload_hash
                intent["artifact_content_hashes"] = artifact_content_hashes
                self._write_commit_intent(intent_path, intent)

            child = MappingVersion(
                version_id=child_id,
                mapping_run_id=parent.mapping_run_id,
                parent_version_id=parent.version_id,
                branch_name=branch.name,
                version_number=self._next_version_number(graph, parent.mapping_run_id),
                status=MappingVersionStatus.NEEDS_VERIFICATION,
                created_by=intent.get("created_by") or created_by,
                source="recomputed",
                artifact_ref=artifact_ref,
                idempotency_key=commit_key,
                commit_payload_hash=expected_payload_hash,
                artifact_content_hashes=artifact_content_hashes,
                source_bundle_hash=intent.get("source_bundle_hash") or source_bundle_hash,
                operation_manifest_ref=intent.get("operation_manifest_ref") or operation_manifest_ref,
                analysis_source_id=str(
                    intent.get("analysis_source_id")
                    or getattr(parent, "analysis_source_id", "original_scene")
                    or "original_scene"
                ),
                analysis_source_kind=str(
                    intent.get("analysis_source_kind")
                    or getattr(parent, "analysis_source_kind", "original_scene")
                    or "original_scene"
                ),
                source_video_sha256=(
                    intent.get("source_video_sha256")
                    if intent.get("source_video_sha256") is not None
                    else getattr(parent, "source_video_sha256", None)
                ),
                transfer_run_id=(
                    intent.get("transfer_run_id")
                    if intent.get("transfer_run_id") is not None
                    else getattr(parent, "transfer_run_id", None)
                ),
                alignment_id=(
                    intent.get("alignment_id")
                    if intent.get("alignment_id") is not None
                    else getattr(parent, "alignment_id", None)
                ),
                event_projection_id=(
                    intent.get("event_projection_id")
                    if intent.get("event_projection_id") is not None
                    else getattr(parent, "event_projection_id", None)
                ),
            )
            graph.versions.append(child)
            graph.branches[
                next(index for index, item in enumerate(graph.branches) if item.branch_id == branch.branch_id)
            ] = branch.model_copy(update={"head_version_id": child.version_id})
            # If this raises, retain both the final artifact and intent.  A
            # later retry can resume with the same child ID.
            self._store.save_graph(project_id, recording_id, graph)
            self._remove_commit_intent(intent_path)
            return child

    def _commit_intent_path(self, project_id: str, recording_id: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return (
            self._filesystem_store.recording_path(project_id, recording_id)
            / "derived"
            / "aoi"
            / "review"
            / "commit_intents"
            / f"{digest}.json"
        )

    def _resolve_artifact_dir(self, project_id: str, recording_id: str, artifact_ref: str) -> Path:
        recording_path = self._filesystem_store.recording_path(project_id, recording_id).resolve()
        artifact_path = (recording_path / artifact_ref).resolve()
        try:
            artifact_path.relative_to(recording_path)
        except ValueError as error:
            raise ValueError("mapping version artifact_ref escapes the recording directory") from error
        return artifact_path

    @staticmethod
    def _validate_recompute_stage(stage: Path) -> None:
        if not stage.is_dir():
            raise ValueError("recompute staging directory does not exist")
        required = tuple(stage / name for name in MappingVersionService._required_artifacts(stage))
        if not all(path.is_file() for path in required):
            raise ValueError("recompute staging directory is incomplete")

    @staticmethod
    def _validate_commit_intent(
        intent: dict,
        *,
        project_id: str,
        recording_id: str,
        branch_id: str,
        parent_version_id: str,
        idempotency_key: str,
        staging_path: Path,
        source_bundle_hash: str | None,
        operation_manifest_ref: str | None,
        analysis_source_id: str | None,
        analysis_source_kind: str | None,
        source_video_sha256: str | None,
        transfer_run_id: str | None,
        alignment_id: str | None,
        event_projection_id: str | None,
    ) -> None:
        expected = {
            "project_id": project_id,
            "recording_id": recording_id,
            "branch_id": branch_id,
            "parent_version_id": parent_version_id,
            "idempotency_key": idempotency_key,
        }
        for field, value in expected.items():
            if intent.get(field) != value:
                raise ValueError(f"commit intent {field} does not match this retry")
        if intent.get("staging_path") != str(staging_path):
            raise ValueError("commit intent staging path does not match this retry")
        if source_bundle_hash is not None and intent.get("source_bundle_hash") != source_bundle_hash:
            raise ValueError("commit intent source bundle hash does not match this retry")
        if operation_manifest_ref is not None and intent.get("operation_manifest_ref") != operation_manifest_ref:
            raise ValueError("commit intent operation manifest does not match this retry")
        expected_source = {
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": analysis_source_kind,
            "source_video_sha256": source_video_sha256,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
        }
        for field, value in expected_source.items():
            if value is not None and intent.get(field) != value:
                raise ValueError(f"commit intent {field} does not match this retry")
        for field in ("child_id", "artifact_ref", "staging_path", "mapping_run_id"):
            if not str(intent.get(field) or "").strip():
                raise ValueError(f"commit intent is missing {field}")

    def _read_commit_intent(self, path: Path) -> dict | None:
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise ValueError(f"mapping commit intent is unreadable: {path}") from error
        if not isinstance(payload, dict):
            raise ValueError("mapping commit intent must be a JSON object")
        return payload

    @staticmethod
    def _write_commit_intent(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = create_sibling_temp_path(path, operation="write Mapping commit intent")
        try:
            temp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)

    @staticmethod
    def _remove_commit_intent(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    def _validate_existing_commit(
        self,
        version: MappingVersion,
        *,
        project_id: str,
        recording_id: str,
        parent_version_id: str,
        branch_id: str,
        staging_path: Path,
        source_bundle_hash: str | None,
        operation_manifest_ref: str | None,
        analysis_source_id: str | None,
        analysis_source_kind: str | None,
        source_video_sha256: str | None,
        transfer_run_id: str | None,
        alignment_id: str | None,
        event_projection_id: str | None,
    ) -> None:
        if version.parent_version_id != parent_version_id:
            raise ValueError("idempotency key is already bound to another parent version")
        graph = self._store.load_graph(project_id, recording_id)
        branch = self._find_branch(graph, branch_id)
        if version.branch_name != branch.name or branch.head_version_id != version.version_id:
            raise ValueError("idempotency key is already bound to another branch head")
        final_dir = self._resolve_artifact_dir(project_id, recording_id, version.artifact_ref or "")
        self._validate_artifact_directory(
            final_dir,
            expected_hashes=version.artifact_content_hashes or None,
        )
        if source_bundle_hash is not None and version.source_bundle_hash != source_bundle_hash:
            raise ValueError("idempotency key is already bound to another source bundle")
        if operation_manifest_ref is not None and version.operation_manifest_ref != operation_manifest_ref:
            raise ValueError("idempotency key is already bound to another operation manifest")
        expected_source = {
            "analysis_source_id": analysis_source_id,
            "analysis_source_kind": analysis_source_kind,
            "source_video_sha256": source_video_sha256,
            "transfer_run_id": transfer_run_id,
            "alignment_id": alignment_id,
            "event_projection_id": event_projection_id,
        }
        for field, value in expected_source.items():
            if value is not None and getattr(version, field, None) != value:
                raise ValueError(f"idempotency key is already bound to another {field}")
        actual_hashes = self._artifact_content_hashes(final_dir)
        if version.artifact_content_hashes and actual_hashes != version.artifact_content_hashes:
            raise ValueError("committed mapping version artifact content has changed")
        actual_payload_hash = self._commit_payload_hash(
            project_id=project_id,
            recording_id=recording_id,
            branch_id=branch.branch_id,
            parent_version_id=parent_version_id,
            mapping_run_id=version.mapping_run_id,
            artifact_content_hashes=actual_hashes,
            source_bundle_hash=version.source_bundle_hash,
            operation_manifest_ref=version.operation_manifest_ref,
        )
        if version.commit_payload_hash and actual_payload_hash != version.commit_payload_hash:
            raise ValueError("committed mapping version request content has changed")
        if staging_path.is_dir():
            self._validate_recompute_stage(staging_path)
            if self._artifact_content_hashes(staging_path) != actual_hashes:
                raise ValueError("idempotency key retry carries different artifact content")

    # Mapping version artifact contracts.  Every mapping version (recompute and
    # Review) must carry the legacy recompute set.  Review commits from the
    # two-tier confirm flow additionally declare the effective fixation table
    # and its derived CSV through the stage manifest schema, so:
    #   * new Review versions require and hash all five artifacts;
    #   * pre-existing three-file versions keep their exact contract and stay
    #     retryable (``_validate_existing_commit`` compares hashes exactly).
    _LEGACY_ARTIFACTS = ("track_state.parquet", "masks.parquet", "manifest.json")
    _REVIEW_EFFECTIVE_ARTIFACTS = (
        "effective_fixation_assignments.parquet",
        "fixation_aoi_effective.csv",
    )
    REVIEW_EFFECTIVE_ARTIFACT_SCHEMA = "review-recompute/2"

    @classmethod
    def _required_artifacts(cls, root: Path) -> tuple[str, ...]:
        """Return the artifact contract declared by this directory's manifest."""
        names = list(cls._LEGACY_ARTIFACTS)
        try:
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            manifest = None
        if isinstance(manifest, dict) and str(manifest.get("schema_version") or "") == (
            cls.REVIEW_EFFECTIVE_ARTIFACT_SCHEMA
        ):
            names.extend(cls._REVIEW_EFFECTIVE_ARTIFACTS)
        return tuple(names)

    @classmethod
    def _artifact_content_hashes(cls, root: Path) -> dict[str, str]:
        required = cls._required_artifacts(root)
        if not root.is_dir() or any(not (root / name).is_file() for name in required):
            raise ValueError("mapping artifact is incomplete")
        hashes = {name: cls._sha256_file(root / name) for name in required}
        # Optional extras are hashed when present so a partial or tampered
        # effective table cannot hide behind the legacy three-file contract.
        for name in cls._REVIEW_EFFECTIVE_ARTIFACTS:
            if name in hashes:
                continue
            candidate = root / name
            if candidate.is_file():
                hashes[name] = cls._sha256_file(candidate)
        return hashes

    @staticmethod
    def _validate_artifact_directory(
        root: Path,
        *,
        expected_hashes: dict[str, str] | None,
    ) -> None:
        actual = MappingVersionService._artifact_content_hashes(root)
        if expected_hashes is not None:
            normalized = {str(key): str(value) for key, value in expected_hashes.items()}
            if actual != normalized:
                raise ValueError("mapping artifact content hash does not match the commit intent")

        try:
            manifest_payload = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise ValueError("mapping artifact manifest is unreadable") from error
        if not isinstance(manifest_payload, dict):
            raise ValueError("mapping artifact manifest must be a JSON object")

    @staticmethod
    def _commit_payload_hash(
        *,
        project_id: str,
        recording_id: str,
        branch_id: str,
        parent_version_id: str,
        mapping_run_id: str,
        artifact_content_hashes: dict[str, str],
        source_bundle_hash: str | None,
        operation_manifest_ref: str | None,
    ) -> str:
        payload = {
            "project_id": project_id,
            "recording_id": recording_id,
            "branch_id": branch_id,
            "parent_version_id": parent_version_id,
            "mapping_run_id": mapping_run_id,
            "artifact_content_hashes": dict(sorted(artifact_content_hashes.items())),
            "source_bundle_hash": source_bundle_hash,
            "operation_manifest_ref": operation_manifest_ref,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def approve_version(self, project_id: str, recording_id: str, version_id: str) -> MappingVersion:
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            selected = self._find_version(graph, version_id)
            if selected.status is MappingVersionStatus.FAILED:
                raise ValueError("a failed mapping version cannot be approved")

            selected_source_id = str(
                getattr(selected, "analysis_source_id", "original_scene")
                or "original_scene"
            )

            updated_versions: list[MappingVersion] = []
            for version in graph.versions:
                if version.version_id == selected.version_id:
                    updated_versions.append(
                        version.model_copy(
                            update={
                                "status": MappingVersionStatus.APPROVED,
                                "approved_for_statistics": True,
                            }
                        )
                    )
                elif (
                    str(getattr(version, "analysis_source_id", "original_scene") or "original_scene")
                    == selected_source_id
                    and (
                        version.approved_for_statistics
                        or version.version_id == graph.published_version_id
                    )
                ):
                    updated_versions.append(
                        version.model_copy(
                            update={
                                "status": MappingVersionStatus.SUPERSEDED,
                                "approved_for_statistics": False,
                            }
                        )
                    )
                else:
                    updated_versions.append(version)
            # Statistics is recording-scoped. Only one explicitly published
            # version may be used even when a recording has several mapping
            # runs.
            graph = graph.model_copy(
                update={
                    "versions": updated_versions,
                    "published_version_id": selected.version_id,
                }
            )
            self._store.save_graph(project_id, recording_id, graph)
            approved = next(
                item for item in updated_versions if item.version_id == selected.version_id
            )
        return approved

    def publish_review_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        *,
        review_session_id: str | None = None,
        published_by: str | None = None,
        total_fixation_count: int = 0,
        confirmed_fixation_count: int = 0,
        effective_fixation_count: int | None = None,
    ) -> tuple[MappingVersion, PublishedMappingPointer]:
        """Publish one Review head as the recording's mapping record.

        The approval (and its ``graph.published_version_id`` pointer) happens
        first through the existing mechanism; the explicit
        ``published_mapping.json`` record is written only after that succeeds,
        so a missing pointer always means "not published" while a present
        pointer always names an approved version.  Re-publishing the same
        version is idempotent and only refreshes the session metadata.
        """
        version = self.approve_version(project_id, recording_id, version_id)
        artifact_dir = self._resolve_artifact_dir(
            project_id, recording_id, version.artifact_ref or ""
        )
        artifact_hashes = self._artifact_content_hashes(artifact_dir)
        manifest_path = artifact_dir / "manifest.json"
        pointer = PublishedMappingPointer(
            analysis_source_id=str(
                getattr(version, "analysis_source_id", "original_scene") or "original_scene"
            ),
            analysis_source_kind=str(
                getattr(version, "analysis_source_kind", "original_scene") or "original_scene"
            ),
            mapping_run_id=version.mapping_run_id,
            version_id=version.version_id,
            parent_version_id=version.parent_version_id,
            review_session_id=str(review_session_id or "").strip() or None,
            published_by=str(published_by or version.created_by or "").strip() or None,
            total_fixation_count=max(0, int(total_fixation_count or 0)),
            confirmed_fixation_count=max(0, int(confirmed_fixation_count or 0)),
            effective_fixation_count=max(
                0,
                int(
                    confirmed_fixation_count
                    if effective_fixation_count is None
                    else effective_fixation_count
                ),
            ),
            artifact_index_sha256=hashlib.sha256(
                json.dumps(artifact_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            manifest_sha256=(
                self._sha256_file(manifest_path) if manifest_path.is_file() else None
            ),
        )
        self._store.save_published_mapping(project_id, recording_id, pointer)
        return version, pointer

    def get_published_mapping(
        self, project_id: str, recording_id: str
    ) -> PublishedMappingPointer | None:
        """Read the explicit published-mapping record, if the recording has one."""
        return self._store.load_published_mapping(project_id, recording_id)

    def published_mapping_path(self, project_id: str, recording_id: str) -> Path:
        """Return the published-mapping record path without reading it."""
        return self._store.published_mapping_path(project_id, recording_id)

    def get_statistics_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str = "original_scene",
    ) -> MappingVersion | None:
        approved = [
            version
            for version in self.list_versions(project_id, recording_id, mapping_run_id)
            if version.approved_for_statistics
            and str(getattr(version, "analysis_source_id", "original_scene") or "original_scene")
            == str(analysis_source_id or "original_scene")
        ]
        if len(approved) > 1:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Multiple mapping versions are approved for statistics.",
            )
        return approved[0] if approved else None

    def get_approved_version_for_recording(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> MappingVersion | None:
        """Resolve the single approved mapping version across all runs.

        Statistics consumes a recording-level source.  Keeping this lookup in
        the version service prevents individual charts/adapters from choosing
        different historical runs or branch heads.
        """

        source_id = str(analysis_source_id or "original_scene")
        graph = self._store.load_graph(project_id, recording_id)
        # The explicit Review publication record wins when it still names an
        # approved, source-pinned version: it is the authoritative "mapping
        # record" written by the Page7 review-complete step.
        try:
            pointer = self._store.load_published_mapping(project_id, recording_id)
        except (OSError, ValueError, TypeError):
            pointer = None
        if pointer is not None:
            selected = next(
                (
                    version
                    for version in graph.versions
                    if version.version_id == pointer.version_id
                ),
                None,
            )
            if (
                selected is not None
                and selected.approved_for_statistics
                and str(getattr(selected, "analysis_source_id", "original_scene") or "original_scene")
                == source_id
            ):
                return selected
            # A pointer that no longer matches an approved source-pinned
            # version (deleted, superseded or another source) must not win:
            # fall through to the legacy resolution instead of returning a
            # stale record.
        if graph.published_version_id:
            selected = next(
                (
                    version
                    for version in graph.versions
                    if version.version_id == graph.published_version_id
                ),
                None,
            )
            if (
                selected is not None
                and selected.approved_for_statistics
                and str(getattr(selected, "analysis_source_id", "original_scene") or "original_scene")
                == source_id
            ):
                return selected
            # A single legacy pointer cannot represent two independently
            # published source pins.  Fall through to the source-filtered
            # approval set instead of returning an external version for an
            # original request (or vice versa).

        # Legacy graph files predate the explicit pointer. Preserve their
        # readable behavior while still rejecting ambiguous approval state.
        approved = [
            version
            for version in graph.versions
            if version.approved_for_statistics
            and str(getattr(version, "analysis_source_id", "original_scene") or "original_scene")
            == source_id
        ]
        if len(approved) > 1:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Multiple mapping versions are approved for this recording.",
            )
        return approved[0] if approved else None

    def artifact_file(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        filename: str,
    ) -> Path:
        """Resolve one immutable artifact file for a selected version."""

        if Path(filename).name != filename:
            raise ValueError("artifact filename must not contain a path")
        version = self.get_version(project_id, recording_id, version_id)
        recording_path = self._filesystem_store.recording_path(project_id, recording_id)
        candidates: list[Path] = []
        if version.artifact_ref:
            artifact_root = (recording_path / version.artifact_ref).resolve()
            try:
                artifact_root.relative_to(recording_path.resolve())
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Mapping version artifact_ref escapes the recording directory.",
                ) from error
            candidates.append(artifact_root / filename)
        for aoi_dir in source_aoi_dirs(
            recording_path,
            getattr(version, "analysis_source_id", "original_scene"),
        ):
            candidates.extend(
                (
                    aoi_dir / f"cmp_{version.mapping_run_id}" / filename,
                    aoi_dir / f"v3_{version.mapping_run_id}" / filename,
                    aoi_dir / "tracking_runs" / version.mapping_run_id / filename,
                    aoi_dir / filename,
                )
            )
        return next((candidate for candidate in candidates if candidate.exists()), candidates[-1])

    def get_lineage(self, project_id: str, recording_id: str, version_id: str) -> list[MappingVersion]:
        graph = self._store.load_graph(project_id, recording_id)
        current = self._find_version(graph, version_id)
        by_id = {version.version_id: version for version in graph.versions}
        lineage: list[MappingVersion] = []
        seen: set[str] = set()
        while current is not None:
            if current.version_id in seen:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Mapping version lineage contains a cycle.")
            seen.add(current.version_id)
            lineage.append(current)
            current = by_id.get(current.parent_version_id) if current.parent_version_id else None
        return list(reversed(lineage))

    def archive_branch(self, project_id: str, recording_id: str, branch_id: str) -> MappingBranch:
        # Branch archive is a graph mutation too. Keep it under the same
        # cross-instance lock as commit/approve so a concurrent child commit
        # cannot be lost by saving a stale graph snapshot.
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            branch = self._find_branch(graph, branch_id)
            updated = branch.model_copy(update={"archived": True})
            graph.branches[
                next(index for index, item in enumerate(graph.branches) if item.branch_id == branch_id)
            ] = updated
            self._store.save_graph(project_id, recording_id, graph)
        return updated

    def recover_staging(self, project_id: str, recording_id: str) -> list[str]:
        """Remove uncommitted recompute staging directories for one recording."""
        removed: list[str] = []
        staging_root = self._filesystem_store.staging_dir(project_id)
        for path in staging_root.iterdir():
            if not path.is_dir() or not path.name.startswith("aoi_recompute_"):
                continue
            manifest_path = path / "manifest.json"
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if payload.get("recording_id") != recording_id:
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path.name)
        return removed

    def _legacy_mapping_exists(self, project_id: str, recording_id: str, mapping_run_id: str) -> bool:
        aoi_dir = self._filesystem_store.recording_path(project_id, recording_id) / "derived" / "aoi"
        roots = [aoi_dir]
        sources_root = aoi_dir / "sources"
        if sources_root.is_dir():
            roots.extend(path for path in sources_root.iterdir() if path.is_dir())
        if any(
            self._completed_v3_run_manifests(
                root,
                project_id=project_id,
                recording_id=recording_id,
                mapping_run_id=mapping_run_id,
            )
            for root in roots
        ):
            return True
        for root in roots:
            if any(
                (
                    (root / "track_state.parquet").exists(),
                    (root / "masks.parquet").exists(),
                    (root / "runs" / f"{mapping_run_id}.json").exists(),
                    (root / "tracking_runs" / mapping_run_id / "run.json").exists(),
                    # AOI Define's fixation mapping is persisted as a completed
                    # continuation run under ``aoi_matching``.  It is a valid
                    # legacy source even when the Review graph has not been
                    # initialized yet, so Review can backfill its immutable
                    # version-zero pointer on first read.
                    (root / "aoi_matching" / mapping_run_id / "run.json").exists(),
                )
            ):
                return True
        return False

    def _mapping_run_source_metadata(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> dict[str, str]:
        """Resolve the immutable source pin declared by one completed run.

        Version creation is sometimes triggered by a read of a legacy run,
        before the Review graph has a version-zero node.  In that path the
        caller cannot safely supply a source from UI state, so inspect the
        run manifests while the graph lock is held.  Only an explicit
        ``analysis_source_id`` is accepted as the source identity; in
        particular, a transfer-run ID is never promoted to a source ID.
        """
        recording_path = self._filesystem_store.recording_path(project_id, recording_id)
        aoi_dir = recording_path / "derived" / "aoi"
        roots = [aoi_dir]
        sources_root = aoi_dir / "sources"
        if sources_root.is_dir():
            try:
                roots.extend(path for path in sources_root.iterdir() if path.is_dir())
            except OSError:
                pass

        relative_manifest_paths = (
            Path("aoi_matching") / str(mapping_run_id) / "run.json",
            Path("tracking_runs") / str(mapping_run_id) / "run.json",
            Path("fixation_attribution") / str(mapping_run_id) / "run.json",
            Path("runs") / f"{mapping_run_id}.json",
        )
        manifests: list[dict[str, object]] = []
        seen_paths: set[Path] = set()
        for root in roots:
            for relative_path in relative_manifest_paths:
                manifest_path = root / relative_path
                if manifest_path in seen_paths:
                    continue
                seen_paths.add(manifest_path)
                try:
                    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if str(payload.get("run_id") or mapping_run_id) != str(mapping_run_id):
                    continue
                if str(payload.get("status") or "").upper() != "COMPLETED":
                    continue
                manifests.append(payload)
            manifests.extend(
                payload
                for _path, payload in self._completed_v3_run_manifests(
                    root,
                    project_id=project_id,
                    recording_id=recording_id,
                    mapping_run_id=mapping_run_id,
                )
            )

        declared_source_ids = {
            str(payload.get("analysis_source_id") or "").strip()
            for payload in manifests
            if str(payload.get("analysis_source_id") or "").strip()
        }
        if len(declared_source_ids) > 1:
            raise ValueError(
                "mapping run ID is ambiguous across analysis sources; select a source explicitly"
            )
        source_id = next(iter(declared_source_ids), "original_scene")
        selected = next(
            (
                payload
                for payload in manifests
                if str(payload.get("analysis_source_id") or "").strip() == source_id
            ),
            None,
        )
        if selected is None and source_id == "original_scene":
            selected = next(iter(manifests), {})
        selected = selected if isinstance(selected, dict) else {}
        metadata = {
            "created_at_utc": str(
                selected.get("created_at_utc")
                or selected.get("started_at_utc")
                or ""
            ).strip(),
            "node_id": str(
                selected.get("node_id")
                or selected.get("mapping_node_id")
                or ""
            ).strip(),
        }
        if source_id == "original_scene":
            return {key: value for key, value in metadata.items() if value}
        metadata.update({
            "analysis_source_id": source_id,
            "analysis_source_kind": str(
                selected.get("analysis_source_kind") or "synced_external"
            ).strip()
            or "synced_external",
            "source_video_sha256": str(
                selected.get("source_video_sha256")
                or selected.get("source_video_sha256_before")
                or ""
            ).strip(),
            "transfer_run_id": str(selected.get("transfer_run_id") or "").strip(),
            "alignment_id": str(selected.get("alignment_id") or "").strip(),
            "event_projection_id": str(selected.get("event_projection_id") or "").strip(),
        })
        return {key: value for key, value in metadata.items() if value}

    @staticmethod
    def _completed_v3_run_manifests(
        aoi_root: Path,
        *,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[tuple[Path, dict[str, object]]]:
        """Find only identity-matching completed V3 or Composite run manifests in one source root."""
        results: list[tuple[Path, dict[str, object]]] = []
        if not aoi_root.is_dir():
            return results
        try:
            candidates: list[Path] = []
            candidates.extend(aoi_root.glob("cmp_*/run.json"))
            candidates.extend(aoi_root.glob("v3_*/run.json"))
            for manifest_path in candidates:
                if ".incomplete" in manifest_path.parts:
                    continue
                try:
                    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                pipeline = str(payload.get("pipeline") or "")
                if pipeline not in {"weighted_evidence_fusion_v3", "composite_aoi_mapping", "aoi_composite_v1"}:
                    continue
                if str(payload.get("run_role") or "").strip().lower() == "child":
                    continue
                if str(payload.get("status") or "").strip().upper() not in {"COMPLETED", "SUCCEEDED", "SUCCESS"}:
                    continue
                if str(payload.get("run_id") or "").strip() != str(mapping_run_id).strip():
                    continue
                if str(payload.get("project_id") or "").strip() != str(project_id).strip():
                    continue
                if str(payload.get("recording_id") or "").strip() != str(recording_id).strip():
                    continue
                results.append((manifest_path, payload))
        except OSError:
            return results
        return results

    @staticmethod
    def _find_version(graph: MappingGraph, version_id: str) -> MappingVersion:
        version = next((item for item in graph.versions if item.version_id == version_id), None)
        if version is None:
            raise ValueError(f"mapping version '{version_id}' was not found")
        return version

    @staticmethod
    def _find_branch(graph: MappingGraph, branch_id: str) -> MappingBranch:
        branch = next((item for item in graph.branches if item.branch_id == branch_id), None)
        if branch is None:
            raise ValueError(f"mapping branch '{branch_id}' was not found")
        return branch

    def delete_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> None:
        """Delete one mapping version and its persisted artifacts.

        At least one version must be retained in the graph.
        """
        with self._store.graph_lock(project_id, recording_id):
            graph = self._store.load_graph(project_id, recording_id)
            target = next((v for v in graph.versions if v.version_id == version_id), None)
            if target is None:
                raise ValueError(f"Mapping version not found: {version_id}")

            if len(graph.versions) <= 1:
                raise ValueError(CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "At least one mapping version must be kept; they cannot all be deleted.")))

            remaining_versions = [v for v in graph.versions if v.version_id != version_id]

            # 0. Deleting the last version of a mapping run must also remove the
            # run's result bundle: ``list_versions`` re-creates a version zero
            # for any completed run still on disk, which made a deleted V0
            # reappear with a new id.  The bundle folders are first moved into
            # a trash folder in one rename each; if that fails (e.g. a file is
            # in use) nothing is changed and the error is reported.
            run_id = target.mapping_run_id
            run_is_orphaned = bool(run_id) and not any(
                v.mapping_run_id == run_id for v in remaining_versions
            )
            trashed: list[tuple[Path, Path]] = []
            if run_is_orphaned:
                trashed = self._trash_mapping_run_bundles(project_id, recording_id, run_id)

            # 1. Clean up artifact directory if version has an artifact_ref
            if target.artifact_ref:
                try:
                    artifact_dir = self._resolve_artifact_dir(
                        project_id, recording_id, target.artifact_ref
                    )
                    if artifact_dir.exists() and artifact_dir.is_dir():
                        shutil.rmtree(artifact_dir, ignore_errors=True)
                except Exception:
                    pass

            # 2. If no remaining versions reference this mapping_run_id, clean up the run files
            if run_is_orphaned:
                self._cleanup_mapping_run_artifacts(project_id, recording_id, run_id)

            # 3. Clean up published pointer if it points to this version
            if graph.published_version_id == version_id:
                graph.published_version_id = None
                try:
                    pointer_path = self._store.published_mapping_path(project_id, recording_id)
                    if pointer_path.exists():
                        pointer = self._store.load_published_mapping(project_id, recording_id)
                        if pointer and pointer.version_id == version_id:
                            pointer_path.unlink(missing_ok=True)
                except Exception:
                    pass

            # 4. Repoint children whose parent_version_id is the deleted version
            new_versions: list[MappingVersion] = []
            for v in remaining_versions:
                if v.parent_version_id == version_id:
                    if target.parent_version_id is not None:
                        new_versions.append(
                            v.model_copy(update={"parent_version_id": target.parent_version_id})
                        )
                    else:
                        new_versions.append(
                            v.model_copy(update={"parent_version_id": None, "version_number": 0})
                        )
                else:
                    new_versions.append(v)
            graph.versions = new_versions

            # 5. Repoint or remove branches
            new_branches: list[MappingBranch] = []
            for b in graph.branches:
                run_versions = [v for v in graph.versions if v.mapping_run_id == b.mapping_run_id]
                if not run_versions:
                    # Branch cannot exist without any versions in its mapping run
                    continue
                updates = {}
                if b.head_version_id == version_id:
                    updates["head_version_id"] = run_versions[-1].version_id
                if b.base_version_id == version_id:
                    updates["base_version_id"] = run_versions[0].version_id
                if updates:
                    new_branches.append(b.model_copy(update=updates))
                else:
                    new_branches.append(b)
            graph.branches = new_branches

            try:
                self._store.save_graph(project_id, recording_id, graph)
            except Exception:
                # Keep files and graph consistent: put the bundles back.
                self._restore_trashed_bundles(trashed)
                raise

            # The graph no longer references the run: drop the trashed bundles.
            for _original, trashed_dir in trashed:
                shutil.rmtree(trashed_dir, ignore_errors=True)

            # 6. Remove any leftover commit intents for this child
            try:
                commit_dir = (
                    self._filesystem_store.recording_path(project_id, recording_id)
                    / "derived"
                    / "aoi"
                    / "review"
                    / "commit_intents"
                )
                if commit_dir.is_dir():
                    for intent_file in commit_dir.glob("*.json"):
                        try:
                            data = json.loads(intent_file.read_text(encoding="utf-8"))
                            if data.get("child_id") == version_id:
                                intent_file.unlink(missing_ok=True)
                        except Exception:
                            pass
            except Exception:
                pass

    def _mapping_run_bundle_dirs(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[Path]:
        """Result folders that make one mapping run discoverable on disk.

        Covers the Composite parent bundle (``cmp_*``), a standalone V3 run
        (``v3_*``) and every V3/custom child run a removed Composite bundle
        lists in ``child_runs.json`` that no other Composite bundle uses.
        Only manifests whose run/project/recording identity matches are
        considered, whatever their status.
        """
        aoi_dir = self._filesystem_store.recording_path(project_id, recording_id) / "derived" / "aoi"
        if not aoi_dir.is_dir():
            return []
        roots = [aoi_dir]
        sources_root = aoi_dir / "sources"
        if sources_root.is_dir():
            roots.extend(path for path in sources_root.iterdir() if path.is_dir())

        def manifests(root: Path) -> list[tuple[Path, dict]]:
            found: list[tuple[Path, dict]] = []
            for pattern in (
                "cmp_*/run.json",
                "v3_*/run.json",
                "weighted_evidence_fusion/*/run.json",
            ):
                for manifest_path in root.glob(pattern):
                    try:
                        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                    except (OSError, ValueError, TypeError):
                        continue
                    if isinstance(payload, dict):
                        found.append((manifest_path.parent, payload))
            return found

        def child_run_ids(bundle_dir: Path) -> set[str]:
            try:
                payload = json.loads((bundle_dir / "child_runs.json").read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                return set()
            if not isinstance(payload, dict):
                return set()
            return {
                str(item.get("run_id") or "").strip()
                for item in payload.values()
                if isinstance(item, dict) and str(item.get("run_id") or "").strip()
            }

        selected: list[Path] = []
        for root in roots:
            entries = manifests(root)
            owned = [
                bundle_dir
                for bundle_dir, payload in entries
                if str(payload.get("run_id") or "").strip() == str(mapping_run_id).strip()
                and str(payload.get("run_role") or "").strip().lower() != "child"
                and str(payload.get("project_id") or "").strip() in {"", str(project_id).strip()}
                and str(payload.get("recording_id") or "").strip() in {"", str(recording_id).strip()}
            ]
            if not owned:
                continue
            removed_children: set[str] = set()
            for bundle_dir in owned:
                removed_children |= child_run_ids(bundle_dir)
            kept_children: set[str] = set()
            for bundle_dir, _payload in entries:
                if bundle_dir.name.startswith("cmp_") and bundle_dir not in owned:
                    kept_children |= child_run_ids(bundle_dir)
            children = removed_children - kept_children
            selected.extend(owned)
            selected.extend(
                bundle_dir
                for bundle_dir, payload in entries
                if bundle_dir not in owned
                and str(payload.get("run_id") or "").strip() in children
            )
        return list(dict.fromkeys(selected))

    def _trash_mapping_run_bundles(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[tuple[Path, Path]]:
        """Move a run's result folders into ``derived/aoi/_deleted_runs`` (one rename each).

        Returns ``(original, trashed)`` pairs.

        Raises ``ValueError`` (after moving back what was already moved) when
        a folder cannot be renamed, so a failed delete leaves both the graph
        and the files unchanged.
        """
        bundles = self._mapping_run_bundle_dirs(project_id, recording_id, mapping_run_id)
        if not bundles:
            return []
        trash_root = (
            self._filesystem_store.recording_path(project_id, recording_id)
            / "derived"
            / "aoi"
            / "_deleted_runs"
        )
        trash_root.mkdir(parents=True, exist_ok=True)
        moved: list[tuple[Path, Path]] = []
        for bundle in bundles:
            destination = trash_root / f"{bundle.name}.{new_ulid()}"
            try:
                os.replace(bundle, destination)
            except OSError as error:
                self._restore_trashed_bundles(moved)
                raise ValueError(
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Cannot delete the result files of mapping run {mapping_run_id} ({name}): {error}. Close programs that use these files and try again."), mapping_run_id=mapping_run_id, name=bundle.name, error=error)
                ) from error
            moved.append((bundle, destination))
        return moved

    @staticmethod
    def _restore_trashed_bundles(moved: list[tuple[Path, Path]]) -> None:
        """Best-effort undo of ``_trash_mapping_run_bundles``."""
        for original, trashed in reversed(moved):
            try:
                os.replace(trashed, original)
            except OSError:
                pass

    def _cleanup_mapping_run_artifacts(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> None:
        """Remove run-level manifests and output folders for an obsolete mapping run."""
        rec_dir = self._filesystem_store.recording_path(project_id, recording_id)
        aoi_dir = rec_dir / "derived" / "aoi"
        if not aoi_dir.is_dir():
            return
        (aoi_dir / "runs" / f"{mapping_run_id}.json").unlink(missing_ok=True)
        tracking_dir = aoi_dir / "tracking_runs" / mapping_run_id
        if tracking_dir.is_dir():
            shutil.rmtree(tracking_dir, ignore_errors=True)
        sources_root = aoi_dir / "sources"
        if sources_root.is_dir():
            for source_dir in sources_root.iterdir():
                if not source_dir.is_dir():
                    continue
                (source_dir / "runs" / f"{mapping_run_id}.json").unlink(missing_ok=True)
                for folder in (
                    "tracking_runs",
                    "fixation_attribution",
                    "fixation_attribution_runs",
                    "aoi_matching",
                ):
                    target_dir = source_dir / folder / mapping_run_id
                    if target_dir.is_dir():
                        shutil.rmtree(target_dir, ignore_errors=True)

