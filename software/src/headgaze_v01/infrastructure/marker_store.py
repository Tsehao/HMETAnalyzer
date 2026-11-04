"""Atomic storage for experiment marker revisions and project marker rules.

Layout (short paths, Windows path-budget friendly):

    <recording>/derived/mk/active.json          # reference source -> revision
    <recording>/derived/mk/r/<rev>/manifest.json
                                  markers.parquet   (fixed schema, 0 rows OK)
                                  diagnostics.json
                                  raw/<file>        (backfilled original)

    <project>/derived/e2/m/active.json          # design -> rule revision
    <project>/derived/e2/m/r/<rev>/rules.json

Missing ``derived/mk`` is a virtual ABSENT state: plain reads never create
directories or write to disk.  Every write uses a staging directory followed
by an atomic rename, then updates the source-scoped active pointer last.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from threading import RLock

import pyarrow as pa
import pyarrow.parquet as pq

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.marker_models import (
    MarkerDiagnostic,
    MarkerRevision,
    MarkerRuleSetRevision,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.domain.marker_schema import empty_marker_table, marker_table_schema
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget


class MarkerStore:
    """Persist marker revisions; never touch raw source directories."""

    _write_lock = RLock()

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._filesystem_store = filesystem_store

    # ------------------------------------------------------------------
    # Paths
    # ------------------------------------------------------------------
    def marker_root(self, project_id: str, recording_id: str) -> Path:
        return self._filesystem_store.recording_path(project_id, recording_id) / "derived" / "mk"

    def _revisions_root(self, project_id: str, recording_id: str) -> Path:
        return self.marker_root(project_id, recording_id) / "r"

    def _active_path(self, project_id: str, recording_id: str) -> Path:
        return self.marker_root(project_id, recording_id) / "active.json"

    def _rules_root(self, project_id: str) -> Path:
        return self._filesystem_store.project_path(project_id) / "derived" / "e2" / "m"

    def _rules_active_path(self, project_id: str) -> Path:
        return self._rules_root(project_id) / "active.json"

    # ------------------------------------------------------------------
    # JSON helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _read_json(path: Path) -> dict[str, object] | list[object] | None:
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Marker JSON is unreadable: {error}") from error
        if not isinstance(value, (dict, list)):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, "Marker JSON root must be an object or array")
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

    # ------------------------------------------------------------------
    # Marker revisions
    # ------------------------------------------------------------------
    def load_active_revision_id(self, project_id: str, recording_id: str, analysis_source_id: str) -> str | None:
        payload = self._read_json(self._active_path(project_id, recording_id))
        if not isinstance(payload, dict):
            return None
        by_source = payload.get("by_source")
        if isinstance(by_source, dict) and analysis_source_id in by_source:
            return str(by_source[analysis_source_id])
        return None

    def load_revision(
        self,
        project_id: str,
        recording_id: str,
        revision_id: str,
        analysis_source_id: str,
    ) -> MarkerRevision:
        if not revision_id or Path(revision_id).name != revision_id:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "Marker revision ID is not a safe path component")
        revision_dir = self._revisions_root(project_id, recording_id) / revision_id
        manifest_path = revision_dir / "manifest.json"
        table_path = revision_dir / "markers.parquet"
        if not manifest_path.exists() or not table_path.exists():
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker revision {revision_id} was not found")
        payload = self._read_json(manifest_path)
        if not isinstance(payload, dict):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, "Marker manifest must be a JSON object")
        try:
            rows = pq.read_table(table_path).to_pylist()
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Marker table is unreadable: {error}") from error
        diagnostics_payload = self._read_json(revision_dir / "diagnostics.json")
        diagnostics = tuple(
            MarkerDiagnostic.model_validate(item)
            for item in (diagnostics_payload if isinstance(diagnostics_payload, list) else ())
        )
        try:
            return MarkerRevision.model_validate({
                **payload,
                "markers": rows,
                "diagnostics": [item.model_dump(mode="json") for item in diagnostics],
            })
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Marker revision is invalid: {error}") from error

    def load_active_revision(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> MarkerRevision | None:
        revision_id = self.load_active_revision_id(project_id, recording_id, analysis_source_id)
        if not revision_id:
            return None
        return self.load_revision(project_id, recording_id, revision_id, analysis_source_id)

    def commit_revision(
        self,
        revision: MarkerRevision,
        *,
        raw_file: tuple[str, bytes] | None = None,
    ) -> MarkerRevision:
        """Publish one immutable marker revision; pointer update comes last."""

        with self._write_lock:
            revision_id = revision.marker_revision_id or f"mk_{new_ulid()[:12]}"
            parent = revision.parent_revision_id
            active_id = self.load_active_revision_id(
                revision.project_id,
                revision.recording_id,
                revision.reference_analysis_source_id,
            )
            if active_id != parent:
                raise HeadGazeError(
                    ErrorCode.MARKER_REVISION_CONFLICT,
                    "A newer marker revision exists. Reload before saving.",
                    recoverable=True,
                )
            if parent:
                self.load_revision(
                    revision.project_id,
                    revision.recording_id,
                    parent,
                    revision.reference_analysis_source_id,
                )
            target = self._revisions_root(revision.project_id, revision.recording_id) / revision_id
            staging = target.parent / f".stg_{new_ulid()[:12]}"
            ensure_path_budget(
                (staging, staging / "manifest.json", staging / "markers.parquet", staging / "diagnostics.json", target),
                operation="commit marker revision",
            )
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=False)
            try:
                committed = revision.model_copy(update={"marker_revision_id": revision_id})
                self._write_revision_tree(staging, committed, raw_file=raw_file)
                staging.replace(target)
                self._write_active_pointer(
                    revision.project_id,
                    revision.recording_id,
                    revision_id,
                    revision.reference_analysis_source_id,
                )
            except HeadGazeError:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise
            except Exception as error:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise HeadGazeError(
                    ErrorCode.INTERNAL_ERROR,
                    f"Failed to commit marker revision: {error}",
                    recoverable=True,
                ) from error
            return self.load_revision(
                revision.project_id,
                revision.recording_id,
                revision_id,
                revision.reference_analysis_source_id,
            )

    @staticmethod
    def _write_revision_tree(
        target_dir: Path,
        revision: MarkerRevision,
        *,
        raw_file: tuple[str, bytes] | None = None,
    ) -> None:
        """Write manifest/table/diagnostics into ``target_dir`` (staging or final).

        The import path reuses this writer directly so the marker revision is
        created inside the recording staging package and published together
        with the rest of the recording.
        """

        ensure_path_budget(
            (target_dir, target_dir / "manifest.json", target_dir / "markers.parquet", target_dir / "diagnostics.json"),
            operation="write marker revision",
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        table = (
            pa.Table.from_pylist(
                [marker.model_dump(mode="json") for marker in revision.markers],
                schema=pa.schema(list(marker_table_schema().values())),
            )
            if revision.markers
            else empty_marker_table()
        )
        pq.write_table(table, target_dir / "markers.parquet")
        (target_dir / "diagnostics.json").write_text(
            json.dumps([item.model_dump(mode="json") for item in revision.diagnostics], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        manifest_payload = revision.model_dump(mode="json", exclude={"markers", "diagnostics"})
        (target_dir / "manifest.json").write_text(
            json.dumps(manifest_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if raw_file is not None:
            name, payload = raw_file
            raw_dir = target_dir / "raw"
            ensure_path_budget((raw_dir, raw_dir / Path(name).name), operation="store raw marker file")
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / Path(name).name).write_bytes(payload)

    def _write_active_pointer(
        self,
        project_id: str,
        recording_id: str,
        revision_id: str,
        analysis_source_id: str,
    ) -> None:
        path = self._active_path(project_id, recording_id)
        existing = self._read_json(path)
        payload = dict(existing) if isinstance(existing, dict) else {"schema_version": 1}
        by_source = payload.get("by_source")
        by_source = dict(by_source) if isinstance(by_source, dict) else {}
        by_source[analysis_source_id] = revision_id
        payload["by_source"] = by_source
        self._write_json_atomic(path, payload, operation="publish marker active pointer")

    # ------------------------------------------------------------------
    # Project-level rule revisions
    # ------------------------------------------------------------------
    def load_active_rule_revision_id(self, project_id: str, design_revision_id: str) -> str | None:
        payload = self._read_json(self._rules_active_path(project_id))
        if not isinstance(payload, dict):
            return None
        by_design = payload.get("by_design")
        if isinstance(by_design, dict) and design_revision_id in by_design:
            return str(by_design[design_revision_id])
        return None

    def load_rule_revision(self, project_id: str, rule_revision_id: str) -> MarkerRuleSetRevision:
        if not rule_revision_id or Path(rule_revision_id).name != rule_revision_id:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, "Marker rule revision ID is not a safe path component")
        path = self._rules_root(project_id) / "r" / rule_revision_id / "rules.json"
        payload = self._read_json(path)
        if not isinstance(payload, dict):
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker rule revision {rule_revision_id} was not found")
        try:
            return MarkerRuleSetRevision.model_validate(payload)
        except Exception as error:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_READABLE, f"Marker rule revision is invalid: {error}") from error

    def load_active_rule_revision(self, project_id: str, design_revision_id: str) -> MarkerRuleSetRevision | None:
        rule_revision_id = self.load_active_rule_revision_id(project_id, design_revision_id)
        if not rule_revision_id:
            return None
        return self.load_rule_revision(project_id, rule_revision_id)

    def commit_rule_revision(self, rule_set: MarkerRuleSetRevision) -> MarkerRuleSetRevision:
        with self._write_lock:
            rule_revision_id = rule_set.rule_revision_id or f"mr_{new_ulid()[:12]}"
            parent = rule_set.parent_revision_id
            active_id = self.load_active_rule_revision_id(rule_set.project_id, rule_set.design_revision_id)
            if active_id != parent:
                raise HeadGazeError(
                    ErrorCode.MARKER_REVISION_CONFLICT,
                    "A newer marker rule revision exists. Reload before saving.",
                    recoverable=True,
                )
            if parent:
                self.load_rule_revision(rule_set.project_id, parent)
            target = self._rules_root(rule_set.project_id) / "r" / rule_revision_id
            staging = target.parent / f".stg_{new_ulid()[:12]}"
            ensure_path_budget((staging, staging / "rules.json", target), operation="commit marker rule revision")
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=False)
            try:
                committed = rule_set.model_copy(update={"rule_revision_id": rule_revision_id})
                (staging / "rules.json").write_text(committed.model_dump_json(indent=2), encoding="utf-8")
                staging.replace(target)
                path = self._rules_active_path(rule_set.project_id)
                existing = self._read_json(path)
                payload = dict(existing) if isinstance(existing, dict) else {"schema_version": 1}
                by_design = payload.get("by_design")
                by_design = dict(by_design) if isinstance(by_design, dict) else {}
                by_design[rule_set.design_revision_id] = rule_revision_id
                payload["by_design"] = by_design
                self._write_json_atomic(path, payload, operation="publish marker rule active pointer")
            except HeadGazeError:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise
            except Exception as error:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise HeadGazeError(
                    ErrorCode.INTERNAL_ERROR,
                    f"Failed to commit marker rule revision: {error}",
                    recoverable=True,
                ) from error
            return self.load_rule_revision(rule_set.project_id, rule_revision_id)

    # ------------------------------------------------------------------
    # Import-staging helper
    # ------------------------------------------------------------------
    def write_revision_into_staging(
        self,
        staging_recording_dir: Path,
        revision: MarkerRevision,
        *,
        raw_file: tuple[str, bytes] | None = None,
    ) -> None:
        """Write a marker revision inside a recording staging package.

        The staging directory becomes the recording directory on
        ``commit_as_ready``, so the revision is published atomically with the
        recording.  A missing/invalid marker never blocks the import: callers
        decide availability (ABSENT/EMPTY/INVALID are all legal states).
        """

        target_dir = staging_recording_dir / "derived" / "mk" / "r" / revision.marker_revision_id
        self._write_revision_tree(target_dir, revision, raw_file=raw_file)


