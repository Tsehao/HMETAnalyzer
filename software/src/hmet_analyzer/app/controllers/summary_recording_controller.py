"""Async orchestration for Summary recording management.

The Summary page emits intents only.  This controller keeps source catalog
reads, deletion previews/commands, and bounded import discovery on the
application side of the UI boundary and exposes immutable DTOs back to the
page.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.dto.summary_recording import (
    AnalysisSourceArtifactInventoryView,
    ImportRecordingDiscoveryView,
    RecordingDeletionPreviewView,
    RecordingDeletionReceiptView,
    SummaryRecordingsView,
)
from hmet_analyzer.application.ports.import_port import ImportPort
from hmet_analyzer.application.ports.recording_management_port import (
    RecordingManagementPort,
)
from hmet_analyzer.application.ports.summary_recording_port import SummaryRecordingPort
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner


class SummaryRecordingController(QObject):
    """Run Summary reads and management commands without blocking Qt."""

    summary_loaded = Signal(object)
    discovery_loaded = Signal(object)
    deletion_preview_loaded = Signal(str, object)
    source_artifact_inventory_loaded = Signal(str, str, object)
    project_trash_loaded = Signal(object)
    project_trash_failed = Signal(str, object)
    recording_restored = Signal(object)
    recording_restore_failed = Signal(str, object)
    operation_started = Signal(str, str)
    operation_succeeded = Signal(str, object)
    operation_failed = Signal(str, object)
    task_state_changed = Signal(str, object)
    error_occurred = Signal(object)

    def __init__(
        self,
        summary_port: SummaryRecordingPort,
        management_port: RecordingManagementPort,
        import_port: ImportPort,
        task_runner: TaskRunner,
    ) -> None:
        super().__init__()
        self._summary_port = summary_port
        self._management_port = management_port
        self._import_port = import_port
        self._runner = task_runner
        self._project_id: str | None = None
        self._generation = 0
        self._source_inventory_generation = 0
        self._handles: dict[str, TaskHandle] = {}
        # Running preview reads by (project, recording, port object): the generation
        # of the newest request that arrived meanwhile, or None.
        self._preview_reads: dict[tuple[str, str, object], int | None] = {}
        self._preview_handles: dict[tuple[str, str, object], TaskHandle] = {}

    def update_ports(
        self,
        summary_port: SummaryRecordingPort,
        management_port: RecordingManagementPort,
        import_port: ImportPort,
    ) -> None:
        """Rebind the controller when the active workspace changes."""

        self._summary_port = summary_port
        self._management_port = management_port
        self._import_port = import_port
        self._generation += 1
        self._source_inventory_generation += 1

    def load(self, project_id: str) -> TaskHandle:
        requested_project_id = str(project_id)
        self._project_id = requested_project_id
        self._generation += 1
        self._source_inventory_generation += 1
        generation = self._generation
        task_id = f"summary_recordings_{uuid4().hex}"

        def succeeded(tid: str, result: SummaryRecordingsView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            if generation == self._generation and result.project_id == requested_project_id:
                self.summary_loaded.emit(result)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            if generation != self._generation:
                return
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._summary_port.list_summary_recordings(requested_project_id),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    refresh = load

    def load_deletion_preview(self, project_id: str, recording_id: str) -> TaskHandle:
        """Read one preview; never run the same read twice at the same time.

        A request that arrives during a read is answered by one more read that
        starts afterwards. It reuses the index when nothing changed, and it
        still notices files that changed during the first read. Reusing the
        first result instead could leave the panel loading forever, because a
        summary reload in between makes that result out of date.
        """
        requested_project_id = str(project_id)
        requested_recording_id = str(recording_id)
        generation = self._generation
        # The port is part of the key: another workspace never waits for this one.
        port = self._management_port
        key = (requested_project_id, requested_recording_id, port)
        if key in self._preview_reads and key in self._preview_handles:
            self._preview_reads[key] = generation
            return self._preview_handles[key]
        task_id = f"summary_deletion_preview_{uuid4().hex}"

        def read_again() -> bool:
            """End this read; True when a newer request takes over."""
            self._preview_handles.pop(key, None)
            waiting = self._preview_reads.pop(key, None)
            if waiting is None or waiting != self._generation or port is not self._management_port:
                return False
            self.load_deletion_preview(requested_project_id, requested_recording_id)
            return True

        def cancelled(tid: str) -> None:
            self._finish(tid, TaskState.CANCELLED)
            read_again()

        def succeeded(tid: str, result: RecordingDeletionPreviewView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            if read_again():
                return
            if (
                generation == self._generation
                and result.project_id == requested_project_id
                and result.recording_id == requested_recording_id
            ):
                self.deletion_preview_loaded.emit(requested_recording_id, result)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            if read_again() or generation != self._generation:
                return
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        self._preview_reads[key] = None
        try:
            handle = self._runner.submit(
                lambda: port.get_recording_deletion_preview(
                    requested_project_id, requested_recording_id
                ),
                task_id=task_id,
                on_succeeded=succeeded,
                on_failed=failed,
                on_cancelled=cancelled,
            )
        except Exception:
            self._preview_reads.pop(key, None)
            raise
        self._handles[task_id] = handle
        if key in self._preview_reads:  # still running (a runner may finish at once)
            self._preview_handles[key] = handle
        return handle

    def load_source_artifact_inventory(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ) -> TaskHandle:
        requested_project_id = str(project_id)
        requested_recording_id = str(recording_id)
        requested_source_id = str(analysis_source_id)
        generation = self._generation
        self._source_inventory_generation += 1
        source_inventory_generation = self._source_inventory_generation
        task_id = f"summary_source_artifact_inventory_{uuid4().hex}"

        def succeeded(tid: str, result: AnalysisSourceArtifactInventoryView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            if (
                generation == self._generation
                and source_inventory_generation == self._source_inventory_generation
                and result.project_id == requested_project_id
                and result.recording_id == requested_recording_id
                and result.analysis_source_id == requested_source_id
            ):
                self.source_artifact_inventory_loaded.emit(
                    requested_recording_id,
                    requested_source_id,
                    result,
                )

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            if generation != self._generation:
                return
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.get_source_artifact_inventory(
                requested_project_id,
                requested_recording_id,
                requested_source_id,
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def delete_source_artifacts(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        artifact_ids: tuple[str, ...],
        confirmation_token: str,
    ) -> TaskHandle:
        requested_project_id = str(project_id)
        requested_recording_id = str(recording_id)
        requested_source_id = str(analysis_source_id)
        requested_artifact_ids = tuple(str(value) for value in artifact_ids)
        task_id = f"summary_delete_artifacts_{uuid4().hex}"
        self.operation_started.emit(task_id, "delete_source_artifacts")

        def succeeded(tid: str, result: RecordingDeletionReceiptView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.operation_succeeded.emit(tid, result)
            # Keep the management dialog open and refresh the selected source's
            # inventory so the operator can remove another explicitly owned run.
            self.load(requested_project_id)
            self.load_source_artifact_inventory(
                requested_project_id,
                requested_recording_id,
                requested_source_id,
            )

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.delete_source_artifacts(
                requested_project_id,
                requested_recording_id,
                requested_source_id,
                requested_artifact_ids,
                confirmation_token,
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def delete_sources(
        self,
        project_id: str,
        recording_id: str,
        source_ids: tuple[str, ...],
        *,
        cascade_source_artifacts: bool = False,
    ) -> TaskHandle:
        task_id = f"summary_delete_sources_{uuid4().hex}"
        self.operation_started.emit(task_id, "delete_sources")

        def succeeded(tid: str, result: RecordingDeletionReceiptView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.operation_succeeded.emit(tid, result)
            self.load(project_id)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.delete_analysis_sources(
                project_id,
                recording_id,
                source_ids,
                cascade_source_artifacts=cascade_source_artifacts,
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def delete_recording(
        self,
        project_id: str,
        recording_id: str,
        confirmation_token: str,
    ) -> TaskHandle:
        task_id = f"summary_delete_recording_{uuid4().hex}"
        self.operation_started.emit(task_id, "delete_recording")

        def succeeded(tid: str, result: RecordingDeletionReceiptView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.operation_succeeded.emit(tid, result)
            self.load(project_id)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.delete_recording(
                project_id, recording_id, confirmation_token
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def empty_project_trash(
        self,
        project_id: str,
        recording_id: str,
        confirmation_token: str,
    ) -> TaskHandle:
        """Permanently purge only the active project's recoverable trash."""

        requested_project_id = str(project_id)
        requested_recording_id = str(recording_id)
        task_id = f"summary_empty_project_trash_{uuid4().hex}"
        self.operation_started.emit(task_id, "empty_project_trash")

        def succeeded(tid: str, result: RecordingDeletionReceiptView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.operation_succeeded.emit(tid, result)
            self.load(requested_project_id)
            self.load_deletion_preview(requested_project_id, requested_recording_id)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.empty_project_trash(
                requested_project_id,
                confirmation_token,
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def load_project_trash(self, project_id: str) -> TaskHandle:
        """Read restorable recordings without touching the summary error path."""

        requested_project_id = str(project_id)
        task_id = f"summary_project_trash_{uuid4().hex}"

        def succeeded(tid: str, result) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            if requested_project_id == self._project_id:
                self.project_trash_loaded.emit(result)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            if requested_project_id == self._project_id:
                self.project_trash_failed.emit(requested_project_id, error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.list_project_trash(requested_project_id),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def restore_recording(
        self,
        project_id: str,
        trash_id: str,
        recording_id: str,
    ) -> TaskHandle:
        requested_project_id = str(project_id)
        requested_recording_id = str(recording_id)
        task_id = f"summary_restore_recording_{uuid4().hex}"

        def succeeded(tid: str, result: RecordingDeletionReceiptView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.recording_restored.emit(result)
            self.load(requested_project_id)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.recording_restore_failed.emit(requested_recording_id, error)
            self.load_project_trash(requested_project_id)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._management_port.restore_recording(
                requested_project_id,
                str(trash_id),
                requested_recording_id,
            ),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def discover_import_recordings(
        self,
        selection_root: Path,
        adapter_id: str | None = None,
    ) -> TaskHandle:
        task_id = f"summary_discover_import_{uuid4().hex}"

        def succeeded(tid: str, result: ImportRecordingDiscoveryView) -> None:
            self._finish(tid, TaskState.SUCCEEDED)
            self.discovery_loaded.emit(result)

        def failed(tid: str, error: object) -> None:
            self._finish(tid, TaskState.FAILED)
            self.operation_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self._runner.submit(
            lambda: self._import_port.discover_import_recordings(selection_root, adapter_id),
            task_id=task_id,
            on_succeeded=succeeded,
            on_failed=failed,
        )
        self._handles[task_id] = handle
        return handle

    def cancel(self, task_id: str) -> bool:
        handle = self._handles.get(task_id)
        if handle is None:
            return False
        handle.cancel()
        self.task_state_changed.emit(task_id, TaskState.CANCELLING)
        return True

    def _finish(self, task_id: str, state: TaskState) -> None:
        self._handles.pop(task_id, None)
        self.task_state_changed.emit(task_id, state)
