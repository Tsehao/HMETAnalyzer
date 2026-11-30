"""Shared path, artifact, model and hashing helpers for ReviewRevisionService.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping
import pyarrow.parquet as pq
from headgaze_v01.application.aoi.models import MappingVersion, ReviewBatch, ReviewSourceSnapshot
from headgaze_v01.domain.manifests import RecordingManifest
from headgaze_v01.application.aoi.review_revision_parts._shared import (
    _FILE_SHA256_CACHE,
    _FILE_SHA256_LOCK,
    _MAX_FILE_SHA256_ENTRIES,
)
from headgaze_v01.application.aoi.review_revision_parts._types import ReviewRevisionValidationError


class CommonHelpersMixin:
    """Shared path, artifact, model and hashing helpers for ReviewRevisionService."""

    # ------------------------------------------------------------------
    # Filesystem helpers
    # ------------------------------------------------------------------
    def _recording_dir(self, project_id: str, recording_id: str) -> Path:
        return self._store.recording_path(project_id, recording_id)

    def _artifact_file(
        self,
        source: ReviewSourceSnapshot,
        version: MappingVersion,
        filename: str,
    ) -> Path:
        return self._mapping_versions.artifact_file(
            source.project_id,
            source.recording_id,
            version.version_id,
            filename,
        )

    def _read_models(self, path: Path, model_cls):
        if not path.is_file():
            return []
        try:
            return [model_cls.model_validate(row) for row in pq.read_table(path).to_pylist()]
        except Exception as error:
            raise ReviewRevisionValidationError(f"mapping artifact is unreadable: {path}") from error

    def _find_batch(self, project_id: str, recording_id: str, batch_id: str) -> ReviewBatch:
        batch = self._version_store.get_review_batch(project_id, recording_id, batch_id)
        if batch is None:
            raise ReviewRevisionValidationError(f"review batch '{batch_id}' was not found")
        return batch

    @staticmethod
    def _review_commit_idempotency_key(batch: ReviewBatch, recording_id: str) -> str:
        """Return the same per-recording key used by ``execute_batch``."""
        return (
            f"{batch.idempotency_key}:{recording_id}"
            if batch.idempotency_key
            else f"review-batch:{batch.batch_id}:{recording_id}"
        )

    def _recording_ids_for_project(self, project_id: str) -> tuple[str, ...]:
        project_dir = self._store.project_path(project_id)
        recordings_dir = project_dir / "recordings"
        if not recordings_dir.is_dir():
            return ()
        recording_ids: list[str] = []
        for path in sorted(recordings_dir.iterdir()):
            if not path.is_dir() or not (path / "manifest.json").is_file():
                continue
            try:
                manifest = self._store.read_json_model(path / "manifest.json", RecordingManifest)
            except Exception:
                continue
            if manifest.project_id == project_id and manifest.recording_id == path.name:
                recording_ids.append(path.name)
        return tuple(recording_ids)

    @staticmethod
    def _int_field(row: Mapping[str, str], field: str, *, default: int) -> int:
        value = str(row.get(field, "")).strip()
        if not value:
            return default
        try:
            return int(float(value))
        except ValueError as error:
            raise ReviewRevisionValidationError(f"mapping artifact field '{field}' is not an integer") from error

    @staticmethod
    def _optional_int(value: object) -> int | None:
        try:
            return int(float(str(value))) if str(value).strip() else None
        except ValueError:
            return None

    @staticmethod
    def _optional_float(value: object) -> float | None:
        try:
            return float(str(value)) if str(value).strip() else None
        except ValueError:
            return None

    @staticmethod
    def _confidence_class(value: object) -> str | None:
        """Return V3's confidence category, or None when no category exists.

        The category is authoritative evidence and must never be derived from
        a match score; unknown or missing values stay "no confidence data".
        """
        text = str(value or "").strip().upper()
        return text if text in {"HIGH", "MEDIUM", "LOW"} else None

    @staticmethod
    def _canonical_hash(payload: object) -> str:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        cache_key: tuple[str, int, int] | None = None
        try:
            resolved = Path(path).resolve()
            stat = resolved.stat()
            cache_key = (str(resolved), int(stat.st_mtime_ns), int(stat.st_size))
        except OSError:
            cache_key = None

        if cache_key is not None:
            with _FILE_SHA256_LOCK:
                cached = _FILE_SHA256_CACHE.get(cache_key)
                if cached is not None:
                    return cached

        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        result = digest.hexdigest()

        if cache_key is not None:
            with _FILE_SHA256_LOCK:
                if len(_FILE_SHA256_CACHE) >= _MAX_FILE_SHA256_ENTRIES:
                    _FILE_SHA256_CACHE.pop(next(iter(_FILE_SHA256_CACHE)))
                _FILE_SHA256_CACHE[cache_key] = result
        return result

    @staticmethod
    def _now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()
