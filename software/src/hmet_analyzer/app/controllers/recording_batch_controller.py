"""Shared Qt controller for serial multi-recording batch execution, cancellation, and UI status updates."""

from __future__ import annotations

from dataclasses import replace
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.dto.recording_batch import (
    RecordingBatchItemResultView,
    RecordingBatchItemView,
    RecordingBatchJobKind,
    RecordingBatchPlan,
    RecordingBatchStatus,
    RecordingBatchSummary,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.recording_batch_port import RecordingBatchPort
from hmet_analyzer.application.services.recording_batch_service import (
    RecordingBatchService,
)
from PySide6.QtCore import QCoreApplication


class BatchCancellationToken:
    """Thread-safe implementation of :class:`CancellationPort` for batch runs."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def request_cancel(self) -> None:
        self._event.set()

    def is_cancel_requested(self) -> bool:
        return self._event.is_set()


class _BatchBridge(QObject):
    """Thread-safe Qt signal bridge from worker thread callbacks to the main GUI thread."""

    progress = Signal(object)
    item_completed = Signal(int, int, object)


class RecordingBatchController(QObject):
    """Coordinates background execution of :class:`RecordingBatchPlan` jobs via :class:`TaskRunner`."""

    batch_started = Signal(object)                  # RecordingBatchPlan
    batch_progress = Signal(object)                 # ProgressView
    batch_item_completed = Signal(int, int, object) # (index, total, RecordingBatchItemResultView)
    batch_completed = Signal(object)                # RecordingBatchSummary
    batch_cancelled = Signal(object)                # RecordingBatchSummary
    batch_finished = Signal(object)                 # RecordingBatchSummary
    batch_failed = Signal(str, object)              # (batch_run_id, UserError)
    task_state_changed = Signal(str, object)        # (batch_run_id, TaskState)

    def __init__(
        self,
        runner: TaskRunner,
        *,
        batch_service: RecordingBatchService | None = None,
        batch_port: RecordingBatchPort | None = None,
        cancellation_factory: Callable[[], CancellationPort] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.runner = runner
        self.batch_service = batch_service or RecordingBatchService(
            batch_port=batch_port
        )
        self._cancellation_factory = (
            cancellation_factory or BatchCancellationToken
        )
        self._active_batch_id: str | None = None
        self._active_handle: TaskHandle | None = None
        self._active_cancellation: CancellationPort | None = None
        self._last_summaries: dict[RecordingBatchJobKind, RecordingBatchSummary] = {}
        self._last_summary: RecordingBatchSummary | None = None

    def is_busy(self) -> bool:
        """Return whether a batch run is currently active."""
        return self._active_batch_id is not None

    def submit_batch(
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
        on_item_completed_main_thread: Callable[
            [int, int, RecordingBatchItemResultView], None
        ]
        | None = None,
        on_finished_main_thread: Callable[[RecordingBatchSummary], None]
        | None = None,
    ) -> TaskHandle | None:
        """Submit *plan* for serial background execution."""
        if self._active_batch_id is not None:
            err = UserError(
                "BATCH_ALREADY_RUNNING",
                self.tr("Batch task running"),
                self.tr("A batch task is already running; wait for it to finish or cancel it first."),
                False,
            )
            self.batch_failed.emit(plan.batch_run_id, err)
            return None

        batch_id = plan.batch_run_id
        batch_cancellation = self._cancellation_factory()
        self._active_batch_id = batch_id
        self._active_cancellation = batch_cancellation

        bridge = _BatchBridge(self)
        bridge.progress.connect(self._on_bridge_progress)

        def _handle_item_completed(
            idx: int, total: int, result: RecordingBatchItemResultView
        ) -> None:
            self.batch_item_completed.emit(idx, total, result)
            if on_item_completed_main_thread is not None:
                on_item_completed_main_thread(idx, total, result)

        bridge.item_completed.connect(_handle_item_completed)

        def _worker_fn() -> RecordingBatchSummary:
            return self.batch_service.execute(
                plan,
                item_runner=item_runner,
                cancellation=batch_cancellation,
                progress=lambda view: bridge.progress.emit(
                    replace(view, task_id=batch_id)
                ),
                on_item_completed=lambda idx, tot, res: bridge.item_completed.emit(
                    idx, tot, res
                ),
            )

        def _cleanup_bridge() -> None:
            bridge.deleteLater()

        def _on_succeeded(tid: str, summary: RecordingBatchSummary) -> None:
            _cleanup_bridge()
            if self._active_batch_id == tid:
                self._active_batch_id = None
                self._active_handle = None
                self._active_cancellation = None
            self._last_summary = summary
            self._last_summaries[summary.job_kind] = summary

            if summary.status == RecordingBatchStatus.CANCELLED:
                self.task_state_changed.emit(tid, TaskState.CANCELLED)
                self.batch_cancelled.emit(summary)
                self.batch_finished.emit(summary)
            else:
                state = (
                    TaskState.FAILED
                    if summary.status == RecordingBatchStatus.FAILED
                    else TaskState.SUCCEEDED
                )
                self.task_state_changed.emit(tid, state)
                self.batch_completed.emit(summary)
                self.batch_finished.emit(summary)

            if on_finished_main_thread is not None:
                on_finished_main_thread(summary)

        def _on_failed(tid: str, error: UserError) -> None:
            _cleanup_bridge()
            if self._active_batch_id == tid:
                self._active_batch_id = None
                self._active_handle = None
                self._active_cancellation = None
            self.task_state_changed.emit(tid, TaskState.FAILED)
            self.batch_failed.emit(tid, error)

        def _on_cancelled(tid: str) -> None:
            _cleanup_bridge()
            if self._active_batch_id == tid:
                self._active_batch_id = None
                self._active_handle = None
                self._active_cancellation = None
            self.task_state_changed.emit(tid, TaskState.CANCELLED)
            persisted = (
                self.batch_service.batch_port.get_batch_summary(
                    plan.project_id, tid
                )
                if self.batch_service.batch_port is not None
                else None
            )
            if persisted is not None:
                self._last_summary = persisted
                self._last_summaries[persisted.job_kind] = persisted
                self.batch_cancelled.emit(persisted)
                self.batch_finished.emit(persisted)
                if on_finished_main_thread is not None:
                    on_finished_main_thread(persisted)

        self.batch_started.emit(plan)
        self.task_state_changed.emit(batch_id, TaskState.RUNNING)
        # Note: pass cancellation=None to TaskRunner so TaskWorker does not
        # discard the RecordingBatchSummary returned by RecordingBatchService
        # when batch_cancellation is requested mid-batch.
        handle = self.runner.submit(
            _worker_fn,
            task_id=batch_id,
            cancellation=None,
            on_succeeded=_on_succeeded,
            on_failed=_on_failed,
            on_cancelled=_on_cancelled,
        )
        self._active_handle = handle
        return handle

    def cancel_active_batch(self) -> bool:
        """Request cooperative cancellation of the currently active batch."""
        if self._active_batch_id is None:
            return False
        return self.cancel_batch(self._active_batch_id)

    def cancel_batch(self, batch_run_id: str) -> bool:
        """Request cooperative cancellation of *batch_run_id*."""
        if (
            self._active_batch_id != batch_run_id
            or self._active_cancellation is None
        ):
            return False
        self.task_state_changed.emit(batch_run_id, TaskState.CANCELLING)
        self._active_cancellation.request_cancel()
        return True

    def _on_bridge_progress(self, view: ProgressView) -> None:
        self.batch_progress.emit(view)

    @staticmethod
    def format_status_summary(summary: RecordingBatchSummary) -> str:
        """Format a concise Chinese status summary string for page status badges."""
        if summary.status == RecordingBatchStatus.COMPLETED:
            return QCoreApplication.translate("RecordingBatchController", "Completed {completed_count}/{total_count} recordings").format(completed_count=summary.completed_count, total_count=summary.total_count)
        if summary.status == RecordingBatchStatus.COMPLETED_WITH_ISSUES:
            parts = [QCoreApplication.translate("RecordingBatchController", "Completed {completed_count}/{total_count}").format(completed_count=summary.completed_count, total_count=summary.total_count)]
            if summary.failed_count:
                parts.append(QCoreApplication.translate("RecordingBatchController", "{failed_count} failed").format(failed_count=summary.failed_count))
            if summary.skipped_count:
                parts.append(QCoreApplication.translate("RecordingBatchController", "{skipped_count} skipped").format(skipped_count=summary.skipped_count))
            return " · ".join(parts)
        if summary.status == RecordingBatchStatus.CANCELLED:
            return (
                QCoreApplication.translate("RecordingBatchController", "Cancelled: completed {completed_count}/{total_count}, {not_run_count} not run").format(completed_count=summary.completed_count, total_count=summary.total_count, not_run_count=summary.not_run_count)
            )
        return QCoreApplication.translate("RecordingBatchController", "Run failed: {failed_count}/{total_count} failed").format(failed_count=summary.failed_count, total_count=summary.total_count)
