import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Optional, Protocol

from hmet_analyzer.application.dto.analysis import (
    BatchEventRunView,
    PreprocessingConfigView,
    RecordingEventRunResultView,
)
from hmet_analyzer.application.ports.event_batch_port import EventBatchPort


class EventBatchRunStore(Protocol):
    """Structural view of the V01 derived-run store: only batch-run file paths are used."""

    def batch_run_file(self, project_id: str, batch_run_id: str) -> Path: ...


class EventBatchAdapter(EventBatchPort):
    def __init__(self, store: EventBatchRunStore):
        self.store = store

    def create_batch_run(self, batch_view: BatchEventRunView) -> None:
        file_path = self.store.batch_run_file(batch_view.project_id, batch_view.batch_run_id)
        temp_path = file_path.with_suffix(".tmp")
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(asdict(batch_view), f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, file_path)

    def record_item_result(
        self,
        project_id: str,
        batch_run_id: str,
        recording_id: str,
        status: str,
        event_run_id: Optional[str] = None,
        error_code: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        batch = self.get_batch_run(project_id, batch_run_id)
        if not batch:
            return

        new_results = []
        found = False
        for res in batch.recording_results:
            if res.recording_id == recording_id:
                new_results.append(
                    RecordingEventRunResultView(
                        recording_id=recording_id,
                        status=status,
                        event_run_id=event_run_id or res.event_run_id,
                        error_code=error_code,
                        error_message=error_message,
                        start_time_utc=res.start_time_utc,
                        end_time_utc=res.end_time_utc,
                    )
                )
                found = True
            else:
                new_results.append(res)
        
        if not found:
            new_results.append(
                RecordingEventRunResultView(
                    recording_id=recording_id,
                    status=status,
                    event_run_id=event_run_id,
                    error_code=error_code,
                    error_message=error_message,
                )
            )

        updated_batch = BatchEventRunView(
            batch_run_id=batch.batch_run_id,
            project_id=batch.project_id,
            command_hash=batch.command_hash,
            detector_id=batch.detector_id,
            parameters=batch.parameters,
            preprocessing_config=batch.preprocessing_config,
            source_mode=batch.source_mode,
            start_time_utc=batch.start_time_utc,
            end_time_utc=batch.end_time_utc,
            status=batch.status,
            recording_results=new_results,
        )
        self.create_batch_run(updated_batch)

    def finish_batch_run(self, project_id: str, batch_run_id: str, final_status: str) -> None:
        from datetime import datetime, timezone
        batch = self.get_batch_run(project_id, batch_run_id)
        if not batch:
            return

        updated_batch = BatchEventRunView(
            batch_run_id=batch.batch_run_id,
            project_id=batch.project_id,
            command_hash=batch.command_hash,
            detector_id=batch.detector_id,
            parameters=batch.parameters,
            preprocessing_config=batch.preprocessing_config,
            source_mode=batch.source_mode,
            start_time_utc=batch.start_time_utc,
            end_time_utc=datetime.now(timezone.utc).isoformat(),
            status=final_status,
            recording_results=batch.recording_results,
        )
        self.create_batch_run(updated_batch)

    def get_batch_run(self, project_id: str, batch_run_id: str) -> Optional[BatchEventRunView]:
        file_path = self.store.batch_run_file(project_id, batch_run_id)
        if not file_path.exists():
            return None
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            prep = data.get("preprocessing_config") or {}
            preprocessing_config = PreprocessingConfigView(**prep)
            
            results = [RecordingEventRunResultView(**r) for r in data.get("recording_results", [])]
            return BatchEventRunView(
                batch_run_id=data["batch_run_id"],
                project_id=data["project_id"],
                command_hash=data.get("command_hash", ""),
                detector_id=data["detector_id"],
                parameters=data.get("parameters", {}),
                preprocessing_config=preprocessing_config,
                source_mode=data.get("source_mode", "recompute"),
                start_time_utc=data["start_time_utc"],
                end_time_utc=data.get("end_time_utc"),
                status=data["status"],
                recording_results=results,
            )
        except Exception:
            return None

    def retryable_failed_recording_ids(self, project_id: str, batch_run_id: str) -> list[str]:
        batch = self.get_batch_run(project_id, batch_run_id)
        if not batch:
            return []
        return [
            r.recording_id 
            for r in batch.recording_results 
            if r.status in ("FAILED", "CANCELLED")
        ]
