import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from hmet_analyzer.application.dto.analysis import (
    BatchEventRunView,
    EventExtractionCommand,
    RecordingEventRunResultView,
)
from hmet_analyzer.application.ports.event_batch_port import EventBatchPort
from hmet_analyzer.application.services.analysis_pipeline_service import AnalysisPipelineService
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.dto.common import ProgressSink, ProgressView
from hmet_analyzer.application.errors import UserError
from PySide6.QtCore import QCoreApplication


class EventBatchService:
    def __init__(
        self,
        batch_port: EventBatchPort,
        pipeline_service: AnalysisPipelineService,
    ):
        self.batch_port = batch_port
        self.pipeline_service = pipeline_service

    def _hash_command(self, cmd: EventExtractionCommand) -> str:
        try:
            prep = {
                "validity": vars(cmd.preprocessing_config.validity) if cmd.preprocessing_config.validity else {},
                "smoothing": vars(cmd.preprocessing_config.smoothing) if cmd.preprocessing_config.smoothing else {},
                "interpolation": vars(cmd.preprocessing_config.interpolation) if cmd.preprocessing_config.interpolation else {},
            }
        except Exception:
            prep = {}
        data = {
            "detector_id": cmd.detector_id,
            "parameters": cmd.parameters,
            "source_mode": cmd.source_mode,
            "preprocessing": prep,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def run_batch(
        self,
        batch_run_id: str,
        project_id: str,
        recording_ids: list[str],
        command: EventExtractionCommand,
        cancellation: Optional[CancellationPort] = None,
        progress: Optional[ProgressSink] = None,
    ) -> str:

        # 1. Init batch record
        results = [
            RecordingEventRunResultView(
                recording_id=r_id,
                status="PENDING",
            )
            for r_id in recording_ids
        ]
        batch_view = BatchEventRunView(
            batch_run_id=batch_run_id,
            project_id=project_id,
            command_hash=self._hash_command(command),
            detector_id=command.detector_id,
            parameters=command.parameters,
            preprocessing_config=command.preprocessing_config,
            source_mode=command.source_mode,
            start_time_utc=datetime.now(timezone.utc).isoformat(),
            end_time_utc=None,
            status="RUNNING",
            recording_results=results,
        )
        self.batch_port.create_batch_run(batch_view)

        total = len(recording_ids)
        failures = 0

        for idx, r_id in enumerate(recording_ids):
            if cancellation and cancellation.is_cancel_requested():
                self.batch_port.record_item_result(
                    project_id, batch_run_id, r_id, status="CANCELLED"
                )
                continue

            self.batch_port.record_item_result(
                project_id, batch_run_id, r_id, status="RUNNING"
            )

            if progress:
                progress(ProgressView(
                    task_id=batch_run_id,
                    stage=QCoreApplication.translate("EventBatchService", "Batch event detection"),
                    completed=idx,
                    total=total,
                    percent=(idx / max(1, total)) * 100.0,
                    message=QCoreApplication.translate("EventBatchService", "Processing recording {value}/{total} ({value2})...").format(value=idx + 1, total=total, value2=r_id[:8]),
                ))

            single_cmd = replace(command, project_id=project_id, recording_id=r_id)

            def sub_progress(p: ProgressView, _idx: int = idx) -> None:
                if progress:
                    overall = ((_idx + (p.percent / 100.0)) / max(1, total)) * 100.0
                    progress(ProgressView(
                        task_id=batch_run_id,
                        stage=p.stage,
                        completed=_idx,
                        total=total,
                        percent=overall,
                        message=p.message,
                    ))

            try:
                receipt = self.pipeline_service.start_preprocessing_and_events(
                    single_cmd,
                    progress=sub_progress,
                    cancellation=cancellation,
                )
                if receipt.event_run_id:
                    self.batch_port.record_item_result(
                        project_id, batch_run_id, r_id, status="COMPLETED", event_run_id=receipt.event_run_id
                    )
                else:
                    self.batch_port.record_item_result(
                        project_id, batch_run_id, r_id, status="FAILED",
                        error_code="UNKNOWN", error_message=QCoreApplication.translate("EventBatchService", "No event run id returned")
                    )
                    failures += 1
            except UserError as ue:
                self.batch_port.record_item_result(
                    project_id, batch_run_id, r_id, status="FAILED",
                    error_code=ue.code, error_message=ue.message
                )
                failures += 1
            except Exception as e:
                self.batch_port.record_item_result(
                    project_id, batch_run_id, r_id, status="FAILED",
                    error_code="INTERNAL_ERROR", error_message=str(e)
                )
                failures += 1

        if cancellation and cancellation.is_cancel_requested():
            final_status = "CANCELLED"
        elif failures == 0:
            final_status = "COMPLETED"
        elif failures < total:
            final_status = "COMPLETED_WITH_ISSUES"
        else:
            final_status = "FAILED"

        self.batch_port.finish_batch_run(project_id, batch_run_id, final_status)
        return batch_run_id
