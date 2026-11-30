"""Serial multi-recording batch execution service with fault isolation and progress aggregation."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable

if MappingProxyType not in copy._deepcopy_dispatch:
    copy._deepcopy_dispatch[MappingProxyType] = lambda x, memo: MappingProxyType(
        copy.deepcopy(dict(x), memo)
    )

from hmet_analyzer.application.dto.common import ProgressView
from hmet_analyzer.application.dto.recording_batch import (
    RecordingBatchItemResultView,
    RecordingBatchItemStatus,
    RecordingBatchItemView,
    RecordingBatchPlan,
    RecordingBatchStatus,
    RecordingBatchSummary,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.recording_batch_port import RecordingBatchPort
from PySide6.QtCore import QCoreApplication


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RecordingBatchService:
    """Executes a :class:`RecordingBatchPlan` serially with per-item fault isolation."""

    def __init__(self, batch_port: RecordingBatchPort | None = None) -> None:
        self.batch_port = batch_port

    def execute(
        self,
        plan: RecordingBatchPlan,
        *,
        item_runner: Callable[
            [
                RecordingBatchItemView,
                Callable[[ProgressView], None],
                CancellationPort | None,
            ],
            RecordingBatchItemResultView | Any,
        ],
        cancellation: CancellationPort | None = None,
        progress: Callable[[ProgressView], None] | None = None,
        on_item_completed: Callable[[int, int, RecordingBatchItemResultView], None]
        | None = None,
    ) -> RecordingBatchSummary:
        """Run all items in *plan* sequentially and return the final batch summary."""
        created_at = plan.created_at_utc or _utc_now_iso()
        try:
            frozen_params = copy.deepcopy(dict(plan.frozen_parameters or {}))
        except Exception:
            frozen_params = dict(plan.frozen_parameters or {})
        items = tuple(plan.items)
        total = len(items)

        results: list[RecordingBatchItemResultView] = [
            RecordingBatchItemResultView(
                recording_id=item.recording_id,
                display_name=item.display_name,
                status=RecordingBatchItemStatus.PENDING,
            )
            for item in items
        ]

        self._persist_snapshot(
            plan=plan,
            status=RecordingBatchStatus.RUNNING,
            created_at=created_at,
            completed_at=None,
            frozen_parameters=frozen_params,
            results=results,
        )

        cancelled = False

        for index, item in enumerate(items):
            if cancellation is not None and cancellation.is_cancel_requested():
                cancelled = True
                for rem_idx in range(index, total):
                    rem_item = items[rem_idx]
                    results[rem_idx] = RecordingBatchItemResultView(
                        recording_id=rem_item.recording_id,
                        display_name=rem_item.display_name,
                        status=RecordingBatchItemStatus.NOT_RUN,
                        error_code="BATCH_CANCELLED",
                        error_message=QCoreApplication.translate("RecordingBatchService", "The batch task was cancelled; this recording was not run"),
                    )
                break

            started_at = _utc_now_iso()

            if not item.eligible:
                skipped_result = RecordingBatchItemResultView(
                    recording_id=item.recording_id,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.SKIPPED_INELIGIBLE,
                    error_code="RECORDING_INELIGIBLE",
                    error_message=item.disabled_reason or QCoreApplication.translate("RecordingBatchService", "This recording cannot run right now"),
                    started_at_utc=started_at,
                    completed_at_utc=_utc_now_iso(),
                )
                results[index] = skipped_result
                self._emit_progress(
                    progress,
                    batch_run_id=plan.batch_run_id,
                    stage=QCoreApplication.translate("RecordingBatchService", "Batch run ({value}/{total})").format(value=index + 1, total=total),
                    completed=index + 1,
                    total=total,
                    percent=((index + 1) / max(1, total)) * 100.0,
                    message=QCoreApplication.translate("RecordingBatchService", "Skipped ({value}/{total}): {display_name}").format(value=index + 1, total=total, display_name=item.display_name),
                )
                self._persist_snapshot(
                    plan=plan,
                    status=RecordingBatchStatus.RUNNING,
                    created_at=created_at,
                    completed_at=None,
                    frozen_parameters=frozen_params,
                    results=results,
                )
                if on_item_completed is not None:
                    on_item_completed(index, total, skipped_result)
                continue

            results[index] = RecordingBatchItemResultView(
                recording_id=item.recording_id,
                display_name=item.display_name,
                status=RecordingBatchItemStatus.RUNNING,
                started_at_utc=started_at,
            )
            self._emit_progress(
                progress,
                batch_run_id=plan.batch_run_id,
                stage=QCoreApplication.translate("RecordingBatchService", "Batch run ({value}/{total})").format(value=index + 1, total=total),
                completed=index,
                total=total,
                percent=(index / max(1, total)) * 100.0,
                message=QCoreApplication.translate("RecordingBatchService", "Processing ({value}/{total}): {display_name}").format(value=index + 1, total=total, display_name=item.display_name),
            )

            def _make_sub_progress(
                idx: int, rec_item: RecordingBatchItemView
            ) -> Callable[[ProgressView], None]:
                def _sub_progress(sub_view: ProgressView) -> None:
                    if progress is None:
                        return
                    sub_pct = max(0.0, min(100.0, float(sub_view.percent)))
                    composite_pct = ((idx + (sub_pct / 100.0)) / max(1, total)) * 100.0
                    detail_msg = str(sub_view.message or "").strip()
                    prefix = f"({idx + 1}/{total}) {rec_item.display_name}"
                    full_msg = f"{prefix} · {detail_msg}" if detail_msg else prefix
                    progress(
                        ProgressView(
                            task_id=plan.batch_run_id,
                            stage=QCoreApplication.translate("RecordingBatchService", "Batch run ({value}/{total})").format(value=idx + 1, total=total),
                            completed=idx,
                            total=total,
                            percent=composite_pct,
                            message=full_msg,
                        )
                    )

                return _sub_progress

            frozen_item = RecordingBatchItemView(
                recording_id=item.recording_id,
                display_name=item.display_name,
                eligible=item.eligible,
                disabled_reason=item.disabled_reason,
                request_payload=copy.deepcopy(item.request_payload),
            )

            try:
                outcome = item_runner(
                    frozen_item,
                    _make_sub_progress(index, item),
                    cancellation,
                )
                completed_at = _utc_now_iso()
                if isinstance(outcome, RecordingBatchItemResultView):
                    item_result = outcome
                else:
                    run_id = (
                        getattr(outcome, "event_run_id", None)
                        or getattr(outcome, "sync_run_id", None)
                        or getattr(outcome, "run_id", None)
                    )
                    artifact_id = (
                        getattr(outcome, "analysis_source_id", None)
                        or getattr(outcome, "aoi_set_id", None)
                        or getattr(outcome, "artifact_id", None)
                    )
                    item_result = RecordingBatchItemResultView(
                        recording_id=item.recording_id,
                        display_name=item.display_name,
                        status=RecordingBatchItemStatus.COMPLETED,
                        run_id=str(run_id) if run_id else None,
                        artifact_id=str(artifact_id) if artifact_id else None,
                        started_at_utc=started_at,
                        completed_at_utc=completed_at,
                        receipt=outcome,
                    )
                results[index] = item_result
                if item_result.status == RecordingBatchItemStatus.NOT_RUN:
                    cancelled = True
                    for rem_idx in range(index + 1, total):
                        rem_item = items[rem_idx]
                        results[rem_idx] = RecordingBatchItemResultView(
                            recording_id=rem_item.recording_id,
                            display_name=rem_item.display_name,
                            status=RecordingBatchItemStatus.NOT_RUN,
                            error_code="BATCH_CANCELLED",
                            error_message=QCoreApplication.translate("RecordingBatchService", "The batch task was cancelled; this recording was not run"),
                        )
                    break
            except UserError as err:
                err_code_upper = str(err.code or "").upper()
                if "CANCEL" in err_code_upper or (
                    cancellation is not None and cancellation.is_cancel_requested()
                ):
                    cancelled = True
                    results[index] = RecordingBatchItemResultView(
                        recording_id=item.recording_id,
                        display_name=item.display_name,
                        status=RecordingBatchItemStatus.NOT_RUN,
                        error_code=str(err.code or "TASK_CANCELLED"),
                        error_message=str(err.message or QCoreApplication.translate("RecordingBatchService", "The current recording task was cancelled")),
                        started_at_utc=started_at,
                        completed_at_utc=_utc_now_iso(),
                    )
                    for rem_idx in range(index + 1, total):
                        rem_item = items[rem_idx]
                        results[rem_idx] = RecordingBatchItemResultView(
                            recording_id=rem_item.recording_id,
                            display_name=rem_item.display_name,
                            status=RecordingBatchItemStatus.NOT_RUN,
                            error_code="BATCH_CANCELLED",
                            error_message=QCoreApplication.translate("RecordingBatchService", "The batch task was cancelled; this recording was not run"),
                        )
                    break
                item_result = RecordingBatchItemResultView(
                    recording_id=item.recording_id,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.FAILED,
                    error_code=str(err.code or "USER_ERROR"),
                    error_message=str(err.message or err.title or str(err)),
                    started_at_utc=started_at,
                    completed_at_utc=_utc_now_iso(),
                )
                results[index] = item_result
            except Exception as exc:
                item_result = RecordingBatchItemResultView(
                    recording_id=item.recording_id,
                    display_name=item.display_name,
                    status=RecordingBatchItemStatus.FAILED,
                    error_code="UNEXPECTED_BATCH_ITEM_ERROR",
                    error_message=str(exc),
                    started_at_utc=started_at,
                    completed_at_utc=_utc_now_iso(),
                )
                results[index] = item_result

            self._emit_progress(
                progress,
                batch_run_id=plan.batch_run_id,
                stage=QCoreApplication.translate("RecordingBatchService", "Batch run ({value}/{total})").format(value=index + 1, total=total),
                completed=index + 1,
                total=total,
                percent=((index + 1) / max(1, total)) * 100.0,
                message=QCoreApplication.translate("RecordingBatchService", "Completed ({value}/{total}): {display_name}").format(value=index + 1, total=total, display_name=item.display_name),
            )
            self._persist_snapshot(
                plan=plan,
                status=RecordingBatchStatus.RUNNING,
                created_at=created_at,
                completed_at=None,
                frozen_parameters=frozen_params,
                results=results,
            )
            if on_item_completed is not None:
                on_item_completed(index, total, results[index])

        final_completed_at = _utc_now_iso()
        completed_count = sum(
            1 for r in results if r.status == RecordingBatchItemStatus.COMPLETED
        )
        failed_count = sum(
            1 for r in results if r.status == RecordingBatchItemStatus.FAILED
        )
        skipped_count = sum(
            1
            for r in results
            if r.status == RecordingBatchItemStatus.SKIPPED_INELIGIBLE
        )
        not_run_count = sum(
            1
            for r in results
            if r.status
            in {RecordingBatchItemStatus.NOT_RUN, RecordingBatchItemStatus.PENDING}
        )

        if cancelled:
            final_status = RecordingBatchStatus.CANCELLED
        elif total == 0 or completed_count == 0:
            final_status = RecordingBatchStatus.FAILED
        elif failed_count == 0 and skipped_count == 0:
            final_status = RecordingBatchStatus.COMPLETED
        else:
            final_status = RecordingBatchStatus.COMPLETED_WITH_ISSUES

        summary = RecordingBatchSummary(
            batch_run_id=plan.batch_run_id,
            project_id=plan.project_id,
            job_kind=plan.job_kind,
            status=final_status,
            total_count=total,
            completed_count=completed_count,
            failed_count=failed_count,
            skipped_count=skipped_count,
            not_run_count=not_run_count,
            created_at_utc=created_at,
            completed_at_utc=final_completed_at,
            frozen_parameters=frozen_params,
            results=tuple(results),
        )
        if self.batch_port is not None:
            self.batch_port.save_batch_summary(summary)
        return summary

    def _persist_snapshot(
        self,
        *,
        plan: RecordingBatchPlan,
        status: RecordingBatchStatus,
        created_at: str,
        completed_at: str | None,
        frozen_parameters: dict[str, Any],
        results: list[RecordingBatchItemResultView],
    ) -> None:
        if self.batch_port is None:
            return
        total = len(results)
        completed_count = sum(
            1 for r in results if r.status == RecordingBatchItemStatus.COMPLETED
        )
        failed_count = sum(
            1 for r in results if r.status == RecordingBatchItemStatus.FAILED
        )
        skipped_count = sum(
            1
            for r in results
            if r.status == RecordingBatchItemStatus.SKIPPED_INELIGIBLE
        )
        not_run_count = sum(
            1
            for r in results
            if r.status
            in {RecordingBatchItemStatus.NOT_RUN, RecordingBatchItemStatus.PENDING}
        )
        snapshot = RecordingBatchSummary(
            batch_run_id=plan.batch_run_id,
            project_id=plan.project_id,
            job_kind=plan.job_kind,
            status=status,
            total_count=total,
            completed_count=completed_count,
            failed_count=failed_count,
            skipped_count=skipped_count,
            not_run_count=not_run_count,
            created_at_utc=created_at,
            completed_at_utc=completed_at,
            frozen_parameters=frozen_parameters,
            results=tuple(results),
        )
        self.batch_port.save_batch_summary(snapshot)

    @staticmethod
    def _emit_progress(
        progress: Callable[[ProgressView], None] | None,
        *,
        batch_run_id: str,
        stage: str,
        completed: int,
        total: int,
        percent: float,
        message: str,
    ) -> None:
        if progress is None:
            return
        progress(
            ProgressView(
                task_id=batch_run_id,
                stage=stage,
                completed=completed,
                total=total,
                percent=percent,
                message=message,
            )
        )
