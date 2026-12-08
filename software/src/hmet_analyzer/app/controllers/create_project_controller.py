"""Two-stage create-project workflow controller."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Signal

from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.dto.project import (
    BatchImportItemResult,
    BatchImportSummaryView,
    BatchSourceCheckView,
    CreateProjectDraft,
    ImportRequest,
    SourceInspectionView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.import_port import ImportPort
from hmet_analyzer.application.ports.project_port import ProjectPort
from hmet_analyzer.application.services.batch_source_inspector import BatchSourceInspector
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication

logger = logging.getLogger(__name__)


BackendFactory = Callable[[object], tuple[ProjectPort, ImportPort]]

class CreateProjectController(QObject):
    quick_check_completed = Signal(object, object)
    progress_changed = Signal(str, float)
    batch_completed = Signal(object, object)
    batch_cancelled = Signal(str)
    error_occurred = Signal(str)
    state_changed = Signal(str)

    def __init__(
        self,
        quick_import_port: ImportPort,
        backend_factory: BackendFactory,
        task_runner: TaskRunner,
        cancellation_factory: Callable[[], CancellationPort],
    ) -> None:
        super().__init__()
        self._quick_import_port = quick_import_port
        self._backend_factory = backend_factory
        self._runner = task_runner
        self._cancellation_factory = cancellation_factory
        # operation_id -> TaskHandle for cancellation
        self._operations: dict[str, TaskHandle] = {}

    @property
    def quick_import_port(self) -> ImportPort:
        return self._quick_import_port

    def update_quick_import_port(self, port: ImportPort) -> None:
        self._quick_import_port = port

    # ------------------------------------------------------------------
    # Operation lifecycle
    # ------------------------------------------------------------------

    def cancel_operation(self, operation_id: str) -> None:
        """Cancel a running batch import operation."""
        handle = self._operations.get(operation_id)
        if handle is not None:
            handle.cancel()

    def _register_operation(self, operation_id: str, handle: TaskHandle) -> None:
        self._operations[operation_id] = handle

    def _deregister_operation(self, operation_id: str) -> None:
        self._operations.pop(operation_id, None)

    # ------------------------------------------------------------------
    # Quick check (stage 1)
    # ------------------------------------------------------------------

    def quick_check(self, draft: CreateProjectDraft) -> None:
        self.state_changed.emit("running")

        def work() -> tuple[CreateProjectDraft, BatchSourceCheckView]:
            source = draft.source_parent.resolve()
            preview = BatchSourceInspector(self._quick_import_port).inspect(
                source, draft.adapter_id
            )
            one_selected_recording = (
                len(preview.groups) == 1
                and preview.groups[0].source_dir.resolve() == source
            )
            # Existing-project imports must stay attached to that project's
            # current workspace. Auto-root selection applies only to creating
            # a new project; otherwise a source recheck could rebind the
            # existing project to the recording's parent.
            target = (
                draft.analysis_root.resolve()
                if draft.project_id
                else source.parent if one_selected_recording else source
            )
            resolved_draft = replace(draft, analysis_root=target)
            project_port, import_port = self._backend_factory(target)
            first_eligible = next(
                (group for group in preview.groups if group.import_eligible), None
            )
            if first_eligible is not None:
                # Report a global storage limitation before an existing-name
                # collision can hide the cause of a previous failed attempt.
                try:
                    import_port.preflight_storage(
                        first_eligible.source_dir.resolve(), draft.storage_mode
                    )
                except UserError as error:
                    if not _can_fall_back_to_copy(draft, error):
                        raise
                    # A drive that cannot hold file links (exFAT/FAT32 portable
                    # drives, network shares, no symlink permission) can still
                    # hold a project whose files are copied in.
                    logger.warning(
                        "Relative links unavailable for new project at %s; "
                        "switching the import to copying files: %s",
                        target,
                        error.message,
                    )
                    resolved_draft = replace(
                        resolved_draft,
                        storage_mode="copy_all",
                        storage_fallback_reason=error.message,
                    )
                    import_port.preflight_storage(
                        first_eligible.source_dir.resolve(), "copy_all"
                    )
            name_exists = getattr(project_port, "project_name_exists", None)
            if not draft.project_id and name_exists is not None and name_exists(draft.name):
                raise _project_name_collision(draft.name)
            return resolved_draft, preview

        self._runner.submit(
            work,
            task_id="create_quick_check",
            on_succeeded=lambda _tid, result: self._quick_succeeded(*result),
            on_failed=lambda _tid, error: self._quick_failed(error),
        )

    def _quick_succeeded(
        self, draft: CreateProjectDraft, result: BatchSourceCheckView
    ) -> None:
        self.state_changed.emit("warning" if any(g.status == "warning" for g in result.groups) else "idle")
        self.quick_check_completed.emit(draft, result)

    # ------------------------------------------------------------------
    # Re-check: full V01 inspection between quick check and import
    # ------------------------------------------------------------------

    def recheck_sources(
        self,
        draft: CreateProjectDraft,
        preview: BatchSourceCheckView,
    ) -> tuple[dict[str, SourceInspectionView], dict[str, str]]:
        """Run full V01 inspection on each eligible group.

        Returns inspections and per-group exception text. Groups whose source
        no longer matches or has blocking issues are rejected by the caller.
        """
        results: dict[str, SourceInspectionView] = {}
        errors: dict[str, str] = {}
        for group in preview.groups:
            if not group.import_eligible:
                continue
            try:
                inspection = self._quick_import_port.inspect_source(
                    group.source_dir.resolve(),
                    _resolved_group_adapter_id(draft.adapter_id, group.adapter_id),
                )
                results[group.group_name] = inspection
            except Exception as error:
                logger.exception("Recheck failed for group '%s'", group.group_name)
                errors[group.group_name] = str(
                    getattr(error, "message", None) or error
                )
        return results, errors

    # ------------------------------------------------------------------
    # Batch import (stage 2)
    # ------------------------------------------------------------------

    def start_import(
        self,
        draft: CreateProjectDraft,
        preview: BatchSourceCheckView,
        eligible_override: list | None = None,
        existing_project_id: str | None = None,
    ) -> None:
        self.state_changed.emit("running")
        operation_id = f"batch_{uuid.uuid4().hex}"
        recheck, recheck_errors = self.recheck_sources(draft, preview)

        # Collect groups whose re-inspection failed or was not matched
        recheck_failures: list[str] = []
        recheck_failure_details: dict[str, str] = {}
        eligible_groups = []
        groups_to_check = eligible_override if eligible_override is not None else preview.groups
        for group in groups_to_check:
            if not group.import_eligible:
                continue
            insp = recheck.get(group.group_name)
            if insp is None or not insp.matched or insp.blocking_issues:
                recheck_failures.append(group.group_name)
                issues = [iss.message for iss in insp.blocking_issues] if insp else []
                if group.group_name in recheck_errors:
                    issues.append(recheck_errors[group.group_name])
                if insp and not insp.matched and not issues:
                    issues.append(self.tr("Source format does not match adapter"))
                if not issues:
                    issues.append(self.tr("Inspection failed"))
                recheck_failure_details[group.group_name] = "; ".join(issues)
                logger.warning(
                    "Recheck blocked group '%s': %s",
                    group.group_name,
                    "; ".join(issues),
                )
                continue

            # Verify quick fingerprint hasn't changed if present
            if group.quick_fingerprint:
                curr_fp_parts: list[str] = []
                for name in sorted(group.required_found + group.optional_found):
                    p = group.source_dir / name
                    if p.exists() and p.is_file():
                        try:
                            st = p.stat()
                            curr_fp_parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
                        except OSError:
                            pass
                curr_quick_fp = hashlib.sha256(";".join(curr_fp_parts).encode()).hexdigest() if curr_fp_parts else ""
                if curr_quick_fp != group.quick_fingerprint:
                    recheck_failures.append(group.group_name)
                    recheck_failure_details[group.group_name] = (
                        self.tr("Source files changed since quick inspection.")
                    )
                    logger.warning(
                        "Source files changed since quick check for group '%s'",
                        group.group_name,
                    )
                    continue

            eligible_groups.append(group)

        op_cancellation = self._cancellation_factory()

        def work() -> tuple[object, BatchImportSummaryView]:
            project_port, import_port = self._backend_factory(draft.analysis_root)
            first_eligible = next(iter(eligible_groups), None)
            if first_eligible is not None:
                # The user may leave the preview open while system capability
                # changes. Recheck immediately before project creation; the
                # import service also retains its per-recording safety check.
                import_port.preflight_storage(
                    first_eligible.source_dir.resolve(), draft.storage_mode
                )
            if existing_project_id:
                project = project_port.get_project(existing_project_id)
            else:
                name_exists = getattr(project_port, "project_name_exists", None)
                if name_exists is not None and name_exists(draft.name):
                    raise _project_name_collision(draft.name)
                project = project_port.create_project(draft.name, draft.description or None)
            skipped = [group.group_name for group in preview.groups if not group.import_eligible]
            total = max(len(eligible_groups), 1)
            results: list[BatchImportItemResult] = []
            batch_storage_error: UserError | None = None

            for index, group in enumerate(eligible_groups):
                source_dir = group.source_dir.resolve()
                task_id = f"import_{project.project_id}_{uuid.uuid4().hex}"

                if op_cancellation.is_cancel_requested():
                    results.append(BatchImportItemResult(
                        group_name=group.group_name,
                        source_dir=source_dir,
                        task_id=task_id,
                        state=TaskState.CANCELLED,
                        recording_id=None,
                        error=UserError(
                            code="IMPORT_CANCELLED",
                            title=self.tr("Import cancelled"),
                            message=self.tr("Batch import cancelled before '{group_name}'.").format(group_name=group.group_name),
                            retryable=True,
                        ),
                    ))
                    continue

                if batch_storage_error is not None:
                    blocked_error = UserError(
                        code=batch_storage_error.code,
                        title=self.tr("Import not run"),
                        message=(
                            self.tr("“{group_name}” was not imported: the batch storage check failed on an earlier group, so the remaining imports were stopped. First failure: {message}").format(group_name=group.group_name, message=batch_storage_error.message)
                        ),
                        retryable=batch_storage_error.retryable,
                        technical_detail=batch_storage_error.technical_detail,
                        suggested_action=batch_storage_error.suggested_action,
                    )
                    results.append(BatchImportItemResult(
                        group_name=group.group_name,
                        source_dir=source_dir,
                        task_id=task_id,
                        state=TaskState.FAILED,
                        recording_id=None,
                        error=blocked_error,
                    ))
                    _log_import_failure(
                        group.group_name, source_dir, blocked_error, attempted=False
                    )
                    continue

                group_cancellation = self._cancellation_factory()

                progress_state = {"percent": (index / total) * 100.0}

                def progress(view: ProgressView, *, offset=index, name=group.group_name) -> None:
                    overall = ((offset + view.percent / 100.0) / total) * 100.0
                    overall = max(progress_state["percent"], min(100.0, overall))
                    progress_state["percent"] = overall
                    self.progress_changed.emit(name, overall)

                try:
                    job = import_port.start_import(
                        ImportRequest(
                            project_id=project.project_id,
                            source_dir=source_dir,
                            adapter_id=_resolved_group_adapter_id(
                                draft.adapter_id, group.adapter_id
                            ),
                            recording_label=group.group_name,
                            storage_mode=draft.storage_mode,
                        ),
                        progress,
                        group_cancellation,
                    )

                    if job.state == TaskState.CANCELLED:
                        results.append(BatchImportItemResult(
                            group_name=group.group_name,
                            source_dir=source_dir,
                            task_id=task_id,
                            state=TaskState.CANCELLED,
                            recording_id=job.recording_id,
                            error=job.error,
                        ))
                    elif job.recording_id:
                        results.append(BatchImportItemResult(
                            group_name=group.group_name,
                            source_dir=source_dir,
                            task_id=task_id,
                            state=TaskState.SUCCEEDED,
                            recording_id=job.recording_id,
                            error=None,
                        ))
                    else:
                        job_error = job.error or UserError(
                            code="IMPORT_NO_RECORDING",
                            title=self.tr("Import finished but returned no recording ID"),
                            message=self.tr("Import for '{group_name}' completed but no recording_id was returned.").format(group_name=group.group_name),
                            retryable=True,
                        )
                        results.append(BatchImportItemResult(
                            group_name=group.group_name,
                            source_dir=source_dir,
                            task_id=task_id,
                            state=TaskState.FAILED,
                            recording_id=None,
                            error=job_error,
                        ))
                        _log_import_failure(
                            group.group_name, source_dir, job_error, attempted=True
                        )
                        if job_error.code == "IMPORT_STORAGE_PREFLIGHT_FAILED":
                            batch_storage_error = job_error

                except UserError as exc:
                    _log_import_failure(group.group_name, source_dir, exc, attempted=True)
                    results.append(BatchImportItemResult(
                        group_name=group.group_name,
                        source_dir=source_dir,
                        task_id=task_id,
                        state=TaskState.FAILED,
                        recording_id=None,
                        error=exc,
                    ))
                    if exc.code == "IMPORT_STORAGE_PREFLIGHT_FAILED":
                        batch_storage_error = exc

                except HeadGazeError as exc:
                    mapped = map_v01_error(exc)
                    _log_import_failure(
                        group.group_name, source_dir, mapped, attempted=True
                    )
                    results.append(BatchImportItemResult(
                        group_name=group.group_name,
                        source_dir=source_dir,
                        task_id=task_id,
                        state=TaskState.FAILED,
                        recording_id=None,
                        error=mapped,
                    ))
                    if mapped.code == "IMPORT_STORAGE_PREFLIGHT_FAILED":
                        batch_storage_error = mapped

                except Exception as exc:
                    logger.exception(
                        "Unhandled exception during batch import of group '%s'",
                        group.group_name,
                    )
                    mapped = UserError(
                        code="INTERNAL_ERROR",
                        title=self.tr("Internal error"),
                        message=self.tr("An unexpected error occurred while importing '{group_name}'. Check the application logs for details.").format(group_name=group.group_name),
                        retryable=False,
                        technical_detail=str(exc),
                    )
                    _log_import_failure(
                        group.group_name, source_dir, mapped, attempted=True
                    )
                    results.append(BatchImportItemResult(
                        group_name=group.group_name,
                        source_dir=source_dir,
                        task_id=task_id,
                        state=TaskState.FAILED,
                        recording_id=None,
                        error=mapped,
                    ))

                completed_percent = max(
                    progress_state["percent"], ((index + 1) / total) * 100.0
                )
                progress_state["percent"] = completed_percent
                self.progress_changed.emit(group.group_name, completed_percent)

            return project, BatchImportSummaryView(
                project_id=project.project_id,
                project_name=project.name,
                operation_id=operation_id,
                results=tuple(results),
                skipped_groups=tuple(skipped),
                recheck_failures=tuple(recheck_failures),
                recheck_failure_details=tuple(
                    (name, recheck_failure_details[name])
                    for name in recheck_failures
                    if name in recheck_failure_details
                ),
            )

        handle = self._runner.submit(
            work,
            task_id=f"create_batch_import_{operation_id}",
            cancellation=op_cancellation,
            on_succeeded=lambda _tid, result: self._batch_succeeded(operation_id, *result),
            on_failed=lambda _tid, error: self._operation_failed(operation_id, error),
            on_cancelled=lambda _tid: self._operation_cancelled(operation_id),
        )
        self._register_operation(operation_id, handle)

    def _batch_succeeded(
        self, operation_id: str, project, summary: BatchImportSummaryView
    ) -> None:
        self._deregister_operation(operation_id)
        if summary.all_failed:
            self.state_changed.emit("warning")
        elif summary.failed_groups or summary.skipped_groups or summary.recheck_failures:
            self.state_changed.emit("warning")
        else:
            self.state_changed.emit("idle")
        self.batch_completed.emit(project, summary)

    def _operation_failed(self, operation_id: str, error) -> None:
        self._deregister_operation(operation_id)
        self._failed(error)

    def _operation_cancelled(self, operation_id: str) -> None:
        self._deregister_operation(operation_id)
        self.state_changed.emit("idle")
        self.batch_cancelled.emit(operation_id)

    def _quick_failed(self, error) -> None:
        logger.error(
            "Create/import preflight failed code=%s message=%s suggested_action=%s technical_detail=%s",
            getattr(error, "code", ""),
            getattr(error, "message", str(error)),
            getattr(error, "suggested_action", None),
            getattr(error, "technical_detail", None),
        )
        self._failed(error)

    def _failed(self, error) -> None:
        self.state_changed.emit("error")
        message = str(getattr(error, "message", None) or error)
        action = getattr(error, "suggested_action", None)
        if action and action not in message:
            message = self.tr('{message}\n\nSuggestion: {action}').format(message=message, action=action)
        self.error_occurred.emit(message)


def _resolved_group_adapter_id(
    draft_adapter_id: str, group_adapter_id: str | None
) -> str | None:
    if (draft_adapter_id or "").strip().casefold() == "auto":
        cleaned = (group_adapter_id or "").strip()
        return None if cleaned.casefold() in {"", "auto", "unknown"} else cleaned
    return draft_adapter_id


def _can_fall_back_to_copy(draft: CreateProjectDraft, error: UserError) -> bool:
    """New relative-link projects may switch to copying when links cannot be made."""

    return (
        not draft.project_id
        and draft.storage_mode == "relative_link"
        and error.code == "IMPORT_STORAGE_PREFLIGHT_FAILED"
    )


def _project_name_collision(name: str) -> UserError:
    return UserError(
        code="PROJECT_ALREADY_EXISTS",
        title=QCoreApplication.translate("CreateProjectController", "Project name already exists"),
        message=(
            QCoreApplication.translate("CreateProjectController", "A project named “{value}” already exists at the selected path. The app does not overwrite or reuse it automatically. If it is an empty project left by an earlier failure, check and remove it manually, or enter another name for the new project and try again.").format(value=name.strip())
        ),
        retryable=False,
    )


def _log_import_failure(
    group_name: str,
    source_dir: Path,
    error: UserError,
    *,
    attempted: bool,
) -> None:
    """Persist the complete per-recording failure context in the app log."""

    logger.error(
        "Batch import item failed group=%s source_dir=%s attempted=%s error_code=%s "
        "title=%s message=%s retryable=%s suggested_action=%s technical_detail=%s",
        group_name,
        source_dir,
        attempted,
        error.code,
        error.title,
        error.message,
        error.retryable,
        error.suggested_action,
        error.technical_detail,
    )
