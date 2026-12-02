"""Atomic storage for project Epoch V2 designs and recording section revisions."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
import shutil
from threading import RLock
from headgaze_v01.domain.ids import new_ulid

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.epoch_models import (
    EpochCondition,
    EpochFactor,
    EpochSection,
    EpochSectionRevision,
    ProjectEpochDesign,
)
from headgaze_v01.application.geofence_models import ProjectGeofenceSet
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget
from headgaze_v01.infrastructure.sync_source_lineage import (
    FullSourceLineage,
    read_full_source_lineage,
)


class EpochStore:
    """Persist structured Epoch V2 designs and section revisions."""

    _v2_write_lock = RLock()

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._filesystem_store = filesystem_store

    # ------------------------------------------------------------------
    # Epoch V2 storage. Every write uses a staging directory followed by an
    # atomic rename and then updates a source-scoped active pointer.
    # ------------------------------------------------------------------
    def _v2_project_dir(self, project_id: str) -> Path:
        # V2 intentionally uses a short namespace.  The portable Windows
        # budget is checked against the full workspace path; repeating
        # ``derived/epochs/v2`` here would make otherwise valid projects fail
        # near the 240 UTF-16 boundary.
        directory = self._filesystem_store.project_path(project_id) / "derived" / "e2"
        ensure_path_budget((directory,), operation="create Epoch V2 project directory")
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _v2_recording_dir(self, project_id: str, recording_id: str) -> Path:
        directory = self._filesystem_store.recording_path(project_id, recording_id) / "derived" / "e2"
        ensure_path_budget((directory,), operation="create Epoch V2 recording directory")
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _v2_design_dir(self, project_id: str, design_revision_id: str) -> Path:
        if Path(design_revision_id).name != design_revision_id or design_revision_id in {".", ".."}:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, "Epoch design revision ID is not a safe path component")
        directory = self._v2_project_dir(project_id) / "d" / design_revision_id
        ensure_path_budget((directory, directory / "design.json", directory / "conditions.json"), operation="access Epoch V2 design")
        return directory

    def _v2_revisions_dir(self, project_id: str, recording_id: str) -> Path:
        directory = self._v2_recording_dir(project_id, recording_id) / "r"
        ensure_path_budget((directory,), operation="create Epoch V2 revisions directory")
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _v2_project_active_path(self, project_id: str) -> Path:
        return self._v2_project_dir(project_id) / "active.json"

    def _v2_geofence_set_path(self, project_id: str) -> Path:
        return self._v2_project_dir(project_id) / "geofences.json"

    def load_geofence_set(self, project_id: str) -> ProjectGeofenceSet | None:
        path = self._v2_geofence_set_path(project_id)
        payload = self._read_json(path)
        if payload is None:
            return None
        if not isinstance(payload, dict):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, "Epoch geofence set JSON must be an object")
        try:
            return ProjectGeofenceSet.model_validate(payload)
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Epoch geofence set is invalid: {error}") from error

    def save_geofence_set(self, geofence_set: ProjectGeofenceSet) -> ProjectGeofenceSet:
        with self._v2_write_lock:
            path = self._v2_geofence_set_path(geofence_set.project_id)
            self._write_json_atomic(
                path,
                geofence_set.model_dump(mode="json"),
                operation="save project Epoch geofence set",
            )
            return geofence_set

    def _v2_recording_active_path(self, project_id: str, recording_id: str) -> Path:
        return self._v2_recording_dir(project_id, recording_id) / "active.json"

    def _v2_review_state_path(self, project_id: str, recording_id: str) -> Path:
        return self._v2_recording_dir(project_id, recording_id) / "review_state.json"

    def load_review_state(self, project_id: str, recording_id: str) -> dict[str, Any]:
        payload = self._read_json(self._v2_review_state_path(project_id, recording_id))
        return dict(payload) if isinstance(payload, dict) else {}

    def save_review_state(self, project_id: str, recording_id: str, state: dict[str, Any]) -> None:
        with self._v2_write_lock:
            self._write_json_atomic(
                self._v2_review_state_path(project_id, recording_id),
                dict(state or {}),
                operation="save Epoch V2 review state",
            )

    @staticmethod
    def _read_json(path: Path) -> dict[str, object] | list[object] | None:
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Epoch V2 JSON is unreadable: {error}") from error
        if not isinstance(value, (dict, list)):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, "Epoch V2 JSON root must be an object or array")
        return value

    @staticmethod
    def _write_json_atomic(path: Path, payload: object, *, operation: str) -> None:
        ensure_path_budget((path, path.parent / ".tmp_12345678.tmp.json"), operation=operation)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = create_sibling_temp_path(path, operation=operation)
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def load_design(self, project_id: str, design_revision_id: str | None = None) -> ProjectEpochDesign | None:
        active_path = self._v2_project_active_path(project_id)
        revision_id = design_revision_id
        if revision_id is None:
            payload = self._read_json(active_path)
            revision_id = str(payload.get("design_revision_id")) if isinstance(payload, dict) and payload.get("design_revision_id") else None
        if not revision_id:
            return None
        path = self._v2_design_dir(project_id, revision_id) / "design.json"
        payload = self._read_json(path)
        if not isinstance(payload, dict):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Epoch V2 design {revision_id} was not found")
        try:
            return ProjectEpochDesign.model_validate(payload)
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Epoch V2 design is invalid: {error}") from error

    def commit_design(
        self,
        project_id: str,
        factors: tuple[EpochFactor, ...],
        expected_design_revision_id: str | None = None,
        parent_revision_id: str | None = None,
    ) -> ProjectEpochDesign:
        with self._v2_write_lock:
            current = self.load_design(project_id)
            current_id = current.design_revision_id if current else None
            if expected_design_revision_id is not None and expected_design_revision_id != current_id:
                raise HeadGazeError(
                    ErrorCode.EPOCH_DESIGN_REVISION_CONFLICT,
                    "A newer Epoch design exists. Reload before saving.",
                    recoverable=True,
                )
            design = ProjectEpochDesign(
                project_id=project_id,
                design_revision_id=f"ed_{new_ulid()[:12]}",
                parent_revision_id=parent_revision_id or current_id,
                factors=factors,
            )
            design_dir = self._v2_design_dir(project_id, design.design_revision_id)
            staging = design_dir.parent / f".stg_{new_ulid()[:12]}"
            ensure_path_budget((staging, staging / "design.json", staging / "conditions.json"), operation="commit Epoch V2 design")
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=False)
            try:
                (staging / "design.json").write_text(design.model_dump_json(indent=2), encoding="utf-8")
                (staging / "conditions.json").write_text("[]", encoding="utf-8")
                staging.replace(design_dir)
                self._write_json_atomic(
                    self._v2_project_active_path(project_id),
                    {"schema_version": 2, "design_revision_id": design.design_revision_id},
                    operation="publish Epoch V2 design pointer",
                )
            except Exception as error:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise HeadGazeError(ErrorCode.INTERNAL_ERROR, f"Failed to commit Epoch V2 design: {error}", recoverable=True) from error
            return design

    def update_design(
        self,
        project_id: str,
        update: Callable[[ProjectEpochDesign | None], tuple[EpochFactor, ...]],
    ) -> ProjectEpochDesign:
        """Edit the current design in place, or create the first one.

        Only for changes that keep every ID and name in use valid: the revision
        ID and the condition catalog stay the same.
        """
        with self._v2_write_lock:
            current = self.load_design(project_id)
            factors = update(current)
            if current is None:
                return self.commit_design(project_id, factors)
            # Validate again: ``model_copy`` would skip the unique-name checks.
            design = ProjectEpochDesign.model_validate(
                {**current.model_dump(), "factors": [item.model_dump() for item in factors]}
            )
            self._write_json_atomic(
                self._v2_design_dir(project_id, design.design_revision_id) / "design.json",
                design.model_dump(mode="json"),
                operation="edit Epoch V2 design",
            )
            return design

    def load_active_section_revisions(self, project_id: str) -> Iterator[EpochSectionRevision]:
        """Read the current revision of every recording and source, without creating folders."""
        recordings = self._filesystem_store.recordings_dir(project_id)
        if not recordings.is_dir():
            return
        for recording in sorted(recordings.iterdir()):
            active = recording / "derived" / "e2" / "active.json"
            if recording.name.startswith(".") or not active.is_file():
                continue
            payload = self._read_json(active)
            by_source = payload.get("by_source") if isinstance(payload, dict) else None
            if not isinstance(by_source, dict):
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"The saved Epoch pointer of recording {recording.name} is unreadable",
                )
            for revision_id in sorted({str(value) for value in by_source.values() if value}):
                yield self.load_section_revision(project_id, recording.name, revision_id)

    def load_conditions(self, project_id: str, design_revision_id: str) -> tuple[EpochCondition, ...]:
        path = self._v2_design_dir(project_id, design_revision_id) / "conditions.json"
        payload = self._read_json(path)
        if payload is None:
            return ()
        if not isinstance(payload, list):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, "Epoch V2 conditions must be a JSON array")
        try:
            return tuple(EpochCondition.model_validate(item) for item in payload)
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Epoch V2 conditions are invalid: {error}") from error

    def resolve_or_create_condition(self, condition: EpochCondition) -> EpochCondition:
        with self._v2_write_lock:
            existing = self.load_conditions(condition.project_id, condition.design_revision_id)
            key = condition.normalized_key()
            for item in existing:
                if item.normalized_key() == key:
                    return item
            condition = condition.model_copy(update={"condition_id": condition.condition_id or f"ec_{new_ulid()[:12]}"})
            path = self._v2_design_dir(condition.project_id, condition.design_revision_id) / "conditions.json"
            self._write_json_atomic(
                path,
                [item.model_dump(mode="json") for item in (*existing, condition)],
                operation="save Epoch V2 condition catalog",
            )
            return condition

    def _full_source_lineage(
        self, project_id: str, recording_id: str, analysis_source_id: str
    ) -> FullSourceLineage | None:
        return read_full_source_lineage(
            self._filesystem_store.recording_path(project_id, recording_id),
            project_id,
            recording_id,
            analysis_source_id,
        )

    def _load_v2_active_revision_id(self, project_id: str, recording_id: str, analysis_source_id: str) -> str | None:
        payload = self._read_json(self._v2_recording_active_path(project_id, recording_id))
        if not isinstance(payload, dict):
            return None
        by_source = payload.get("by_source")
        if not isinstance(by_source, dict):
            return None
        if analysis_source_id in by_source:
            return str(by_source[analysis_source_id])
        # A full source without its own Epochs uses the ones saved on the
        # transfer source of the same Sync run.  Nothing is written here: the
        # first change made on the full source commits its own revision.
        lineage = self._full_source_lineage(project_id, recording_id, analysis_source_id)
        shared_id = str(by_source.get(lineage.transfer_source_id) or "") if lineage else ""
        if not shared_id or Path(shared_id).name != shared_id:
            return None
        manifest = self._read_json(
            self._v2_revisions_dir(project_id, recording_id) / shared_id / "manifest.json"
        )
        return shared_id if lineage.matches_epoch(manifest) else None

    def _write_v2_active_revision(self, project_id: str, recording_id: str, revision_id: str, analysis_source_id: str) -> None:
        path = self._v2_recording_active_path(project_id, recording_id)
        existing = self._read_json(path)
        payload = dict(existing) if isinstance(existing, dict) else {"schema_version": 2}
        by_source = payload.get("by_source")
        by_source = dict(by_source) if isinstance(by_source, dict) else {}
        by_source[analysis_source_id] = revision_id
        payload["by_source"] = by_source
        self._write_json_atomic(path, payload, operation="publish Epoch V2 active revision pointer")

    @staticmethod
    def _section_schema() -> dict[str, pa.Field]:
        return {
            "project_id": pa.field("project_id", pa.string()),
            "recording_id": pa.field("recording_id", pa.string()),
            "section_id": pa.field("section_id", pa.string()),
            "condition_id": pa.field("condition_id", pa.string()),
            "design_revision_id": pa.field("design_revision_id", pa.string()),
            "analysis_source_id": pa.field("analysis_source_id", pa.string()),
            "analysis_source_kind": pa.field("analysis_source_kind", pa.string()),
            "video_sha256": pa.field("video_sha256", pa.string()),
            "event_projection_id": pa.field("event_projection_id", pa.string()),
            "start_frame_idx": pa.field("start_frame_idx", pa.int64()),
            "end_frame_idx": pa.field("end_frame_idx", pa.int64()),
            "frame_index_base": pa.field("frame_index_base", pa.int64()),
            "frame_end_inclusive": pa.field("frame_end_inclusive", pa.bool_()),
            "start_time_us": pa.field("start_time_us", pa.int64()),
            "end_time_exclusive_us": pa.field("end_time_exclusive_us", pa.int64()),
            "time_domain": pa.field("time_domain", pa.string()),
            "time_quality": pa.field("time_quality", pa.string()),
            "time_index_id": pa.field("time_index_id", pa.string()),
            "epoch_revision_id": pa.field("epoch_revision_id", pa.string()),
            "created_at_utc": pa.field("created_at_utc", pa.string()),
            "supersedes_section_id": pa.field("supersedes_section_id", pa.string()),
            "note": pa.field("note", pa.string()),
        }

    _SIDECAR_FILES: tuple[str, ...] = ("generation.json", "section_origins.json")

    def commit_section_revision(
        self,
        revision: EpochSectionRevision,
        sidecars: dict[str, str] | None = None,
    ) -> EpochSectionRevision:
        """Publish one revision; optional provenance sidecars ride along.

        ``sidecars`` maps file names (``generation.json`` /
        ``section_origins.json``) to JSON text.  Their checksums are recorded
        on the manifest, and child revisions inherit them via the service so
        marker provenance survives manual edits, delete, finalize and reopen.
        """

        with self._v2_write_lock:
            revision_id = revision.epoch_revision_id or f"er_{new_ulid()[:12]}"
            parent = revision.parent_revision_id
            active_id = self._load_v2_active_revision_id(
                revision.project_id,
                revision.recording_id,
                revision.analysis_source_id,
            )
            # Re-check the source-scoped head while holding the write lock.
            # The service performs the same optimistic check before doing
            # validation, but this second check closes the race between that
            # read and the atomic directory/pointer publish.
            if active_id != parent:
                raise HeadGazeError(
                    ErrorCode.EPOCH_REVISION_CONFLICT,
                    "A newer Epoch V2 revision exists. Reload before saving.",
                    recoverable=True,
                )
            if parent:
                self.load_section_revision(revision.project_id, revision.recording_id, parent)
            target = self._v2_revisions_dir(revision.project_id, revision.recording_id) / revision_id
            staging = target.parent / f".stg_{new_ulid()[:12]}"
            ensure_path_budget(
                (staging, staging / "manifest.json", staging / "sections.parquet", staging / "conditions.json", staging / "design.json", target),
                operation="commit Epoch V2 section revision",
            )
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=False)
            committed_sections = tuple(
                section.model_copy(update={"epoch_revision_id": revision_id}) for section in revision.sections
            )
            committed = revision.model_copy(update={"epoch_revision_id": revision_id, "sections": committed_sections})
            normalized_sidecars = {
                name: text for name, text in dict(sidecars or {}).items()
                if name in self._SIDECAR_FILES and text
            }
            if normalized_sidecars:
                import hashlib

                checksum_updates: dict[str, str] = {}
                for name in self._SIDECAR_FILES:
                    text = normalized_sidecars.get(name)
                    if text is None:
                        continue
                    key = "generation_sha256" if name == "generation.json" else "section_origins_sha256"
                    checksum_updates[key] = hashlib.sha256(text.encode("utf-8")).hexdigest()
                committed = committed.model_copy(update=checksum_updates)
            try:
                (staging / "manifest.json").write_text(committed.model_dump_json(indent=2, exclude={"sections", "conditions", "design"}), encoding="utf-8")
                table = pa.Table.from_pylist([section.model_dump(mode="json") for section in committed_sections])
                if not committed_sections:
                    table = pa.table({name: pa.array([], type=field.type) for name, field in self._section_schema().items()})
                pq.write_table(table, staging / "sections.parquet")
                (staging / "conditions.json").write_text(json.dumps([item.model_dump(mode="json") for item in committed.conditions], ensure_ascii=False, indent=2), encoding="utf-8")
                (staging / "design.json").write_text(committed.design.model_dump_json(indent=2), encoding="utf-8")
                for name, text in normalized_sidecars.items():
                    (staging / name).write_text(text, encoding="utf-8")
                staging.replace(target)
                self._write_v2_active_revision(committed.project_id, committed.recording_id, revision_id, committed.analysis_source_id)
            except Exception as error:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise HeadGazeError(ErrorCode.INTERNAL_ERROR, f"Failed to commit Epoch V2 section revision: {error}", recoverable=True) from error
            return committed

    def load_generation_sidecars(
        self,
        project_id: str,
        recording_id: str,
        revision_id: str,
    ) -> dict[str, str]:
        """Return marker-generation sidecar JSON text for one revision."""

        if not revision_id or Path(revision_id).name != revision_id:
            return {}
        revision_dir = self._v2_revisions_dir(project_id, recording_id) / revision_id
        sidecars: dict[str, str] = {}
        for name in self._SIDECAR_FILES:
            path = revision_dir / name
            if path.is_file():
                try:
                    sidecars[name] = path.read_text(encoding="utf-8")
                except OSError:
                    continue
        return sidecars

    def load_section_revision(self, project_id: str, recording_id: str, revision_id: str | None = None, analysis_source_id: str = "original_scene") -> EpochSectionRevision:
        if revision_id is None:
            revision_id = self._load_v2_active_revision_id(project_id, recording_id, analysis_source_id)
        if not revision_id or Path(revision_id).name != revision_id:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Epoch V2 revision was not found for recording {recording_id}")
        revision_dir = self._v2_revisions_dir(project_id, recording_id) / revision_id
        manifest_path = revision_dir / "manifest.json"
        sections_path = revision_dir / "sections.parquet"
        design_path = revision_dir / "design.json"
        conditions_path = revision_dir / "conditions.json"
        if not all(path.exists() for path in (manifest_path, sections_path, design_path, conditions_path)):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Epoch V2 revision {revision_id} is incomplete")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            design = ProjectEpochDesign.model_validate_json(design_path.read_text(encoding="utf-8"))
            conditions_payload = json.loads(conditions_path.read_text(encoding="utf-8"))
            conditions = tuple(EpochCondition.model_validate(item) for item in conditions_payload)
            sections = tuple(EpochSection.model_validate(row) for row in pq.read_table(sections_path).to_pylist())
            revision = EpochSectionRevision.model_validate({**manifest, "design": design.model_dump(mode="json"), "conditions": [item.model_dump(mode="json") for item in conditions], "sections": [item.model_dump(mode="json") for item in sections]})
        except HeadGazeError:
            raise
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Epoch V2 revision {revision_id} is unreadable: {error}") from error
        if revision.analysis_source_id == analysis_source_id:
            return revision
        lineage = self._full_source_lineage(project_id, recording_id, analysis_source_id)
        if lineage is None or not lineage.matches_epoch(manifest):
            # The caller reports a revision of another source as a mismatch.
            return revision
        return revision.model_copy(update={
            "analysis_source_id": lineage.source_id,
            "sections": tuple(
                section.model_copy(update={
                    "analysis_source_id": lineage.source_id,
                    "event_projection_id": (
                        lineage.event_projection_id if section.event_projection_id else None
                    ),
                })
                for section in revision.sections
            ),
        })
