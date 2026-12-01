"""QRunnable wrapper that runs a callable in QThreadPool.

``TaskWorker`` guarantees:
1. Exactly one terminal signal (``succeeded``, ``failed``, or ``cancelled``).
2. The worker never holds or touches a Widget reference.
3. All exceptions are caught and mapped to ``UserError``.
"""

from __future__ import annotations

import traceback
import time
from typing import Any, Callable, Mapping

from PySide6.QtCore import QRunnable

from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.app.workers.task_signals import TaskSignals
from hmet_analyzer.infrastructure.logging.logger import (
    log_event,
    log_signal,
    log_context,
    new_operation_id,
)
from PySide6.QtCore import QCoreApplication


def _check_cancelled(cancellation: CancellationPort | None) -> bool:
    if cancellation is None:
        return False
    return cancellation.is_cancel_requested()


class TaskWorker(QRunnable):
    """Executes a callable on a background thread and emits lifecycle signals."""

    def __init__(
        self,
        task_id: str,
        fn: Callable[[], Any],
        cancellation: CancellationPort | None = None,
        *,
        operation_id: str | None = None,
        diagnostic_context: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.task_id = task_id
        self._fn = fn
        self._cancellation = cancellation
        self._operation_id = operation_id or new_operation_id("task")
        self._diagnostic_context = dict(diagnostic_context or {})
        self.signals = TaskSignals()
        self.setAutoDelete(True)
        self._terminal_emitted = False
        self._started = False

    @property
    def started(self) -> bool:
        """Whether a pool thread picked this worker up (queued work has not)."""
        return self._started

    @property
    def cancel_requested(self) -> bool:
        return _check_cancelled(self._cancellation)

    @property
    def terminal_emitted(self) -> bool:
        """Whether the worker already emitted its one terminal signal.

        Safe to read from any thread: the flag is only ever flipped once in
        the worker thread.  Shutdown diagnostics use it to avoid reporting a
        finished task as still active just because its cleanup signal has
        not been processed on the GUI thread yet.
        """
        return self._terminal_emitted

    def run(self) -> None:
        """Execute the callable. Called by QThreadPool — never call directly."""
        self._started = True
        context = dict(self._diagnostic_context)
        context["task_id"] = self.task_id
        context["operation_id"] = self._operation_id
        with log_context(**context):
            started_at = time.monotonic()

            # Check pre-emption before starting.
            if _check_cancelled(self._cancellation):
                log_event(
                    "task.cancelled",
                    "Task cancelled before worker start",
                    level="WARNING",
                    reason="pre_start",
                )
                self._emit_terminal("cancelled")
                return

            try:
                self.signals.started.emit(self.task_id)
                log_signal("TaskSignals", "started", self.task_id, level="INFO")
            except (RuntimeError, AttributeError):
                log_event(
                    "task.signal_failed",
                    "Task started signal could not be emitted",
                    level="WARNING",
                    signal="started",
                )

            log_event("task.started", "Task worker started", level="INFO")
            try:
                result = self._fn()
            except Exception as exc:
                # Check if cancellation was the cause.
                if _check_cancelled(self._cancellation):
                    log_event(
                        "task.cancelled",
                        "Task cancelled while running",
                        level="WARNING",
                        reason="cancellation_requested",
                        duration_ms=round((time.monotonic() - started_at) * 1000, 2),
                    )
                    self._emit_terminal("cancelled")
                    return

                log_event(
                    "task.failed",
                    "Task worker raised an exception",
                    level="ERROR",
                    exc=exc,
                    duration_ms=round((time.monotonic() - started_at) * 1000, 2),
                )
                user_error = _exception_to_user_error(exc, self.task_id)
                self._emit_terminal("failed", user_error)
                return

            # Post-execution cancellation check.
            if _check_cancelled(self._cancellation):
                log_event(
                    "task.cancelled",
                    "Task cancelled after worker execution",
                    level="WARNING",
                    reason="post_execution_check",
                    duration_ms=round((time.monotonic() - started_at) * 1000, 2),
                )
                self._emit_terminal("cancelled")
                return

            log_event(
                "task.succeeded",
                "Task worker completed",
                level="INFO",
                result_type=type(result).__name__,
                duration_ms=round((time.monotonic() - started_at) * 1000, 2),
            )
            self._emit_terminal("succeeded", result)

    def _emit_terminal(self, kind: str, payload: Any = None) -> None:
        """Emit exactly one terminal signal, guarding against double-emit and deleted Qt signals."""
        if self._terminal_emitted:
            return
        self._terminal_emitted = True

        try:
            if kind == "succeeded":
                self.signals.succeeded.emit(self.task_id, payload)
            elif kind == "failed":
                self.signals.failed.emit(self.task_id, payload)
            elif kind == "cancelled":
                self.signals.cancelled.emit(self.task_id)
            log_signal(
                "TaskSignals",
                kind,
                self.task_id,
                level="ERROR" if kind == "failed" else "INFO",
                result_type=type(payload).__name__ if payload is not None else None,
            )
        except (RuntimeError, AttributeError):
            log_event(
                "task.signal_failed",
                "Task terminal signal could not be emitted",
                level="WARNING",
                signal=kind,
            )


def _exception_to_user_error(exc: Exception, task_id: str) -> UserError:
    """Convert an arbitrary exception to a UserError."""
    if isinstance(exc, UserError):
        return exc

    code = getattr(exc, "code", "INTERNAL_ERROR")
    retryable = getattr(exc, "retryable", False)
    technical = f"task={task_id}\n{traceback.format_exc()}"

    return UserError(
        code=str(code),
        title=QCoreApplication.translate("TaskWorker", "Operation failed"),
        message=str(exc) or QCoreApplication.translate("TaskWorker", "An unknown error occurred"),
        retryable=retryable,
        technical_detail=technical,
    )
