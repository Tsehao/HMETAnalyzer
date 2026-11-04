"""Project Controller — Coordinates Project, import, and recording state."""

from __future__ import annotations

from pathlib import Path
from typing import Callable
from uuid import uuid4
from dataclasses import replace

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.project import (
    ImportJobView,
    ProjectEditDraft,
    ProjectEditResult,
    ImportRequest,
    ProjectContext,
    SourceInspectionView,
)
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.data_port import DataPort
from hmet_analyzer.application.ports.import_port import ImportPort
from hmet_analyzer.application.ports.project_port import ProjectPort, ProjectView
from hmet_analyzer.app.state.project_context import ProjectContextManager
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner


class ProjectController(QObject):
    """Bridge between Project GUI pages and application layer ports."""

    project_created = Signal(ProjectView)
    project_opened = Signal(ProjectView)
    project_open_failed = Signal(str, object)
    recordings_updated = Signal(list)
    projects_updated = Signal(list)
    project_deleted = Signal(str)
    inspection_completed = Signal(SourceInspectionView)
    import_completed = Signal(ImportJobView)
    error_occurred = Signal(UserError)
    task_failed = Signal(str, UserError)
    progress_changed = Signal(ProgressView)
    task_state_changed = Signal(str, object)  # task_id, TaskState
    task_cancelled = Signal(str)
    project_edit_completed = Signal(object)

    def __init__(
        self,
        project_port: ProjectPort,
        import_port: ImportPort,
        data_port: DataPort,
        context_mgr: ProjectContextManager | None = None,
        runner: TaskRunner | None = None,
        task_runner: TaskRunner | None = None,
        context_manager: ProjectContextManager | None = None,
        *,
        cancellation_factory: Callable[[], CancellationPort],
    ) -> None:
        super().__init__()
        self.project_port = project_port
        self.import_port = import_port
        self.data_port = data_port
        self.context_mgr = context_mgr or context_manager or ProjectContextManager()
        self.runner = runner or task_runner or TaskRunner()
        self._cancellation_factory = cancellation_factory
        self._task_handles: dict[str, TaskHandle] = {}
        self._last_import_request: ImportRequest | None = None
        self._last_active_recordings: dict[str, str] = {}
        self._open_generation = 0
        self._cached_projects: list[ProjectView] | None = None
        self._list_projects_seq: int = 0
        self._list_projects_inflight: bool = False

    @property
    def cached_projects(self) -> list[ProjectView] | None:
        if self._cached_projects is None:
            return None
        return list(self._cached_projects)

    def invalidate_projects_cache(self) -> None:
        self._cached_projects = None
        self._list_projects_seq += 1
        self._list_projects_inflight = False

    def create_project(self, name: str, description: str | None = None) -> ProjectView:
        try:
            prj = self.project_port.create_project(name, description)
            self.invalidate_projects_cache()
            ctx = ProjectContext(project_id=prj.project_id, name=prj.name, recording_id=None)
            self.context_mgr.set_context(ctx)
            self.project_created.emit(prj)
            return prj
        except UserError as e:
            self.error_occurred.emit(e)
            raise

    def open_project(self, project_id: str) -> None:
        """Open a project synchronously for compatibility and unit callers.

        The heavier Analysis-context refresh is scheduled by the bootstrap
        after this metadata operation.  Keeping this small synchronous API
        avoids changing the controller contract for import and test flows
        that deliberately inspect the context directly.
        """
        self._open_generation += 1
        try:
            snapshot = self._read_project_snapshot(project_id)
            self._apply_project_snapshot(snapshot)
        except UserError as e:
            self.error_occurred.emit(e)

    def open_project_async(self, project_id: str) -> TaskHandle:
        """Load project metadata and recordings without blocking Qt's GUI thread."""
        self._open_generation += 1
        generation = self._open_generation
        task_id = f"open_project_{project_id}_{uuid4().hex}"

        def _succeeded(tid: str, snapshot) -> None:
            self._finish_task(tid, TaskState.SUCCEEDED)
            if generation != self._open_generation:
                return
            self._apply_project_snapshot(snapshot)

        def _failed(tid: str, error: UserError) -> None:
            self._finish_task(tid, TaskState.FAILED)
            if generation != self._open_generation:
                return
            self.project_open_failed.emit(tid, error)
            self.task_failed.emit(tid, error)
            self.error_occurred.emit(error)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            lambda: self._read_project_snapshot(project_id),
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
        )
        self._task_handles[task_id] = handle
        return handle

    def _read_project_snapshot(self, project_id: str):
        prj = self.project_port.get_project(project_id)
        list_lightweight = getattr(self.data_port, "list_recordings_lightweight", None)
        if callable(list_lightweight):
            recs = list_lightweight(project_id)
        else:
            recs = self.data_port.list_recordings(project_id)
        rec_id = self._resolve_active_recording(project_id, recs, prj)

        data_version = None
        if rec_id is not None:
            # First check if the active recording in recs already carries data_version
            active_rec = next((r for r in recs if getattr(r, "recording_id", None) == rec_id), None)
            if active_rec is not None and getattr(active_rec, "data_version", None):
                data_version = active_rec.data_version
            else:
                getter = getattr(self.data_port, "get_recording_detail", None)
                if getter is not None:
                    try:
                        rec_detail = getter(project_id, rec_id)
                        data_version = getattr(rec_detail, "data_version", None)
                    except Exception:
                        pass

        return prj, recs, ProjectContext(
            project_id=prj.project_id,
            name=prj.name,
            recording_id=rec_id,
            data_version=data_version,
        )


    def _apply_project_snapshot(self, snapshot) -> None:
        prj, recs, context = snapshot
        if self._cached_projects is not None:
            updated = False
            next_cached: list[ProjectView] = []
            for item in self._cached_projects:
                if item.project_id == prj.project_id:
                    next_cached.append(prj)
                    updated = True
                else:
                    next_cached.append(item)
            if not updated:
                next_cached.append(prj)
            self._cached_projects = next_cached
        self.context_mgr.set_context(context)
        self.project_opened.emit(prj)
        self.recordings_updated.emit(recs)

    def rename_project(self, project_id: str, new_name: str) -> None:
        """Rename a project and refresh the project list."""
        def work():
            return self.project_port.update_project(project_id, name=new_name)

        self.runner.submit(
            work,
            task_id=f"rename_project_{project_id}",
            on_succeeded=lambda _tid, _res: self.list_projects(),
            on_failed=lambda _tid, error: self._failed(error.message if hasattr(error, "message") else str(error)),
        )

    def update_project(self, project_id: str, name: str | None = None, description: str | None = None) -> None:
        """Update a project's name or description and refresh the project list."""
        def work():
            return self.project_port.update_project(project_id, name=name, description=description)

        self.runner.submit(
            work,
            task_id=f"update_project_{project_id}",
            on_succeeded=lambda _tid, _res: self.list_projects(),
            on_failed=lambda _tid, error: self._failed(error.message if hasattr(error, "message") else str(error)),
        )

    def apply_project_edit(self, draft: ProjectEditDraft) -> TaskHandle:
        """Update metadata and, when requested, move only the selected project."""
        task_id = f"edit_project_{draft.project_id}_{uuid4().hex}"

        def _fn() -> ProjectEditResult:
            self.project_port.update_project(
                draft.project_id,
                name=draft.name,
                description=draft.description,
            )
            if draft.destination_workspace_root.resolve() == draft.current_workspace_root.resolve():
                return ProjectEditResult(
                    project_id=draft.project_id,
                    workspace_root=draft.current_workspace_root.resolve(),
                    moved=False,
                )
            receipt = self.project_port.move_project(
                draft.project_id,
                draft.destination_workspace_root,
            )
            return ProjectEditResult(
                project_id=receipt.project_id,
                workspace_root=receipt.new_workspace_root.resolve(),
                moved=True,
            )

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=self._project_edit_succeeded,
            on_failed=self._task_failed,
            on_cancelled=self._task_was_cancelled,
        )
        self._task_handles[task_id] = handle
        return handle

    def delete_project(self, project_id: str) -> None:
        """Delete one complete project package, then reconcile active UI state."""
        project_id = str(project_id).strip()
        if not project_id:
            self.error_occurred.emit(UserError(
                code="PROJECT_ID_REQUIRED",
                title="无法删除项目",
                message="项目 ID 为空，请刷新项目列表后重试。",
                retryable=True,
            ))
            return

        task_id = f"delete_project_{project_id}_{uuid4().hex}"

        def work():
            return self.project_port.delete_project(project_id)

        def _succeeded(tid: str, _result: object) -> None:
            self._finish_task(tid, TaskState.SUCCEEDED)
            self._last_active_recordings.pop(project_id, None)
            current = self.context_mgr.current_context
            if current is not None and current.project_id == project_id:
                self._open_generation += 1
                self.context_mgr.clear_context(expected_project_id=project_id)
            self.project_deleted.emit(project_id)
            self.list_projects()

        def _failed(tid: str, error: UserError) -> None:
            self._task_failed(tid, error)
            # Re-read the backend even on failure so the visible cards always
            # reflect what remains on disk after a partial filesystem error.
            self.list_projects()

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            work,
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
            on_cancelled=self._task_was_cancelled,
        )
        self._task_handles[task_id] = handle

    def _resolve_active_recording(
        self, project_id: str, recs, project_view: ProjectView | None = None
    ) -> str | None:
        """Pick the active recording deterministically.

        Prefer the in-memory last active recording for this project, then
        the persisted last_active_recording_id from project_view, and finally
        fall back to the newest recording (created_at desc).
        """
        if not recs:
            return None
        last = self._last_active_recordings.get(project_id)
        if last is not None and any(r.recording_id == last for r in recs):
            return last
        if project_view and getattr(project_view, "last_active_recording_id", None):
            persisted = project_view.last_active_recording_id
            if any(r.recording_id == persisted for r in recs):
                self._last_active_recordings[project_id] = persisted
                return persisted
        newest = sorted(
            recs,
            key=lambda r: getattr(r, "created_at_utc", ""),
            reverse=True,
        )
        return newest[0].recording_id

    def select_project(self, project_id: str) -> None:
        self.open_project(project_id)

    def list_projects(self) -> list[ProjectView]:
        try:
            self._list_projects_seq += 1
            self._list_projects_inflight = False
            projects = self.project_port.list_projects()
            self._cached_projects = list(projects)
            self.projects_updated.emit(projects)
            return projects
        except UserError as error:
            self.error_occurred.emit(error)
            return []

    def list_projects_async(self, *, force_refresh: bool = False) -> TaskHandle | None:
        """Refresh the project list asynchronously without blocking the GUI thread."""
        if self._list_projects_inflight and not force_refresh:
            return None
        self._list_projects_seq += 1
        seq = self._list_projects_seq
        self._list_projects_inflight = True
        task_id = f"list_projects_{uuid4().hex}"

        def _succeeded(tid: str, projects: list[ProjectView]) -> None:
            self._task_handles.pop(tid, None)
            if seq != self._list_projects_seq:
                return
            self._list_projects_inflight = False
            self._cached_projects = list(projects)
            self.projects_updated.emit(projects)

        def _failed(tid: str, error: UserError) -> None:
            self._task_handles.pop(tid, None)
            if seq != self._list_projects_seq:
                return
            self._list_projects_inflight = False
            self.error_occurred.emit(error)

        handle = self.runner.submit(
            self.project_port.list_projects,
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
        )
        self._task_handles[task_id] = handle
        return handle

    def select_recording(self, project_id: str, recording_id: str) -> None:
        try:
            detail = self.data_port.get_recording_detail(project_id, recording_id)
            current = self.context_mgr.current_context
            if current is None or current.project_id != project_id:
                return
            self._last_active_recordings[project_id] = recording_id
            setter = getattr(self.project_port, "set_active_recording", None)
            if setter is not None:
                try:
                    setter(project_id, recording_id)
                except Exception:
                    pass

            self.context_mgr.set_context(
                ProjectContext(
                    project_id=current.project_id,
                    name=current.name,
                    recording_id=recording_id,
                    data_version=detail.data_version,
                )
            )
        except UserError as error:
            self.error_occurred.emit(error)

    def inspect_source(self, source_dir: Path, adapter_id: str | None = None) -> TaskHandle:
        task_id = f"inspect_{uuid4().hex}"

        def _fn() -> SourceInspectionView:
            return self.import_port.inspect_source(source_dir, adapter_id)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=lambda tid, res: self._inspection_succeeded(tid, res),
            on_failed=self._task_failed,
            on_cancelled=self._task_was_cancelled,
        )
        self._task_handles[task_id] = handle
        return handle

    def start_import(self, request: ImportRequest) -> TaskHandle:
        task_id = f"import_{request.project_id}_{uuid4().hex}"
        cancellation = self._cancellation_factory()
        self._last_import_request = request

        def _fn() -> ImportJobView:
            def _progress_for_task(view: ProgressView) -> None:
                self.progress_changed.emit(replace(view, task_id=task_id))

            return self.import_port.start_import(
                request,
                _progress_for_task,
                cancellation,
            )

        def _on_success(tid: str, job_view: ImportJobView):
            if job_view.state is TaskState.CANCELLED:
                self._task_was_cancelled(tid)
                return
            if job_view.state is TaskState.FAILED:
                error = job_view.error or UserError(
                    code="IMPORT_FAILED",
                    title="导入失败",
                    message="导入任务未成功完成。",
                    retryable=True,
                )
                self._task_failed(tid, error)
                return
            self.invalidate_projects_cache()
            if job_view.recording_id and self.context_mgr.current_context:
                curr = self.context_mgr.current_context
                self._last_active_recordings[curr.project_id] = job_view.recording_id
                new_ctx = ProjectContext(
                    project_id=curr.project_id,
                    name=curr.name,
                    recording_id=job_view.recording_id,
                )
                self.context_mgr.set_context(new_ctx)
                self.refresh_recordings(curr.project_id)
            self._finish_task(tid, TaskState.SUCCEEDED)
            self.import_completed.emit(job_view)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=_on_success,
            on_failed=self._task_failed,
            on_cancelled=self._task_was_cancelled,
        )
        self._task_handles[task_id] = handle
        return handle

    def refresh_recordings(self, project_id: str) -> None:
        try:
            recs = self.data_port.list_recordings(project_id)
            self.recordings_updated.emit(recs)
        except UserError as e:
            self.error_occurred.emit(e)

    def cancel_task(self, task_id: str) -> None:
        handle = self._task_handles.get(task_id)
        if handle is not None:
            self.task_state_changed.emit(task_id, TaskState.CANCELLING)
            handle.cancel()

    def retry_import(self) -> TaskHandle | None:
        if self._last_import_request is None:
            return None
        return self.start_import(self._last_import_request)

    def _inspection_succeeded(self, task_id: str, result: SourceInspectionView) -> None:
        self._finish_task(task_id, TaskState.SUCCEEDED)
        self.inspection_completed.emit(result)

    def _project_edit_succeeded(self, task_id: str, result: ProjectEditResult) -> None:
        self.invalidate_projects_cache()
        self._finish_task(task_id, TaskState.SUCCEEDED)
        self.project_edit_completed.emit(result)

    def _task_failed(self, task_id: str, error: UserError) -> None:
        self._finish_task(task_id, TaskState.FAILED)
        self.task_failed.emit(task_id, error)
        self.error_occurred.emit(error)

    def _task_was_cancelled(self, task_id: str) -> None:
        self._finish_task(task_id, TaskState.CANCELLED)
        self.task_cancelled.emit(task_id)

    def _finish_task(self, task_id: str, state: TaskState) -> None:
        self._task_handles.pop(task_id, None)
        self.task_state_changed.emit(task_id, state)
