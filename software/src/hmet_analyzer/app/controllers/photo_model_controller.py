"""Controller for the photo-trained model: status, training, preview, confirm and discard.

Long work runs on the shared TaskRunner, one task at a time.  A task is never
stopped by a Qt timer: cancellation is cooperative, and the controller stays
busy until the worker has really ended.  Results reach the GUI thread through
the TaskRunner callbacks; progress from the worker thread goes through an
internal signal, so its project check also runs on the GUI thread.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import QCoreApplication, QObject, Signal

from hmet_analyzer.app.controllers._qt_emit import safe_emit
from hmet_analyzer.app.workers.task_runner import TaskRunner
from hmet_analyzer.application.dto.aoi import PhotoModelStatusView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.aoi_port import AOIPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.logging.logger import log_event

# Progress of one training run: training fills 0-90 and the preview 90-100.
TRAIN_PROGRESS_SHARE = 90
_CANCELLED_CODE = "JOB_CANCELLED"


@dataclass
class _Outcome:
    """What one task reports. ``kind`` is the operation the UI should see (a failed preview is "preview")."""

    kind: str
    state: str  # "finished" | "failed" | "cancelled"
    status: Optional[PhotoModelStatusView] = None
    error: Optional[UserError] = None


class _Task:
    """One running task. ``stale`` is set when its result must no longer reach the UI."""

    def __init__(self, task_id: str, kind: str, project_id: str, cancellation: CancellationPort) -> None:
        self.task_id = task_id
        self.kind = kind
        self.project_id = project_id
        self.cancellation = cancellation
        self.stale = False
        self.outcome: Optional[_Outcome] = None


def _as_user_error(error: BaseException) -> UserError:
    if isinstance(error, UserError):
        return error
    return UserError(
        code="PHOTO_MODEL_FAILED",
        title=QCoreApplication.translate("PhotoModelController", "Photo model failed"),
        message=str(error),
        retryable=False,
    )


def _scaled(done: int, total: int, start: int, end: int) -> int:
    fraction = min(1.0, max(0.0, int(done) / max(1, int(total))))
    return int(round(start + (end - start) * fraction))


class PhotoModelController(QObject):
    """Runs photo-model operations in the background and reports them through signals."""

    status_ready = Signal(object)  # PhotoModelStatusView
    operation_started = Signal(str)  # kind: "train" | "preview" | "confirm" | "discard"
    progress_changed = Signal(int, str)  # percent 0-100, stage text
    operation_finished = Signal(str, object)  # kind, PhotoModelStatusView | None
    operation_failed = Signal(str, object, object)  # kind, UserError, status | None
    operation_cancelled = Signal(str, object)  # kind, status | None
    busy_changed = Signal(bool)
    _progress_relay = Signal(object, int, str)  # internal: (task, percent, stage) from the worker thread

    def __init__(
        self,
        port: AOIPort,
        task_runner: TaskRunner,
        parent: Optional[QObject] = None,
        *,
        cancellation_factory: Callable[[], CancellationPort],
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._task_runner = task_runner
        self._cancellation_factory = cancellation_factory
        self._project_id: Optional[str] = None
        self._task: Optional[_Task] = None
        # The newest status request waiting for a stale task to end; an older one is replaced.
        self._pending_status: Optional[tuple[str, Optional[tuple[str, ...]]]] = None
        self._shutting_down = False
        self._progress_relay.connect(self._on_progress_relayed)

    # ------------------------------------------------------------------ state

    def update_port(self, port: AOIPort) -> None:
        """Use the port of the project that was just opened."""
        self._port = port

    def set_active_project(self, project_id: Optional[str]) -> None:
        """Switching projects cancels the running task and drops its late results."""
        new_project = str(project_id or "").strip() or None
        if new_project == self._project_id:
            return
        self._project_id = new_project
        task = self._task
        if task is not None and task.project_id != new_project:
            task.stale = True
            task.cancellation.request_cancel()
        if self._pending_status is not None and self._pending_status[0] != new_project:
            self._pending_status = None

    def is_busy(self) -> bool:
        return self._task is not None

    def cancel(self) -> None:
        """Ask the running task to stop. The controller stays busy until it has ended."""
        task = self._task
        if task is not None:
            task.cancellation.request_cancel()

    def shutdown(self) -> None:
        """Request cancellation and stop emitting. Does not wait for the worker."""
        self._shutting_down = True
        self._pending_status = None
        task = self._task
        if task is not None:
            task.stale = True
            task.cancellation.request_cancel()

    # ------------------------------------------------------------- operations

    def check_status(self, project_id: str, aoi_ids: Optional[Sequence[str]] = None) -> None:
        """Read the photo model status. A newer check replaces an older one that is still queued or running."""
        if self._shutting_down:
            return
        request = (str(project_id), None if aoi_ids is None else tuple(str(v) for v in aoi_ids))
        if not self._accepts_project(request[0]):
            safe_emit(self, self.operation_failed, "status", self._project_mismatch_error(), None)
            return
        task = self._task
        if task is None:
            self._submit("status", request[0], self._port, lambda t, port: self._work_status(port, request[0], request[1]))
        elif task.kind == "status" or task.stale:
            if task.kind == "status":
                task.stale = True
            self._pending_status = request
        else:
            safe_emit(self, self.operation_failed, "status", self._busy_error(), None)

    def train(
        self,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
        recording_id: str,
        analysis_source_id: str,
        *,
        assume_no_overlap: bool,
    ) -> None:
        """Train, then build the preview, then read the status: one task, progress 0-100."""
        if not str(recording_id or "").strip():
            safe_emit(self, self.operation_failed, "train", self._no_recording_error(), None)
            return
        self._start_operation(
            "train",
            project_id,
            lambda task, port: self._work_train(
                task, port, project_id, aoi_ids, recording_id, analysis_source_id, assume_no_overlap
            ),
        )

    def rebuild_preview(
        self,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
        revision_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> None:
        """Build the preview of a pending revision again. Never trains."""
        if not str(recording_id or "").strip():
            safe_emit(self, self.operation_failed, "preview", self._no_recording_error(), None)
            return
        self._start_operation(
            "preview",
            project_id,
            lambda task, port: self._work_preview(
                task, port, project_id, aoi_ids, revision_id, recording_id, analysis_source_id
            ),
        )

    def confirm(self, project_id: str, aoi_ids: Optional[Sequence[str]], revision_id: str) -> None:
        self._start_operation(
            "confirm",
            project_id,
            lambda task, port: self._work_simple(
                task, port, "confirm", project_id, aoi_ids,
                lambda: port.confirm_photo_model(project_id, revision_id),
            ),
        )

    def discard(self, project_id: str, aoi_ids: Optional[Sequence[str]], revision_id: str) -> None:
        self._start_operation(
            "discard",
            project_id,
            lambda task, port: self._work_simple(
                task, port, "discard", project_id, aoi_ids,
                lambda: port.discard_photo_model(project_id, revision_id),
            ),
        )

    # ----------------------------------------------------------- task plumbing

    def _accepts_project(self, project_id: str) -> bool:
        """The first project that starts work becomes the active one; any other project is refused."""
        if self._project_id is None:
            self._project_id = project_id
        return project_id == self._project_id

    def _start_operation(self, kind: str, project_id: str, work: Callable[[_Task], _Outcome]) -> None:
        if self._shutting_down:
            return
        if not self._accepts_project(str(project_id)):
            safe_emit(self, self.operation_failed, kind, self._project_mismatch_error(), None)
            return
        if self._task is not None:
            safe_emit(self, self.operation_failed, kind, self._busy_error(), None)
            return
        self._submit(kind, str(project_id), self._port, work)

    def _submit(
        self,
        kind: str,
        project_id: str,
        port: AOIPort,
        work: Callable[[_Task, AOIPort], _Outcome],
    ) -> None:
        """Start a task. ``port`` is the port of the project at this moment; every call of the task uses it."""
        task = _Task(f"photo_model_{kind}_{uuid.uuid4().hex[:8]}", kind, project_id, self._cancellation_factory())
        self._task = task
        safe_emit(self, self.busy_changed, True)
        if kind != "status":
            safe_emit(self, self.operation_started, kind)

        def run() -> _Outcome:
            outcome = work(task, port)
            task.outcome = outcome  # kept even if the worker reports "cancelled" afterwards
            return outcome

        try:
            self._task_runner.submit(
                run,
                task_id=task.task_id,
                cancellation=task.cancellation,
                on_succeeded=lambda _tid, _result: self._finish(task),
                on_failed=lambda _tid, error: self._finish(task, _Outcome(kind, "failed", error=_as_user_error(error))),
                on_cancelled=lambda _tid: self._finish(task),
            )
        except Exception as error:  # the pool refused the task: nothing is running
            if self._task is task:
                self._task = None
            safe_emit(self, self.busy_changed, False)
            safe_emit(self, self.operation_failed, kind, _as_user_error(error), None)

    def _finish(self, task: _Task, fallback: Optional[_Outcome] = None) -> None:
        if self._task is task:
            self._task = None
        outcome = task.outcome or fallback or _Outcome(task.kind, "cancelled")
        if not task.stale and not self._shutting_down and task.project_id == self._project_id:
            self._emit_outcome(outcome)
        safe_emit(self, self.busy_changed, False)
        self._start_pending_status()

    def _start_pending_status(self) -> None:
        if self._shutting_down or self._task is not None or self._pending_status is None:
            return
        project_id, aoi_ids = self._pending_status
        self._pending_status = None
        if project_id == self._project_id:
            self._submit("status", project_id, self._port, lambda t, port: self._work_status(port, project_id, aoi_ids))

    def _emit_outcome(self, outcome: _Outcome) -> None:
        if outcome.kind == "status":
            if outcome.error is not None:
                safe_emit(self, self.operation_failed, "status", outcome.error, None)
            elif outcome.status is not None:
                safe_emit(self, self.status_ready, outcome.status)
            return
        if outcome.state == "finished":
            safe_emit(self, self.operation_finished, outcome.kind, outcome.status)
        elif outcome.state == "failed":
            safe_emit(self, self.operation_failed, outcome.kind, outcome.error, outcome.status)
        else:
            safe_emit(self, self.operation_cancelled, outcome.kind, outcome.status)

    # ----------------------------------------------------------- worker side

    def _relay_progress(self, task: _Task, percent: int, stage: Any) -> None:
        self._progress_relay.emit(task, int(percent), str(stage))

    def _on_progress_relayed(self, task: _Task, percent: int, stage: str) -> None:
        if task is not self._task or task.stale or self._shutting_down:
            return
        safe_emit(self, self.progress_changed, percent, stage)

    def _read_status(
        self, port: AOIPort, project_id: str, aoi_ids: Optional[Sequence[str]]
    ) -> Optional[PhotoModelStatusView]:
        """Status after an operation. A failure here is logged and must not hide the operation's result."""
        try:
            return port.get_photo_model_status(project_id, aoi_ids)
        except Exception as error:  # noqa: BLE001 - reported as "no status"
            log_event(
                "photo_model.status_unavailable",
                "Photo model status could not be read after an operation",
                level="WARNING",
                project_id=project_id,
                error=error,
            )
            return None

    def _error_outcome(
        self,
        task: _Task,
        port: AOIPort,
        kind: str,
        error: BaseException,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
    ) -> _Outcome:
        user_error = _as_user_error(error)
        # The Bridge error mapper writes the Core error code into UserError.code ("JOB_CANCELLED").
        cancelled = user_error.code == _CANCELLED_CODE or task.cancellation.is_cancel_requested()
        status = self._read_status(port, project_id, aoi_ids)
        if cancelled:
            return _Outcome(kind, "cancelled", status=status)
        return _Outcome(kind, "failed", status=status, error=user_error)

    def _work_status(self, port: AOIPort, project_id: str, aoi_ids: Optional[Sequence[str]]) -> _Outcome:
        try:
            status = port.get_photo_model_status(project_id, aoi_ids)
        except Exception as error:  # noqa: BLE001 - reported as an operation failure
            return _Outcome("status", "failed", error=_as_user_error(error))
        return _Outcome("status", "finished", status=status)

    def _work_simple(
        self,
        task: _Task,
        port: AOIPort,
        kind: str,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
        action: Callable[[], None],
    ) -> _Outcome:
        try:
            action()
        except Exception as error:  # noqa: BLE001 - classified below
            return self._error_outcome(task, port, kind, error, project_id, aoi_ids)
        return _Outcome(kind, "finished", status=self._read_status(port, project_id, aoi_ids))

    def _work_preview(
        self,
        task: _Task,
        port: AOIPort,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
        revision_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> _Outcome:
        try:
            port.build_photo_model_preview(
                project_id,
                revision_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                progress=lambda done, total, stage: self._relay_progress(
                    task, _scaled(done, total, 0, 100), stage
                ),
                cancellation=task.cancellation,
            )
        except Exception as error:  # noqa: BLE001 - classified below
            return self._error_outcome(task, port, "preview", error, project_id, aoi_ids)
        return _Outcome("preview", "finished", status=self._read_status(port, project_id, aoi_ids))

    def _work_train(
        self,
        task: _Task,
        port: AOIPort,
        project_id: str,
        aoi_ids: Optional[Sequence[str]],
        recording_id: str,
        analysis_source_id: str,
        assume_no_overlap: bool,
    ) -> _Outcome:
        try:
            revision_id = port.train_photo_model(
                project_id,
                assume_no_overlap=assume_no_overlap,
                progress=lambda done, total, stage: self._relay_progress(
                    task, _scaled(done, total, 0, TRAIN_PROGRESS_SHARE), stage
                ),
                cancellation=task.cancellation,
            )
        except Exception as error:  # noqa: BLE001 - classified below
            return self._error_outcome(task, port, "train", error, project_id, aoi_ids)

        # The trained revision now exists. A preview failure keeps it as pending; it is never trained again.
        try:
            port.build_photo_model_preview(
                project_id,
                revision_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                progress=lambda done, total, stage: self._relay_progress(
                    task, _scaled(done, total, TRAIN_PROGRESS_SHARE, 100), stage
                ),
                cancellation=task.cancellation,
            )
        except Exception as error:  # noqa: BLE001 - classified below
            return self._error_outcome(task, port, "preview", error, project_id, aoi_ids)
        return _Outcome("train", "finished", status=self._read_status(port, project_id, aoi_ids))

    # ---------------------------------------------------------------- messages

    def _busy_error(self) -> UserError:
        return UserError(
            code="PHOTO_MODEL_BUSY",
            title=QCoreApplication.translate("PhotoModelController", "Photo model is busy"),
            message=QCoreApplication.translate(
                "PhotoModelController", "Another photo model operation is still running. Wait until it has finished."
            ),
            retryable=True,
        )

    def _no_recording_error(self) -> UserError:
        return UserError(
            code="PHOTO_MODEL_NO_RECORDING",
            title=QCoreApplication.translate("PhotoModelController", "Photo model failed"),
            message=QCoreApplication.translate("PhotoModelController", "No checked recording uses this photo model."),
            retryable=False,
        )

    def _project_mismatch_error(self) -> UserError:
        return UserError(
            code="PHOTO_MODEL_PROJECT_MISMATCH",
            title=QCoreApplication.translate("PhotoModelController", "Photo model is busy"),
            message=QCoreApplication.translate(
                "PhotoModelController", "The photo model belongs to another project. Open that project first."
            ),
            retryable=False,
        )
