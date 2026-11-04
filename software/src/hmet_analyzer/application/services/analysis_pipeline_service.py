"""Analysis pipeline application service orchestrating preprocessing and event extraction."""

from __future__ import annotations

from hmet_analyzer.application.dto.analysis import (
    AnalysisPipelineReceipt,
    EventDetectionRequestView,
    EventExtractionCommand,
    EventSourceMode,
)
from hmet_analyzer.application.dto.common import ProgressSink, ProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.analysis_port import PreprocessingPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.event_port import EventPort


class AnalysisPipelineService:
    """Application service for end-to-end execution of preprocessing and event extraction."""

    def __init__(
        self,
        preprocessing_port: PreprocessingPort,
        event_port: EventPort,
    ) -> None:
        self._preprocessing_port = preprocessing_port
        self._event_port = event_port

    def validate_command(self, command: EventExtractionCommand) -> list[UserError]:
        """Preflight validation of both preprocessing configuration and detector parameters."""
        issues: list[UserError] = []

        if not command.project_id or not command.recording_id:
            issues.append(
                UserError(
                    code="INVALID_COMMAND_TARGET",
                    title="目标未指定",
                    message="Project ID 与 Recording ID 必须提供",
                    retryable=False,
                )
            )

        if not command.detector_id:
            issues.append(
                UserError(
                    code="DETECTOR_NOT_SPECIFIED",
                    title="未选择算法",
                    message="必须指定事件检测算法或转换器 ID",
                    retryable=False,
                )
            )

        # Validate preprocessing config
        prep_issues = self._preprocessing_port.validate_config(command.preprocessing_config)
        issues.extend(prep_issues)

        # Validate detector request
        req = EventDetectionRequestView(
            project_id=command.project_id,
            recording_id=command.recording_id,
            algorithm_id=command.detector_id,
            parameters=command.parameters,
            source_mode=command.source_mode,
        )
        val = self._event_port.validate_request(req)
        if not val.valid:
            issues.extend(val.issues)

        return issues

    def start_preprocessing_and_events(
        self,
        command: EventExtractionCommand,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> AnalysisPipelineReceipt:
        """Execute the composite pipeline: preflight -> preprocessing -> event extraction -> receipt."""
        # 1. Preflight validation
        issues = self.validate_command(command)
        if issues:
            raise issues[0]

        task_id = f"pipe_{command.recording_id[:8]}"

        # 3. Stage 1: Preprocessing (if in recompute mode or explicitly requested)
        prep_run_id: str | None = command.preprocessing_run_id
        if prep_run_id is None and command.source_mode == EventSourceMode.RECOMPUTE:
            progress(
                ProgressView(
                    task_id=task_id,
                    stage="[1/2] 预处理",
                    completed=0,
                    total=100,
                    percent=5.0,
                    message="正在启动数据预处理...",
                )
            )

            def _prep_sink(pv: ProgressView) -> None:
                # Scale preprocessing progress to 0% - 50%
                scaled_pct = 5.0 + (pv.percent * 0.45)
                progress(
                    ProgressView(
                        task_id=task_id,
                        stage="[1/2] 预处理",
                        completed=pv.completed,
                        total=pv.total,
                        percent=scaled_pct,
                        message=pv.message,
                    )
                )

            prep_run_id = self._preprocessing_port.start_run(
                project_id=command.project_id,
                recording_id=command.recording_id,
                config=command.preprocessing_config,
                progress=_prep_sink,
                cancellation=cancellation,
            )

        if cancellation is not None and cancellation.is_cancel_requested():
            raise UserError("PIPELINE_CANCELLED", "操作已取消", "流水线已由用户取消", True)

        # 4. Stage 2: Event detection
        progress(
            ProgressView(
                task_id=task_id,
                stage="[2/2] 事件提取",
                completed=0,
                total=100,
                percent=55.0,
                message="正在执行事件提取...",
            )
        )

        def _event_sink(pv: ProgressView) -> None:
            # Scale event progress to 55% - 95%
            scaled_pct = 55.0 + (pv.percent * 0.40)
            progress(
                ProgressView(
                    task_id=task_id,
                    stage="[2/2] 事件提取",
                    completed=pv.completed,
                    total=pv.total,
                    percent=scaled_pct,
                    message=pv.message,
                )
            )

        event_req = EventDetectionRequestView(
            project_id=command.project_id,
            recording_id=command.recording_id,
            algorithm_id=command.detector_id,
            parameters=command.parameters,
            source_mode=command.source_mode,
            input_data_kind="preprocessed" if prep_run_id else "canonical_raw",
            input_preprocess_run_id=prep_run_id,
        )

        event_detail = self._event_port.start_detection(
            request=event_req,
            progress=_event_sink,
            cancellation=cancellation,
        )

        progress(
            ProgressView(
                task_id=task_id,
                stage="完成",
                completed=100,
                total=100,
                percent=100.0,
                message="分析流水线执行完成",
            )
        )

        return AnalysisPipelineReceipt(
            project_id=command.project_id,
            recording_id=command.recording_id,
            preprocess_run_id=prep_run_id,
            event_run_id=event_detail.event_run_id,
            event_detail=event_detail,
            source_mode=command.source_mode,
            total_events=event_detail.total_events,
        )
