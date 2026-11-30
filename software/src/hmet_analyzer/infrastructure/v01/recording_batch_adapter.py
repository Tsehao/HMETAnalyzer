"""V01 file-based persistence adapter for RecordingBatchPort."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from hmet_analyzer.application.dto.recording_batch import (
    RecordingBatchItemResultView,
    RecordingBatchItemStatus,
    RecordingBatchJobKind,
    RecordingBatchStatus,
    RecordingBatchSummary,
)
from hmet_analyzer.application.errors import UserError
from PySide6.QtCore import QCoreApplication


def ensure_safe_child_path(base_dir: Path, child_segment: str, *, label: str) -> Path:
    """Resolve *child_segment* inside *base_dir* and reject path traversal."""
    clean = str(child_segment or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise UserError(
            "INVALID_PATH_SEGMENT",
            QCoreApplication.translate("V01RecordingBatchAdapter", "Invalid path identifier"),
            QCoreApplication.translate("V01RecordingBatchAdapter", "Invalid {label}: {child_segment!r}").format(label=label, child_segment=child_segment),
            False,
        )
    resolved_base = base_dir.resolve()
    resolved_target = (resolved_base / clean).resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise UserError(
            "INVALID_PATH_SEGMENT",
            QCoreApplication.translate("V01RecordingBatchAdapter", "Invalid path identifier"),
            QCoreApplication.translate("V01RecordingBatchAdapter", "{label} is out of bounds: {child_segment!r}").format(label=label, child_segment=child_segment),
            False,
        ) from exc
    return resolved_target


class V01RecordingBatchAdapter:
    """Persists :class:`RecordingBatchSummary` JSON files under ``derived/batch_runs/``."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.workspace_root = Path(workspace_root)

    def _batch_runs_dir(self, project_id: str) -> Path:
        projects_root = self.workspace_root / "data" / "projects"
        project_dir = ensure_safe_child_path(
            projects_root,
            project_id,
            label="project_id",
        )
        return project_dir / "derived" / "batch_runs"

    def _batch_file_path(self, project_id: str, batch_run_id: str) -> Path:
        batch_dir = self._batch_runs_dir(project_id)
        safe_id = str(batch_run_id or "").strip()
        if not safe_id or "/" in safe_id or "\\" in safe_id or ".." in safe_id:
            raise UserError(
                "INVALID_BATCH_RUN_ID",
                QCoreApplication.translate("V01RecordingBatchAdapter", "Invalid batch ID"),
                QCoreApplication.translate("V01RecordingBatchAdapter", "Invalid batch_run_id: {batch_run_id!r}").format(batch_run_id=batch_run_id),
                False,
            )
        return ensure_safe_child_path(
            batch_dir,
            f"{safe_id}.json",
            label="batch_run_id",
        )

    def save_batch_summary(self, summary: RecordingBatchSummary) -> None:
        target_path = self._batch_file_path(summary.project_id, summary.batch_run_id)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._serialize_summary(summary)
        serialized = json.dumps(payload, ensure_ascii=False, indent=2, default=str)

        fd, tmp_name = tempfile.mkstemp(
            dir=str(target_path.parent),
            prefix=f".{summary.batch_run_id}_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
            os.replace(tmp_name, target_path)
        except Exception:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
            raise

    def get_batch_summary(
        self,
        project_id: str,
        batch_run_id: str,
    ) -> RecordingBatchSummary | None:
        try:
            target_path = self._batch_file_path(project_id, batch_run_id)
        except UserError:
            return None
        if not target_path.is_file():
            return None
        try:
            raw = json.loads(target_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or "job_kind" not in raw:
                return None
            return self._deserialize_summary(raw)
        except Exception:
            return None

    def list_batch_summaries(
        self,
        project_id: str,
        job_kind: RecordingBatchJobKind | None = None,
    ) -> tuple[RecordingBatchSummary, ...]:
        try:
            batch_dir = self._batch_runs_dir(project_id)
        except UserError:
            return ()
        if not batch_dir.is_dir():
            return ()
        summaries: list[RecordingBatchSummary] = []
        for file_path in sorted(batch_dir.glob("*.json")):
            try:
                raw = json.loads(file_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or "job_kind" not in raw:
                    continue
                summary = self._deserialize_summary(raw)
                if job_kind is not None and summary.job_kind != job_kind:
                    continue
                summaries.append(summary)
            except Exception:
                continue
        summaries.sort(key=lambda item: (item.created_at_utc, item.batch_run_id))
        return tuple(summaries)

    def retryable_recording_ids(
        self,
        project_id: str,
        batch_run_id: str,
    ) -> tuple[str, ...]:
        summary = self.get_batch_summary(project_id, batch_run_id)
        if summary is None:
            return ()
        return summary.retryable_recording_ids

    @staticmethod
    def _serialize_summary(summary: RecordingBatchSummary) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "batch_run_id": summary.batch_run_id,
            "project_id": summary.project_id,
            "job_kind": summary.job_kind.value,
            "status": summary.status.value,
            "total_count": summary.total_count,
            "completed_count": summary.completed_count,
            "failed_count": summary.failed_count,
            "skipped_count": summary.skipped_count,
            "not_run_count": summary.not_run_count,
            "created_at_utc": summary.created_at_utc,
            "completed_at_utc": summary.completed_at_utc,
            "frozen_parameters": summary.frozen_parameters,
            "results": [
                {
                    "recording_id": item.recording_id,
                    "display_name": item.display_name,
                    "status": item.status.value,
                    "run_id": item.run_id,
                    "artifact_id": item.artifact_id,
                    "error_code": item.error_code,
                    "error_message": item.error_message,
                    "started_at_utc": item.started_at_utc,
                    "completed_at_utc": item.completed_at_utc,
                }
                for item in summary.results
            ],
        }

    @staticmethod
    def _deserialize_summary(raw: dict[str, Any]) -> RecordingBatchSummary:
        results: list[RecordingBatchItemResultView] = []
        for entry in raw.get("results", ()):
            if not isinstance(entry, dict):
                continue
            results.append(
                RecordingBatchItemResultView(
                    recording_id=str(entry.get("recording_id", "")),
                    display_name=str(entry.get("display_name", "")),
                    status=RecordingBatchItemStatus(
                        str(entry.get("status", RecordingBatchItemStatus.PENDING.value))
                    ),
                    run_id=entry.get("run_id"),
                    artifact_id=entry.get("artifact_id"),
                    error_code=entry.get("error_code"),
                    error_message=entry.get("error_message"),
                    started_at_utc=entry.get("started_at_utc"),
                    completed_at_utc=entry.get("completed_at_utc"),
                )
            )
        return RecordingBatchSummary(
            batch_run_id=str(raw.get("batch_run_id", "")),
            project_id=str(raw.get("project_id", "")),
            job_kind=RecordingBatchJobKind(str(raw["job_kind"])),
            status=RecordingBatchStatus(
                str(raw.get("status", RecordingBatchStatus.FAILED.value))
            ),
            total_count=int(raw.get("total_count", len(results))),
            completed_count=int(raw.get("completed_count", 0)),
            failed_count=int(raw.get("failed_count", 0)),
            skipped_count=int(raw.get("skipped_count", 0)),
            not_run_count=int(raw.get("not_run_count", 0)),
            created_at_utc=str(raw.get("created_at_utc", "")),
            completed_at_utc=raw.get("completed_at_utc"),
            frozen_parameters=dict(raw.get("frozen_parameters") or {}),
            results=tuple(results),
        )
