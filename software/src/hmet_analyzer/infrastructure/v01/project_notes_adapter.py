"""V01 Project Notes Adapter implementing ProjectNotesPort."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from headgaze_v01 import HeadGazeEngine
from hmet_analyzer.application.dto.analysis import RunNoteView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.project_notes_port import ProjectNotesPort
from PySide6.QtCore import QCoreApplication


class V01ProjectNotesAdapter(ProjectNotesPort):
    """Adapter for persisting and reading recording/run notes from filesystem."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def _notes_file_path(self, project_id: str, recording_id: str, run_id: str | None) -> Path:
        rec_dir = self._engine.recording_path(project_id, recording_id)
        if run_id:
            return rec_dir / f"note_{run_id}.json"
        return rec_dir / "notes.json"

    def save_note(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None,
        text: str,
    ) -> RunNoteView:
        path = self._notes_file_path(project_id, recording_id, run_id)
        now_iso = datetime.now(timezone.utc).isoformat()
        note_id = f"note_{uuid.uuid4().hex[:8]}"

        existing_id = note_id
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    existing_id = data.get("note_id", note_id)
            except Exception as exc:
                raise UserError(
                    code="NOTE_CORRUPTED",
                    title=QCoreApplication.translate("V01ProjectNotesAdapter", "Notes file corrupt"),
                    message=QCoreApplication.translate("V01ProjectNotesAdapter", "The notes file '{path}' cannot be parsed; the original file was kept.").format(path=path),
                    retryable=False,
                ) from exc

        payload = {
            "note_id": existing_id,
            "project_id": project_id,
            "recording_id": recording_id,
            "run_id": run_id,
            "text": text,
            "updated_at_utc": now_iso,
        }

        tmp_path = path.with_name(f".tmp_{path.name}")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        tmp_path.replace(path)

        return RunNoteView(
            note_id=existing_id,
            project_id=project_id,
            recording_id=recording_id,
            run_id=run_id,
            text=text,
            updated_at_utc=now_iso,
        )

    def get_note(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None = None,
    ) -> RunNoteView | None:
        path = self._notes_file_path(project_id, recording_id, run_id)
        if not path.exists():
            return None

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return RunNoteView(
                note_id=data.get("note_id", ""),
                project_id=data.get("project_id", project_id),
                recording_id=data.get("recording_id", recording_id),
                run_id=data.get("run_id"),
                text=data.get("text", ""),
                updated_at_utc=data.get("updated_at_utc", ""),
            )
        except Exception as exc:
            raise UserError(
                code="NOTE_CORRUPTED",
                title=QCoreApplication.translate("V01ProjectNotesAdapter", "Notes file corrupt"),
                message=QCoreApplication.translate("V01ProjectNotesAdapter", "The notes file '{path}' cannot be parsed; the original file was kept.").format(path=path),
                retryable=False,
            ) from exc
