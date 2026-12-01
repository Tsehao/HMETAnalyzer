"""High-level task submission API for controllers.

``TaskRunner`` manages a dedicated ``QThreadPool`` and returns a ``TaskHandle``
that controllers use to connect signals and request cancellation safely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable, Mapping

from PySide6.QtCore import QThreadPool

from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.app.workers.task_signals import TaskSignals
from hmet_analyzer.app.workers.task_worker import TaskWorker
from hmet_analyzer.app.workers.task_submission_scope import current_submission_scope
from hmet_analyzer.infrastructure.logging.logger import (
    current_log_context,
    log_event,
    new_operation_id,
)


@dataclass
class TaskHandle:
    """Returned by :meth:`TaskRunner.submit`."""

    task_id: str
    signals: TaskSignals
    _cancellation: CancellationPort | None = field(
        default=None, repr=False,
    )

    def cancel(self) -> None:
        """Request cancellation."""
        if self._cancellation is not None:
            self._cancellation.request_cancel()
            log_event(
                "task.cancel_requested",
                "Cancellation requested for task",
                level="WARNING",
                task_id=self.task_id,
            )
        else:
            log_event(
                "task.cancel_ignored",
                "Task has no cancellation port",
                level="DEBUG",
                task_id=self.task_id,
            )


class TaskRunner:
    """Submit callables to a dedicated ``QThreadPool`` and track them safely."""

    def __init__(self, max_threads: int | None = None) -> None:
        self._pool = QThreadPool()
        if max_threads is not None:
            self._pool.setMaxThreadCount(max_threads)
        self._active: dict[str, TaskHandle] = {}
        self._workers: dict[str, TaskWorker] = {}

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        task_id: str,
        cancellation: CancellationPort | None = None,
        on_succeeded: Callable[[str, Any], None] | None = None,
        on_failed: Callable[[str, Any], None] | None = None,
        on_cancelled: Callable[[str], None] | None = None,
        on_progress: Callable[[Any], None] | None = None,
        context: Mapping[str, Any] | None = None,
        operation_id: str | None = None,
    ) -> TaskHandle:
        """Submit *fn* for background execution.

        Worker references are retained in ``TaskRunner`` until main-thread signal dispatch
        completes, preventing premature garbage collection.
        """
        if task_id in self._active:
            log_event(
                "task.submit_rejected",
                "Task ID is already active",
                level="WARNING",
                task_id=task_id,
            )
            raise ValueError(f"Task '{task_id}' is already active")
        if cancellation is not None and not isinstance(cancellation, CancellationPort):
            log_event(
                "task.submit_rejected",
                "Task cancellation object does not implement CancellationPort",
                level="ERROR",
                task_id=task_id,
                cancellation_type=type(cancellation).__name__,
            )
            raise TypeError(
                "cancellation must implement the canonical CancellationPort"
            )

        inherited_context = current_log_context()
        supplied_context = dict(context or {})
        parent_operation_id = supplied_context.pop("parent_operation_id", None)
        if parent_operation_id is None:
            parent_operation_id = inherited_context.get("operation_id")
        task_operation_id = operation_id or new_operation_id("task")
        worker_context = {
            **inherited_context,
            **supplied_context,
            "parent_operation_id": parent_operation_id,
        }
        worker = TaskWorker(
            task_id=task_id,
            fn=fn,
            cancellation=cancellation,
            operation_id=task_operation_id,
            diagnostic_context=worker_context,
        )
        worker.setAutoDelete(False)

        handle = TaskHandle(
            task_id=task_id,
            signals=worker.signals,
            _cancellation=cancellation,
        )

        scope = current_submission_scope()
        if scope is not None and scope.accepts(task_id):
            scope.hold(task_id)
            on_succeeded = scope.terminal_callback(task_id, on_succeeded)
            on_failed = scope.terminal_callback(task_id, on_failed, failed=True)
            on_cancelled = scope.terminal_callback(task_id, on_cancelled)
        else:
            scope = None

        # Wire user callbacks BEFORE cleanup handlers
        if on_succeeded is not None:
            worker.signals.succeeded.connect(on_succeeded)
        if on_failed is not None:
            worker.signals.failed.connect(on_failed)
        if on_cancelled is not None:
            worker.signals.cancelled.connect(on_cancelled)
        if on_progress is not None:
            worker.signals.progress.connect(on_progress)

        progress_last_logged_at = 0.0

        def _log_progress(view: Any) -> None:
            nonlocal progress_last_logged_at
            now = time.monotonic()
            if now - progress_last_logged_at < 0.5:
                return
            progress_last_logged_at = now
            log_event(
                "task.progress",
                "Task progress updated",
                level="DEBUG",
                task_id=task_id,
                operation_id=task_operation_id,
                stage=getattr(view, "stage", None),
                completed=getattr(view, "completed", None),
                total=getattr(view, "total", None),
                percent=getattr(view, "percent", None),
                progress_message=getattr(view, "message", None),
            )

        worker.signals.progress.connect(_log_progress)

        def _cleanup(_tid: str, *_args: object) -> None:
            self._active.pop(_tid, None)
            self._workers.pop(_tid, None)
            log_event("task.registry_cleaned", "Task removed from active registry", level="DEBUG", task_id=_tid)

        worker.signals.succeeded.connect(lambda tid, _r: _cleanup(tid))
        worker.signals.failed.connect(lambda tid, _e: _cleanup(tid))
        worker.signals.cancelled.connect(_cleanup)

        self._active[task_id] = handle
        self._workers[task_id] = worker
        log_event(
            "task.submitted",
            "Task submitted to worker pool",
            level="DEBUG",
            task_id=task_id,
            operation_id=task_operation_id,
            parent_operation_id=parent_operation_id,
        )
        try:
            self._pool.start(worker)
        except Exception as exc:
            if scope is not None:
                scope.release(task_id, exc)
            self._active.pop(task_id, None)
            self._workers.pop(task_id, None)
            log_event(
                "task.submit_failed",
                "Worker pool rejected task",
                level="ERROR",
                exc=exc,
                task_id=task_id,
                operation_id=task_operation_id,
            )
            raise
        return handle

    def cancel_all(self) -> None:
        """Request cancellation on all active tasks."""
        log_event(
            "task.cancel_all_requested",
            "Cancellation requested for all active tasks",
            level="WARNING",
            active_count=len(self._active),
        )
        for handle in list(self._active.values()):
            handle.cancel()

    def cancel(self, task_id: str) -> bool:
        """Request cancellation for one active task and report whether it exists."""
        handle = self._active.get(task_id)
        if handle is None:
            log_event(
                "task.cancel_not_found",
                "Cancellation requested for an unknown task",
                level="DEBUG",
                task_id=task_id,
            )
            return False
        handle.cancel()
        return True

    def shutdown(self, timeout_ms: int = 2000) -> bool:
        """Cancel all tasks, drop queued work, and wait a bounded time.

        Returns
        -------
        bool
            True if every worker reached its terminal state within
            ``timeout_ms``.  False reports the unfinished task ids for
            diagnostics; callers must treat this as a bounded outcome and
            close anyway instead of retrying forever.
        """
        started_at = time.monotonic()
        log_event(
            "task_runner.shutdown_started",
            "Task runner shutdown started",
            level="INFO",
            active_count=len(self._active),
            timeout_ms=timeout_ms,
        )
        # 1. Ask every active handle to cancel first so file writes, decoders
        #    and long loops observe the cancellation port.
        self.cancel_all()
        # 2. Clear workers that are queued but have not started; they must not
        #    begin new work during shutdown.
        self._pool.clear()
        # 3. Bounded wait for the running tasks (never an unbounded join).
        done = self._pool.waitForDone(timeout_ms)
        waited_ms = round((time.monotonic() - started_at) * 1000.0, 2)
        if done:
            self._active.clear()
            self._workers.clear()
            log_event("task_runner.shutdown_completed", "Task runner shutdown completed", level="INFO")
            return True
        # 4. A finished task whose cleanup signal has not been processed on
        #    the GUI thread yet is not still running: prune it and report
        #    only workers that have not reached their terminal state.
        unfinished = self._prune_finished_and_report()
        log_event(
            "task_runner.shutdown_timeout",
            "Task runner shutdown timed out",
            level="ERROR",
            active_tasks=sorted(report["task_id"] for report in unfinished),
            unfinished_tasks=unfinished,
            timeout_ms=timeout_ms,
            waited_ms=waited_ms,
        )
        return False

    def wait_before_exit(self, grace_s: float = 15.0) -> bool:
        """Wait for running work after the window closed; False means "force exit".

        ``QThreadPool`` joins its threads without a timeout when it is
        destroyed, so one worker stuck in a disk read would keep the process
        alive forever.  Work that was asked to cancel gets ``grace_s`` seconds.
        Work that cannot be cancelled (a save, for example) is always allowed
        to finish, so a forced exit never interrupts it.
        """
        deadline = time.monotonic() + max(0.0, float(grace_s))
        while not self._pool.waitForDone(100):
            if time.monotonic() < deadline:
                continue
            running = [
                worker for worker in list(self._workers.values())
                if worker.started and not worker.terminal_emitted
            ]
            if running and all(worker.cancel_requested for worker in running):
                log_event(
                    "task_runner.exit_forced",
                    "Cancelled tasks did not stop in time; the process exits without them",
                    level="ERROR",
                    active_tasks=sorted(worker.task_id for worker in running),
                    grace_s=grace_s,
                )
                return False
        return True

    def _prune_finished_and_report(self) -> list[dict[str, object]]:
        """Drop terminal workers from the registry and report the rest."""
        reports: list[dict[str, object]] = []
        for task_id, worker in list(self._workers.items()):
            if worker.terminal_emitted:
                self._active.pop(task_id, None)
                self._workers.pop(task_id, None)
                continue
            handle = self._active.get(task_id)
            cancellation = getattr(handle, "_cancellation", None) if handle is not None else None
            reports.append({
                "task_id": task_id,
                "has_cancellation": cancellation is not None,
                "cancel_requested": bool(
                    cancellation is not None and cancellation.is_cancel_requested()
                ),
            })
        return reports

    @property
    def active_tasks(self) -> dict[str, TaskHandle]:
        """Return a snapshot of currently active task handles."""
        return dict(self._active)
