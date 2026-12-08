"""ApplicationBootstrap mixin: project lifecycle.

Project lifecycle: create/edit/open/switch projects, batch import, backend rebinding,
recording list updates and summary recording management.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.pages.project.batch_preview_dialog import BatchPreviewDialog
from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.dto.project import (
    CreateProjectDraft,
    ImportRequest,
    ProjectEditDraft,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.data_adapter import V01DataAdapter
from hmet_analyzer.infrastructure.v01.engine_factory import create_engine
from hmet_analyzer.infrastructure.v01.import_adapter import V01ImportAdapter
from hmet_analyzer.infrastructure.v01.project_adapter import V01ProjectAdapter
from hmet_analyzer.infrastructure.v01.event_adapter import V01EventAdapter
from hmet_analyzer.infrastructure.v01.event_export_adapter import V01EventExportAdapter
from hmet_analyzer.application.services.event_batch_service import EventBatchService
from hmet_analyzer.application.services.current_results_export_service import (
    CurrentResultsExportService,
)
from hmet_analyzer.application.services.analysis_pipeline_service import AnalysisPipelineService
from hmet_analyzer.infrastructure.v01.event_batch_adapter import EventBatchAdapter
from hmet_analyzer.infrastructure.v01.preprocessing_adapter import V01PreprocessingAdapter
from hmet_analyzer.infrastructure.v01.project_notes_adapter import V01ProjectNotesAdapter
from hmet_analyzer.infrastructure.v01.sync_preview_adapter import V01SyncPreviewAdapter
from hmet_analyzer.infrastructure.v01.analysis_source_adapter import V01AnalysisSourceAdapter
from hmet_analyzer.infrastructure.v01.summary_recording_adapter import V01SummaryRecordingAdapter
from hmet_analyzer.infrastructure.v01.recording_management_adapter import (
    V01RecordingManagementAdapter,
)
from hmet_analyzer.infrastructure.v01.epoch_adapter import V01EpochAdapter
from hmet_analyzer.infrastructure.v01.gps_adapter import V01GpsAdapter
from hmet_analyzer.infrastructure.v01.marker_adapter import V01MarkerAdapter
from hmet_analyzer.infrastructure.v01.aoi_adapter import V01AOIAdapter
from hmet_analyzer.infrastructure.v01.review_adapter import V01ReviewAdapter
from hmet_analyzer.infrastructure.v01.current_results_export_adapter import (
    V01CurrentResultsExportAdapter,
)
from hmet_analyzer.infrastructure.v01.statistics_adapter import V01StatisticsAdapter
from hmet_analyzer.infrastructure.logging.logger import log_event, set_log_context

from hmet_analyzer.app.bootstrap_flows._shared import (
    ProjectOpenStageEvent,
    _format_batch_errors,
)
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from PySide6.QtCore import QCoreApplication


# Data-manager result kinds whose deletion changes a recording's AOI mapping.
_SYNC_RESULT_KINDS = frozenset({"sync_alignment", "sync_leftover"})
_AOI_RESULT_KINDS = frozenset({"aoi_composite_run", "aoi_tracking_run", "mapping_version"})


class ProjectFlowMixin:
    """Project lifecycle: create/edit/open/switch projects, batch import, backend rebinding,
    recording list updates and summary recording management."""

    def _setup_project_flow(self) -> None:
        workspace = self.project_workspace
        controller = self.project_controller
        workspace.create_project_requested.connect(controller.create_project)
        # A real submission leaves the create form through the success path,
        # so any pending "cancel back to selection" target is void from here.
        workspace.create_project_requested.connect(
            lambda _payload: workspace.consume_creation_return_to_selection()
        )
        workspace.quick_check_requested.connect(
            self.create_project_controller.quick_check
        )
        self.create_project_controller.quick_check_completed.connect(
            self._show_batch_preview
        )
        self.create_project_controller.progress_changed.connect(
            self._update_batch_progress
        )
        self.create_project_controller.error_occurred.connect(
            self._show_batch_import_error
        )
        self.create_project_controller.batch_completed.connect(
            self._batch_import_completed
        )
        workspace.import_page.inspect_requested.connect(controller.inspect_source)
        workspace.import_page.import_requested.connect(self._start_import)
        workspace.import_page.cancel_requested.connect(controller.cancel_task)
        workspace.import_page.retry_requested.connect(controller.retry_import)
        workspace.recordings_page.recording_selected.connect(
            self._select_recording
        )
        workspace.recordings_page.recording_delete_requested.connect(
            self._request_recording_delete
        )
        self.summary_recording_controller.deletion_preview_loaded.connect(
            self._on_recording_delete_preview
        )
        workspace.recordings_page.recording_restore_requested.connect(
            self._request_recording_restore
        )
        self.summary_recording_controller.project_trash_loaded.connect(
            lambda view: workspace.recordings_page.set_project_trash(view.recordings)
        )
        self.summary_recording_controller.project_trash_failed.connect(
            lambda _project_id, error: workspace.recordings_page.set_trash_error(
                str(getattr(error, "message", error))
            )
        )
        self.summary_recording_controller.recording_restored.connect(
            self._on_recording_restored
        )
        self.summary_recording_controller.recording_restore_failed.connect(
            self._on_recording_restore_failed
        )
        # Every delete, restore, purge and project open ends in a summary load.
        self.summary_recording_controller.summary_loaded.connect(
            lambda view: self.summary_recording_controller.load_project_trash(view.project_id)
        )
        workspace.project_switch_requested.connect(self.switch_project)
        workspace.project_delete_requested.connect(controller.delete_project)
        workspace.project_rename_requested.connect(controller.rename_project)
        workspace.project_edit_requested.connect(self._show_project_edit)
        workspace.project_edit_submitted.connect(self._submit_project_edit)
        controller.project_edit_completed.connect(self._project_edit_completed)

        controller.project_created.connect(self._activate_project)
        controller.project_opened.connect(self._activate_project)
        controller.project_open_failed.connect(self._on_project_open_failed)
        controller.inspection_completed.connect(
            workspace.import_page.set_inspection_results
        )
        controller.recordings_updated.connect(self._on_project_recordings_updated)
        # Summary uses its own source-aware read model.  Legacy recordings
        # continue feeding the rest of the analysis shell through the line
        # above, while this controller owns all management/import intents.
        self.summary_recording_controller.summary_loaded.connect(
            self._apply_summary_view
        )
        # Front-page readiness is the last stage of the existing-project open
        # flow; the controller's own generation/project guards decide whether
        # this signal belongs to the current load.
        self.summary_recording_controller.summary_loaded.connect(
            self._on_home_ready
        )
        # The heavy analysis-snapshot tier is held behind the staged open's
        # summary read; submit it as soon as that read releases the GIL.
        self.summary_recording_controller.summary_loaded.connect(
            lambda _view: self._flush_deferred_heavy_snapshot()
        )
        self.summary_recording_controller.error_occurred.connect(
            self._on_home_load_failed
        )
        self.summary_recording_controller.discovery_loaded.connect(
            self.analysis_workspace.summary_page.show_import_discovery
        )
        self.summary_recording_controller.deletion_preview_loaded.connect(
            self.analysis_workspace.summary_page.show_deletion_preview
        )
        self.summary_recording_controller.source_artifact_inventory_loaded.connect(
            self.analysis_workspace.summary_page.show_source_artifact_inventory
        )
        self.summary_recording_controller.operation_started.connect(
            self.analysis_workspace.summary_page.set_management_operation_started
        )
        self.summary_recording_controller.operation_failed.connect(
            self.analysis_workspace.summary_page.set_management_operation_failed
        )
        self.summary_recording_controller.operation_succeeded.connect(
            self._on_summary_operation_succeeded
        )
        self.summary_recording_controller.error_occurred.connect(
            self.analysis_workspace.summary_page.set_summary_error
        )
        self.analysis_workspace.summary_page.edit_requested.connect(
            self._show_summary_management
        )
        self.analysis_workspace.summary_page.recording_delete_menu_requested.connect(
            self._prepare_summary_recording_delete
        )
        self.analysis_workspace.summary_page.import_directory_requested.connect(
            self._discover_summary_imports
        )
        self.analysis_workspace.summary_page.import_candidate_requested.connect(
            self._start_summary_import
        )
        self.analysis_workspace.summary_page.delete_sources_requested.connect(
            self._delete_summary_sources
        )
        self.analysis_workspace.summary_page.delete_recording_requested.connect(
            self._delete_summary_recording
        )
        self.analysis_workspace.summary_page.source_artifact_inventory_requested.connect(
            self._load_summary_source_artifacts
        )
        self.analysis_workspace.summary_page.delete_artifacts_requested.connect(
            self._delete_summary_artifacts
        )
        self.analysis_workspace.summary_page.empty_project_trash_requested.connect(
            self._empty_summary_trash
        )
        self.analysis_workspace.summary_page.cancel_import_requested.connect(
            controller.cancel_task
        )
        controller.progress_changed.connect(
            self.analysis_workspace.summary_page.set_import_progress
        )
        controller.task_state_changed.connect(
            self.analysis_workspace.summary_page.set_import_task_state
        )
        controller.task_failed.connect(
            self.analysis_workspace.summary_page.set_import_error
        )
        self.analysis_workspace.summary_page.recording_selected.connect(
            self._select_recording
        )
        controller.projects_updated.connect(self._show_project_selection)
        controller.progress_changed.connect(workspace.import_page.set_progress)
        controller.task_state_changed.connect(workspace.import_page.set_task_state)
        controller.task_failed.connect(self._show_project_task_error)
        controller.task_cancelled.connect(
            lambda task_id: self.analysis_workspace.summary_page.set_import_task_state(
                task_id, TaskState.CANCELLED
            )
        )
        controller.import_completed.connect(self._on_summary_import_completed)
        self.project_context.context_changed.connect(self._sync_project_context)
        workspace.overview_shown.connect(self._refresh_overview)
        self.analysis_workspace.sub_page_changed.connect(
            lambda index: self._refresh_overview() if index == AnalysisPage.SUMMARY else None
        )

    def _refresh_overview(self) -> None:
        """Show work finished elsewhere; the staged open owns its own first load."""
        project_id = self.state.active_project_id
        if project_id and self._pending_project_open_id is None:
            self.summary_recording_controller.load(project_id)

    def _apply_summary_view(self, view) -> None:
        self.analysis_workspace.summary_page.set_source_root(view.source_root)
        self.analysis_workspace.set_summary_recordings(view.recordings)
        self.analysis_workspace.summary_page.set_recent_activity(view.recent_activity)

    def _create_project_backend(self, workspace_root: Path):
        engine = create_engine(Path(workspace_root).resolve())
        return V01ProjectAdapter(engine), V01ImportAdapter(engine)

    def _show_project_edit(self, project_id: str) -> None:
        """Open the existing project form populated from the current V01 backend."""
        try:
            project = self.project_port.get_project(project_id)
        except UserError as error:
            self.project_controller.error_occurred.emit(error)
            return
        self.project_workspace.overview_page.load_edit_project(project, self.workspace_root)
        self.project_workspace.show_creation_form()

    def _submit_project_edit(self, draft: ProjectEditDraft) -> None:
        """Coordinate project edit submission.

        If a source folder was provided, run the same quick-check/preview
        pipeline used by create so the changed source is inspected before
        anything is written.  Metadata-only edits are applied directly.
        """
        self._pending_edit_draft = draft
        if draft.source_parent is not None and str(draft.source_parent).strip():
            create_draft = CreateProjectDraft(
                name=draft.name,
                description=draft.description,
                analysis_root=draft.destination_workspace_root,
                adapter_id=draft.adapter_id,
                source_parent=draft.source_parent,
                project_id=draft.project_id,
                storage_mode=self._existing_project_storage_mode(draft.project_id),
            )
            self.create_project_controller.quick_check(create_draft)
            return
        self.project_controller.apply_project_edit(draft)

    def _existing_project_storage_mode(self, project_id: str) -> str:
        """Preserve a uniformly relative-linked project's import mode on edit."""
        return self.engine.project_storage_mode(project_id)

    def _project_edit_completed(self, result) -> None:
        """Rebind when a project moved, then reopen the same project."""
        self._pending_edit_draft = None
        if getattr(result, "moved", False):
            self._rebind_backend(getattr(result, "workspace_root"))
        self.project_controller.open_project(result.project_id)
        self.project_workspace.show_creation_form()
        self.router.navigate(PrimaryRoute.PROJECT)

    def _remember_created_project(self, project) -> None:
        """Record a freshly created/imported project in the Welcome recents."""
        # Recents must never break import completion.
        started_at = perf_counter()
        try:
            project_path = getattr(project, "project_path", None)
            if not project_path:
                raise ValueError(QCoreApplication.translate("ProjectFlowMixin", "The project view did not include its project path"))
            project_dir = Path(project_path)
        except Exception as error:  # noqa: BLE001
            log_event(
                "project.recent_register_failed",
                "Could not resolve a created project directory for recents",
                level="WARNING",
                project_id=str(getattr(project, "project_id", "")),
                error=str(error),
            )
            log_event(
                "project.open_transition_timing",
                "Project open transition stage finished",
                level="INFO",
                stage="recent_registration",
                elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
                success=False,
            )
            return
        self.welcome_page.remember_opened_project(project_dir)
        log_event(
            "project.open_transition_timing",
            "Project open transition stage finished",
            level="INFO",
            stage="recent_registration",
            elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
            success=True,
        )

    def _show_batch_preview(self, draft, preview) -> None:
        if getattr(preview, "hierarchy_ambiguous", False):
            prompt = QMessageBox(self.project_workspace)
            prompt.setIcon(QMessageBox.Icon.Question)
            prompt.setWindowTitle(QCoreApplication.translate("ProjectFlowMixin", "Choose the recording folder level"))
            prompt.setText(
                QCoreApplication.translate("ProjectFlowMixin", "The selected folder contains recording data itself and also has subfolders. Choose the import level.")
            )
            prompt.setInformativeText(
                QCoreApplication.translate("ProjectFlowMixin", "Import the selected folder itself, or the recordings in its subfolders?")
                if getattr(draft, "project_id", None)
                else (
                    QCoreApplication.translate("ProjectFlowMixin", "Imported as one recording, projects are placed one level above this folder; imported as a batch folder, projects sit next to the recording subfolders.")
                )
            )
            single_button = prompt.addButton(
                QCoreApplication.translate("ProjectFlowMixin", "The selected folder is one recording"), QMessageBox.ButtonRole.AcceptRole
            )
            batch_button = prompt.addButton(
                QCoreApplication.translate("ProjectFlowMixin", "The subfolders are a batch of recordings"), QMessageBox.ButtonRole.ActionRole
            )
            cancel_button = prompt.addButton(
                QCoreApplication.translate("ProjectFlowMixin", "Cancel"), QMessageBox.ButtonRole.RejectRole
            )
            prompt.exec()
            chosen = prompt.clickedButton()
            if chosen is cancel_button or chosen is None:
                return
            if chosen is batch_button:
                if not getattr(draft, "project_id", None):
                    draft = replace(draft, analysis_root=preview.parent_dir)
                preview = replace(
                    preview,
                    groups=preview.alternate_groups,
                    hierarchy_ambiguous=False,
                    alternate_groups=(),
                )
            elif chosen is single_button:
                preview = replace(
                    preview,
                    hierarchy_ambiguous=False,
                    alternate_groups=(),
                )
        fallback_reason = getattr(draft, "storage_fallback_reason", "")
        if fallback_reason:
            notice = QMessageBox(self.project_workspace)
            notice.setIcon(QMessageBox.Icon.Information)
            notice.setWindowTitle(QCoreApplication.translate("ProjectFlowMixin", "Files will be copied"))
            notice.setText(
                QCoreApplication.translate("ProjectFlowMixin", "This drive cannot hold file links, so the recording files will be copied into the project.")
            )
            notice.setInformativeText(
                QCoreApplication.translate("ProjectFlowMixin", "Portable drives formatted as exFAT or FAT32 often cannot. Copying needs about as much free space as the recordings and takes longer. To link instead, put the project on an NTFS drive.")
            )
            notice.setDetailedText(fallback_reason)
            continue_button = notice.addButton(
                QCoreApplication.translate("ProjectFlowMixin", "Copy and continue"), QMessageBox.ButtonRole.AcceptRole
            )
            notice.addButton(
                QCoreApplication.translate("ProjectFlowMixin", "Cancel"), QMessageBox.ButtonRole.RejectRole
            )
            notice.exec()
            if notice.clickedButton() is not continue_button:
                return
        dialog = BatchPreviewDialog(draft, preview, self.project_workspace)
        dialog.import_confirmed.connect(
            lambda: self.create_project_controller.start_import(
                draft,
                preview,
                existing_project_id=getattr(draft, "project_id", None),
            )
        )
        self.batch_preview_dialog = dialog
        dialog.open()

    def _update_batch_progress(self, group_name: str, percent: float) -> None:
        if self.batch_preview_dialog is not None:
            self.batch_preview_dialog.set_progress(group_name, percent)

    def _show_batch_import_error(self, message: str) -> None:
        """Show create/import errors in the currently active project surface."""
        dialog = self.batch_preview_dialog
        if dialog is None:
            self.project_workspace.overview_page.set_validation_error(
                QCoreApplication.translate("ProjectFlowMixin", "Project creation failed: {message}").format(message=message)
            )
            return
        dialog.set_finished(QCoreApplication.translate("ProjectFlowMixin", "Import failed: {message}").format(message=message), success=False)

    def _batch_import_completed(self, project, summary) -> None:
        if self.batch_preview_dialog is None:
            return
        dialog = self.batch_preview_dialog
        draft = dialog.draft
        project_edit_draft = self._pending_edit_draft

        if summary.all_failed:
            # No group imported successfully. Keep the project available for a
            # retry, but leave it closed so recheck-only failures are not
            # presented as a successful project open.
            message_parts = [
                QCoreApplication.translate("ProjectFlowMixin", "Import incomplete — no recordings were created."),
                QCoreApplication.translate("ProjectFlowMixin", "Project '{name}' was created but is empty.").format(name=project.name),
            ]
            if summary.failed_groups:
                message_parts.extend(("", QCoreApplication.translate("ProjectFlowMixin", "Failed groups:"), _format_batch_errors(summary)))
            if summary.recheck_failures:
                message_parts.extend(("", QCoreApplication.translate("ProjectFlowMixin", "Groups blocked by re-inspection:")))
                details = dict(summary.recheck_failure_details)
                for name in summary.recheck_failures:
                    reason = details.get(
                        name, "Source could not be re-inspected after confirmation."
                    )
                    message_parts.append(f"• {name}: {reason}")
            message = "\n".join(message_parts)
            dialog.set_finished(message, success=False)
            # Don't auto-accept; let user read and decide
            self.batch_preview_dialog = None
            QTimer.singleShot(0, lambda created=project: self._remember_created_project(created))
            if project_edit_draft is not None:
                task_id = f"project_import_edit_{uuid4().hex}"

                def update_project_metadata() -> None:
                    project_port, _import_port = self._create_project_backend(
                        Path(draft.analysis_root)
                    )
                    project_port.update_project(
                        project_edit_draft.project_id,
                        name=project_edit_draft.name,
                        description=project_edit_draft.description,
                    )

                def metadata_updated(_task_id: str, _result: object) -> None:
                    if self._pending_edit_draft is project_edit_draft:
                        self._pending_edit_draft = None

                def metadata_update_failed(_task_id: str, error: object) -> None:
                    detail = str(getattr(error, "message", None) or error)
                    dialog.set_finished(
                        QCoreApplication.translate("ProjectFlowMixin", '{message}\n\nUpdating project information failed: {detail}').format(message=message, detail=detail),
                        success=False,
                    )

                try:
                    self.task_runner.submit(
                        update_project_metadata,
                        task_id=task_id,
                        on_succeeded=metadata_updated,
                        on_failed=metadata_update_failed,
                    )
                except Exception as error:  # noqa: BLE001
                    metadata_update_failed(task_id, error)
            return

        failed_count = len(summary.failed_groups)
        recheck_count = len(summary.recheck_failures)
        parts: list[str] = [
            QCoreApplication.translate("ProjectFlowMixin", "Completed: {succeeded_groups} imported, {skipped_groups} skipped.").format(succeeded_groups=len(summary.succeeded_groups), skipped_groups=len(summary.skipped_groups)),
        ]
        if failed_count:
            parts.append(f"{failed_count} failed.")
        if recheck_count:
            parts.append(QCoreApplication.translate("ProjectFlowMixin", "{recheck_count} blocked by re-inspection.").format(recheck_count=recheck_count))
        if failed_count:
            parts.append("")
            parts.append(_format_batch_errors(summary))
        if summary.recheck_failures:
            parts.append("")
            parts.append(QCoreApplication.translate("ProjectFlowMixin", "Re-inspection blocked:"))
            details = dict(summary.recheck_failure_details)
            for name in summary.recheck_failures:
                reason = details.get(
                    name, "Source could not be re-inspected after confirmation."
                )
                parts.append(f"• {name}: {reason}")
        message = "\n".join(parts)
        has_failures = bool(failed_count or recheck_count)
        dialog_result_finished = False

        def snapshot_ready(opened_project) -> None:
            nonlocal dialog_result_finished
            if dialog_result_finished:
                return
            dialog_result_finished = True
            self._finish_batch_import_dialog(
                dialog,
                message,
                success=not has_failures,
                keep_visible=has_failures,
            )
            # Defer settings persistence and Welcome widget rebuilding until
            # after the Overview route has had an event-loop turn to paint.
            QTimer.singleShot(
                0,
                lambda created=opened_project: self._remember_created_project(created),
            )

        def open_failed(error_message: str) -> None:
            nonlocal dialog_result_finished
            if dialog_result_finished:
                return
            dialog_result_finished = True
            open_message = (
                QCoreApplication.translate("ProjectFlowMixin", '{message}\n\nOpening the project failed: {error_message}').format(message=message, error_message=error_message)
            )
            self._finish_batch_import_dialog(
                dialog, open_message, success=False, keep_visible=True
            )

        dialog.set_opening_project()
        project_path = getattr(project, "project_path", None)
        selected_path = Path(project_path) if project_path else Path(draft.analysis_root)
        accepted = self.open_existing_project(
            selected_path,
            on_snapshot_ready=snapshot_ready,
            on_failed=open_failed,
            project_edit_draft=project_edit_draft,
        )
        if not accepted and not dialog_result_finished:
            open_failed(QCoreApplication.translate("ProjectFlowMixin", "The project open task could not be started."))

    def _finish_batch_import_dialog(
        self,
        dialog: BatchPreviewDialog,
        message: str,
        *,
        success: bool,
        keep_visible: bool,
    ) -> None:
        """Show the batch result after snapshot activation without blocking home load."""
        dialog.set_finished(message, success=success)
        if keep_visible:
            dialog.setModal(False)
            dialog.show()
        else:
            dialog.accept()
        if self.batch_preview_dialog is dialog:
            self.batch_preview_dialog = None

    def add_project_open_listener(self, listener: Callable[[object], None]) -> None:
        """Register a GUI-thread observer for project-open stage events."""
        if callable(listener) and listener not in self._project_open_listeners:
            self._project_open_listeners.append(listener)

    def _notify_project_open(self, event: ProjectOpenStageEvent) -> None:
        """Fan a stage event out to listeners (always called on the GUI thread)."""
        for listener in tuple(self._project_open_listeners):
            try:
                listener(event)
            except Exception as error:
                # A listener failure must never break the open flow itself.
                log_event(
                    "project.open_listener_error",
                    "Project open listener raised",
                    level="WARNING",
                    seq=event.seq,
                    kind=event.kind,
                    listener=repr(getattr(listener, "__qualname__", listener)),
                    error=str(error),
                    error_type=type(error).__name__,
                )

    def _project_open_stage_begin(self, seq: int, stage: str, completed: int, text: str) -> None:
        """Mark a stage as started, announce it, and record its clock."""
        self._project_open_stage_started_at[stage] = perf_counter()
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq, kind="progress", completed=completed, total=5, stage_text=text
            )
        )

    def _project_open_stage_done(self, seq: int, stage: str, completed: int, text: str) -> None:
        """Complete one stage, log its duration, and announce the new count."""
        started = self._project_open_stage_started_at.pop(stage, None)
        if started is not None:
            log_event(
                "project.open_stage_timing",
                "Project open stage finished",
                level="INFO",
                seq=seq,
                stage=stage,
                elapsed_ms=round((perf_counter() - started) * 1000.0, 2),
            )
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq, kind="progress", completed=completed, total=5, stage_text=text
            )
        )

    def _finish_project_open(self, seq: int, success: bool, error_message: str = "") -> None:
        """End the open flow, drop stage clocks, and announce the outcome."""
        self._project_open_stage_started_at.clear()
        self._notify_project_open(
            ProjectOpenStageEvent(
                seq=seq,
                kind="finished",
                completed=5 if success else 0,
                total=5,
                stage_text=QCoreApplication.translate("ProjectFlowMixin", "Project ready") if success else QCoreApplication.translate("ProjectFlowMixin", "Opening the project failed"),
                success=success,
                error_message=error_message,
            )
        )

    def _on_project_location_resolved(self, seq: int, location) -> None:
        """GUI thread: the path resolved; announce and prepare the services."""
        if seq != self._project_open_seq:
            return
        self._project_open_stage_done(seq, "resolve", 1, QCoreApplication.translate("ProjectFlowMixin", "Preparing analysis services…"))
        self._pending_project_open_id = location.project_id

        edit_draft = self._pending_project_open_edit_draft

        def prepare_bundle():
            bundle = self._build_backend_bundle(Path(location.workspace_root))
            if edit_draft is not None and edit_draft.project_id == location.project_id:
                bundle.project_port.update_project(
                    edit_draft.project_id,
                    name=edit_draft.name,
                    description=edit_draft.description,
                )
            return bundle

        try:
            self.task_runner.submit(
                prepare_bundle,
                task_id=f"project_open_prepare_{seq}_{uuid4().hex}",
                on_succeeded=lambda _tid, bundle: self._on_project_backend_prepared(
                    seq, location, bundle
                ),
                on_failed=lambda tid, error: self._on_project_open_stage_failed(
                    seq, tid, error, QCoreApplication.translate("ProjectFlowMixin", "Prepare analysis services")
                ),
            )
        except Exception as error:
            self._on_project_open_stage_failed(seq, None, error, QCoreApplication.translate("ProjectFlowMixin", "Prepare analysis services"))

    def _on_project_backend_prepared(self, seq: int, location, bundle) -> None:
        """GUI thread: ports rebuilt; wire controllers, then load the snapshot."""
        if seq != self._project_open_seq:
            return
        self._project_open_stage_done(seq, "prepare", 2, QCoreApplication.translate("ProjectFlowMixin", "Applying project services…"))
        apply_started = perf_counter()
        self._apply_backend_bundle(bundle)
        log_event(
            "project.open_transition_timing",
            "Project open transition stage finished",
            level="INFO",
            seq=seq,
            stage="apply",
            elapsed_ms=round((perf_counter() - apply_started) * 1000.0, 2),
        )
        edit_draft = self._pending_project_open_edit_draft
        if (
            edit_draft is not None
            and edit_draft.project_id == location.project_id
            and self._pending_edit_draft is edit_draft
        ):
            self._pending_edit_draft = None
        self._project_open_stage_begin(seq, "snapshot", 2, QCoreApplication.translate("ProjectFlowMixin", "Reading project metadata…"))
        if not self._start_project_open(location.project_id):
            self._finish_project_open(seq, False, QCoreApplication.translate("ProjectFlowMixin", "Cannot submit the project snapshot read task."))

    def _on_project_open_stage_failed(self, seq: int, _task_id: object, error: object, stage_label: str) -> None:
        """GUI thread: any staged failure ends the wait and restores entry."""
        if seq != self._project_open_seq:
            return
        failure_callback = self._pending_project_open_failure_callback
        self._clear_pending_project_open()
        message = str(getattr(error, "message", None) or error)
        self._finish_project_open(seq, False, message)
        if failure_callback is not None:
            failure_callback(message)
        if isinstance(error, UserError):
            self.project_controller.error_occurred.emit(error)
        else:
            self.project_controller.error_occurred.emit(
                UserError(
                    code="PROJECT_OPEN_STAGE_FAILED",
                    title=QCoreApplication.translate("ProjectFlowMixin", "Cannot open project"),
                    message=QCoreApplication.translate("ProjectFlowMixin", "{stage_label} failed: {message}").format(stage_label=stage_label, message=message),
                    retryable=True,
                )
            )

    def _on_home_ready(self, summary_view) -> None:
        """GUI thread: summary is ready; finish preparing Analysis before routing."""
        pending_open = (
            self._pending_project_open_id is not None
            and str(getattr(summary_view, "project_id", "") or "")
            == self._pending_project_open_id
        )
        if not pending_open:
            return
        seq = self._project_open_seq
        self._project_open_stage_done(seq, "home", 4, QCoreApplication.translate("ProjectFlowMixin", "Preparing analysis workspace…"))
        self._project_open_stage_begin(seq, "analysis", 4, QCoreApplication.translate("ProjectFlowMixin", "Preparing analysis workspace…"))
        self._flush_deferred_heavy_snapshot()
        scope = self._project_ready_scope
        if scope is not None:
            scope.release("home")

    def _complete_project_ready(self, seq: int, scope) -> None:
        """Expose Analysis only after scoped initialization callbacks are applied."""
        if (seq != self._project_open_seq or scope is not self._project_ready_scope
                or self._pending_project_open_id is None):
            return
        self._project_open_stage_done(seq, "analysis", 5, QCoreApplication.translate("ProjectFlowMixin", "Project ready"))
        self.router.navigate(PrimaryRoute.ANALYSIS)
        callback = self._pending_project_open_callback
        self._clear_pending_project_open()
        self._finish_project_open(seq, True)
        self._schedule_visible_gaze()
        if callback is not None:
            callback()

    def _on_project_epoch_initial_ready(self, project_id, recording_id, generation, error) -> None:
        scope = self._project_ready_scope
        if (scope is not None and project_id == self._pending_project_open_id
                and generation == self._project_ready_epoch_generation
                and recording_id == self.epoch_labeling_controller.current_recording_id):
            scope.release("epoch_initial", error)

    def _on_home_load_failed(self, error: object) -> None:
        """GUI thread: the front-page summary failed while an open is waiting."""
        if self._pending_project_open_id is None:
            return
        if "home" not in self._project_open_stage_started_at:
            # An unrelated summary operation failed; the open flow is not in
            # its home stage, so this error is not its failure.
            return
        seq = self._project_open_seq
        self._clear_pending_project_open()
        message = str(getattr(error, "message", None) or error)
        self._finish_project_open(seq, False, message)

    def _start_project_open(
        self,
        project_id: str,
        *,
        on_opened: Callable[[], None] | None = None,
    ) -> bool:
        """Submit a project snapshot load and route after it is applied."""
        batch_ctrl = getattr(self, "recording_batch_controller", None)
        if batch_ctrl is not None and getattr(batch_ctrl, "is_busy", lambda: False)():
            batch_ctrl.cancel_active_batch()
        self._pending_project_open_id = project_id
        if on_opened is not None:
            self._pending_project_open_callback = on_opened
        try:
            scope = self._project_ready_scope
            if scope is not None:
                scope.run(self.project_controller.open_project_async, project_id)
            else:
                self.project_controller.open_project_async(project_id)
        except Exception as error:
            failure_callback = self._pending_project_open_failure_callback
            self._clear_pending_project_open()
            message = str(getattr(error, "message", None) or error)
            if failure_callback is not None:
                failure_callback(message)
            self.project_controller.error_occurred.emit(
                UserError(
                    code="PROJECT_OPEN_SUBMIT_FAILED",
                    title=QCoreApplication.translate("ProjectFlowMixin", "Cannot open project"),
                    message=message,
                    retryable=True,
                )
            )
            return False
        return True

    def _clear_pending_project_open(self) -> None:
        scope = self._project_ready_scope
        if scope is not None:
            scope.cancel()
        self._project_ready_scope = None
        self._project_ready_epoch_generation = None
        self._deferred_heavy_snapshot = None
        self._pending_project_open_id = None
        self._pending_project_open_callback = None
        self._pending_project_open_snapshot_callback = None
        self._pending_project_open_failure_callback = None
        self._pending_project_open_edit_draft = None

    def _on_project_open_failed(self, _task_id: str, _error: object) -> None:
        """Drop a stale launch callback after an asynchronous open fails.

        When a staged open flow is waiting for this snapshot the failure
        also ends the wait so the welcome entry point is restored.
        """
        was_pending = self._pending_project_open_id is not None
        failure_callback = self._pending_project_open_failure_callback
        message = str(getattr(_error, "message", None) or _error)
        self._clear_pending_project_open()
        if was_pending and self._project_open_stage_started_at:
            seq = self._project_open_seq
            self._finish_project_open(seq, False, message or QCoreApplication.translate("ProjectFlowMixin", "Reading project metadata failed."))
        if was_pending and failure_callback is not None:
            failure_callback(message or QCoreApplication.translate("ProjectFlowMixin", "Reading project metadata failed."))

    def _build_backend_bundle(self, workspace_root: Path):
        """Worker thread: construct a fresh engine and its stateless ports.

        Only pure-Python object construction happens here — no QObject, no
        controller, and no shared application state — so the slow engine
        boot never blocks the GUI thread.  The result is applied by
        :meth:`_apply_backend_bundle` on the GUI thread.
        """
        from types import SimpleNamespace

        engine = create_engine(workspace_root)
        review_port = V01ReviewAdapter(engine)
        return SimpleNamespace(
            workspace_root=Path(workspace_root).resolve(),
            engine=engine,
            project_port=V01ProjectAdapter(engine),
            import_port=V01ImportAdapter(engine),
            data_port=V01DataAdapter(engine),
            summary_recording_port=V01SummaryRecordingAdapter(engine),
            recording_management_port=V01RecordingManagementAdapter(engine),
            event_port=V01EventAdapter(engine),
            preprocessing_port=V01PreprocessingAdapter(engine),
            event_export_port=V01EventExportAdapter(engine),
            notes_port=V01ProjectNotesAdapter(engine),
            event_batch_adapter=EventBatchAdapter(engine.derived_run_store),
            aoi_port=V01AOIAdapter(engine),
            epoch_port=V01EpochAdapter(engine),
            marker_port=V01MarkerAdapter(engine),
            gps_port=V01GpsAdapter(engine),
            review_port=review_port,
            current_results_export_adapter=V01CurrentResultsExportAdapter(
                engine, review_port
            ),
            statistics_port=V01StatisticsAdapter(engine),
            sync_preview_port=V01SyncPreviewAdapter(engine),
            analysis_source_port=V01AnalysisSourceAdapter(engine),
        )

    def _apply_backend_bundle(self, bundle) -> None:
        """GUI thread: point controllers and shared state at the new services."""
        log_event(
            "project.backend_rebind_started",
            "Rebinding application services to a project workspace",
            level="INFO",
            workspace_root=str(bundle.workspace_root),
        )
        self._analysis_context_generation += 1
        self._analysis_source_overlay_generation += 1
        self._analysis_source_overlay_active_key = None
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_inflight = None
        self._analysis_source_gaze_samples.clear()
        self._analysis_gaze_batches.clear()
        self._analysis_gaze_prepared = None
        self._analysis_gaze_preparing = None
        self._analysis_source_selection_generation += 1
        self._analysis_source_selection_by_recording.clear()
        self._analysis_recording_choices = ()
        self._event_playback_request_key = None
        self._event_gaze_window_buffer.clear()
        self._event_gaze_published_bucket = None
        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        self._page7_review_pending_draft_ids.clear()
        self._page7_review_drafts_by_recording.clear()
        self._page7_review_batch_ids.clear()
        self._page7_review_batch_draft_recordings.clear()
        self._page7_review_batch_active_recording.clear()
        self._page7_review_batch_queue.clear()
        self._page7_review_batch_creating_group = None
        self._page7_review_version_history_by_recording.clear()
        self._pending_review_pinned_source.clear()
        self._pending_page7_fixation_commit = None
        self._pending_page7_fixation_commit_scope = None
        self.workspace_root = bundle.workspace_root
        self.engine = bundle.engine
        self.project_port = bundle.project_port
        self.import_port = bundle.import_port
        self.data_port = bundle.data_port
        self.summary_recording_port = bundle.summary_recording_port
        self.recording_management_port = bundle.recording_management_port
        self.event_port = bundle.event_port
        self.preprocessing_port = bundle.preprocessing_port
        self.event_export_port = bundle.event_export_port
        self.notes_port = bundle.notes_port
        self.event_batch_adapter = bundle.event_batch_adapter
        self.pipeline_service = AnalysisPipelineService(
            bundle.preprocessing_port,
            bundle.event_port,
        )
        self.event_batch_service = EventBatchService(
            self.event_batch_adapter,
            self.pipeline_service,
        )
        self.aoi_port = bundle.aoi_port
        self.epoch_port = bundle.epoch_port
        self.marker_port = bundle.marker_port
        self.gps_port = bundle.gps_port
        self.review_port = bundle.review_port
        self.current_results_export_adapter = bundle.current_results_export_adapter
        self.current_results_export_service = CurrentResultsExportService(
            self.current_results_export_adapter
        )
        self.statistics_port = bundle.statistics_port
        self.sync_preview_port = bundle.sync_preview_port
        self.analysis_source_port = bundle.analysis_source_port
        self.sync_preview_controller.update_port(self.sync_preview_port)
        self.aoi_controller.update_port(self.aoi_port)
        self.photo_model_controller.update_port(self.aoi_port)
        self.aoi_tracking_controller.update_port(self.aoi_port)
        self.aoi_frame_controller.update_port(self.aoi_port)
        self.aoi_frame_controller.update_source_port(self.analysis_source_port)
        self.epoch_labeling_controller.update_ports(
            self.epoch_port,
            self.sync_preview_port,
            self.analysis_source_port,
            marker_port=self.marker_port,
        )
        self.gps_epoch_controller.update_ports(
            self.epoch_port,
            self.sync_preview_port,
            self.analysis_source_port,
            marker_port=self.marker_port,
        )
        self.review_controller.update_port(self.review_port)
        self.statistics_controller.port = self.statistics_port
        self.summary_recording_controller.update_ports(
            self.summary_recording_port,
            self.recording_management_port,
            self.import_port,
        )
        self.create_project_controller.update_quick_import_port(self.import_port)
        self.project_controller.project_port = self.project_port
        self.project_controller.import_port = self.import_port
        self.project_controller.data_port = self.data_port
        self.project_controller.invalidate_projects_cache()
        self.analysis_controller.event_port = self.event_port
        self.analysis_controller.prep_port = self.preprocessing_port
        self.analysis_controller.event_batch_service = self.event_batch_service
        self.analysis_controller.event_export_port = self.event_export_port
        self.analysis_controller.notes_port = self.notes_port
        log_event(
            "project.backend_rebind_completed",
            "Application services rebound to project workspace",
            level="INFO",
            workspace_root=str(self.workspace_root),
        )

    def _rebind_backend(self, workspace_root: Path) -> None:
        """Rebuild the backend synchronously (create/batch flows, GUI thread)."""
        self._apply_backend_bundle(self._build_backend_bundle(workspace_root))



    def _activate_project(self, project) -> None:
        activation_started = perf_counter()
        project_id = str(getattr(project, "project_id", "") or "")
        pending_open = project_id == self._pending_project_open_id
        log_event(
            "project.activated",
            "Project activated in the application session",
            level="INFO",
            project_id=getattr(project, "project_id", None),
            project_name=getattr(project, "name", None),
        )
        self.state.active_project_id = project.project_id
        self.photo_model_controller.set_active_project(project.project_id)
        # The redesigned project overview no longer exposes the legacy
        # summary setter.  Keep activation compatible with both page
        # generations; selection/opening must not fail in a Qt signal slot.
        set_project_info = getattr(
            self.project_workspace.overview_page, "set_project_info", None
        )
        if callable(set_project_info):
            set_project_info(project.name, project.recording_count)
        self.analysis_workspace.summary_page.set_project(project)

        if pending_open:
            staged_open = "snapshot" in self._project_open_stage_started_at
            seq = self._project_open_seq
            if staged_open:
                self._project_open_stage_done(
                    seq, "snapshot", 3, QCoreApplication.translate("ProjectFlowMixin", "Loading overview data…")
                )
                self._project_open_stage_begin(
                    seq, "home", 3, QCoreApplication.translate("ProjectFlowMixin", "Loading overview data…")
                )
            log_event(
                "project.open_transition_timing",
                "Project activation work finished before routing",
                level="INFO",
                seq=seq if staged_open else None,
                stage="activate_to_route_setup",
                elapsed_ms=round((perf_counter() - activation_started) * 1000.0, 2),
            )
            route_started = perf_counter()
            self.analysis_workspace.switch_sub_page(AnalysisPage.SUMMARY)
            if not staged_open:
                self.router.navigate(PrimaryRoute.ANALYSIS)
            log_event(
                "project.open_transition_timing",
                "Project open transition stage finished",
                level="INFO",
                seq=seq if staged_open else None,
                stage="route",
                elapsed_ms=round((perf_counter() - route_started) * 1000.0, 2),
            )
            snapshot_callback = self._pending_project_open_snapshot_callback
            self._pending_project_open_snapshot_callback = None
            # The project is now active; open failures from this point belong
            # to page-level loading and must not leave the import dialog busy.
            self._pending_project_open_failure_callback = None
            if snapshot_callback is not None:
                try:
                    snapshot_callback(project)
                except Exception as error:  # noqa: BLE001
                    log_event(
                        "project.open_snapshot_callback_failed",
                        "Project snapshot callback raised",
                        level="WARNING",
                        project_id=project_id,
                        error=str(error),
                        error_type=type(error).__name__,
                    )
            if not staged_open:
                # A plain (non-staged) open — e.g. switching projects from
                # the top menu.  It completes here as before.
                self._clear_pending_project_open()
                return
            # The staged open flow stays pending until the front-page summary
            # reports ready and initial Analysis callbacks settle; callbacks that explicitly
            # need that heavier stage run there.

        def load_project_activation_data() -> None:
            if self.state.active_project_id != project_id:
                return
            load_started = perf_counter()
            self.summary_recording_controller.load(project.project_id)
            self.statistics_controller.set_context(project.project_id)
            project_display_name = getattr(project, "name", None) or getattr(project, "project_name", None)
            self.results_workspace.set_project_id(project.project_id, project_display_name)
            self.statistics_controller.load_metric_catalog()
            self.statistics_controller.load_preset_catalog()
            # Page9 selects recordings directly from the project catalog; the
            # participant listing stays for the legacy per-participant reload path.
            self.statistics_controller.load_participants(project.project_id)
            # The project-wide statistics-source scan is deferred to the
            # first Results entry: it is a multi-second GIL-heavy read that
            # competes with the open burst (summary + analysis snapshot)
            # and starves the GUI thread exactly when the user starts
            # switching pages.
            self.statistics_controller.load_dataset_recipes(project.project_id)
            self.statistics_controller.load_dataset_summaries(project.project_id)
            self.statistics_controller.load_dataset_export_receipts(project.project_id)
            log_event(
                "project.open_transition_timing",
                "Deferred project page data loading finished",
                level="INFO",
                project_id=project_id,
                stage="post_route_page_data",
                elapsed_ms=round((perf_counter() - load_started) * 1000.0, 2),
            )

        if pending_open:
            # Keep hidden Analysis, Results, and Statistics page catalogs out
            # of the initial overview handoff. Their controllers load after
            # the current GUI event returns and the overview can paint.
            scope = self._project_ready_scope
            def prepare_activation() -> None:
                if scope is not self._project_ready_scope or scope is None:
                    return
                try:
                    scope.run(load_project_activation_data)
                except Exception as error:
                    self._on_project_open_stage_failed(
                        self._project_open_seq, None, error, QCoreApplication.translate("ProjectFlowMixin", "Prepare project workspace")
                    )
                finally:
                    scope.release("activation")
            QTimer.singleShot(0, prepare_activation)
        else:
            load_project_activation_data()


    def _sync_project_context(self, context) -> None:
        project_id = getattr(context, "project_id", None)
        recording_id = getattr(context, "recording_id", None)
        set_log_context(
            project_id=project_id,
            recording_id=recording_id,
        )
        log_event(
            "project.context_changed",
            "Project and recording context changed",
            level="INFO",
            project_id=project_id,
            recording_id=recording_id,
        )
        self.state.active_project_id = project_id
        self.state.active_recording_id = recording_id
        self.router.set_analysis_ready(recording_id is not None)
        if context is None:
            # A deleted project must stop feeding stale recording choices into
            # the hidden analysis workspaces. The router also blocks entry to
            # Analysis, Review, and Results until another project is opened.
            self.analysis_workspace.set_recordings(())
            self.analysis_workspace.set_summary_recordings(())
            self.analysis_workspace.summary_page.set_recent_activity(())
            self.project_workspace.recordings_page.set_recordings([])
            self.project_workspace.recordings_page.set_project_trash(())
            if hasattr(self.analysis_workspace.aoi_page, "set_project_context"):
                self.analysis_workspace.aoi_page.set_project_context(None, None)
            if hasattr(self.analysis_workspace.event_detection_page, "set_project_context"):
                self.analysis_workspace.event_detection_page.set_project_context(None, None)
            if hasattr(self.analysis_workspace.event_detection_page, "set_context"):
                self.analysis_workspace.event_detection_page.set_context(None, data_ready=False)
            for page_name in ("gps_epoch_page", "epoch_review_page"):
                page = getattr(self.analysis_workspace, page_name, None)
                if page is not None and hasattr(page, "reset_project_context"):
                    page.reset_project_context()
            return
        for page_name in ("gps_epoch_page", "epoch_review_page"):
            page = getattr(self.analysis_workspace, page_name, None)
            if page is not None and hasattr(page, "reset_project_context"):
                page.reset_project_context()
        self.analysis_workspace.summary_page.set_context(context)
        if hasattr(self.analysis_workspace, "aoi_page") and hasattr(
            self.analysis_workspace.aoi_page, "set_project_context"
        ):
            self.analysis_workspace.aoi_page.set_project_context(
                project_id,
                getattr(context, "name", None),
            )

    def _is_staged_project_snapshot(self, project_id: str | None) -> bool:
        return bool(
            project_id
            and str(project_id) == str(self._pending_project_open_id or "")
            and ("snapshot" in self._project_open_stage_started_at
                 or "home" in self._project_open_stage_started_at)
        )

    def _on_project_recordings_updated(self, recordings) -> None:
        """Apply recording selectors after the Overview can paint on staged opens."""
        project_id = (
            getattr(recordings[0], "project_id", None)
            if recordings
            else self.state.active_project_id
        )
        if not self._is_staged_project_snapshot(project_id):
            self._apply_project_recordings_updated(recordings)
            return

        seq = self._project_open_seq
        started_at = perf_counter()

        def apply_recordings() -> None:
            if (
                seq != self._project_open_seq
                or str(self.state.active_project_id or "") != str(project_id)
            ):
                return
            self._apply_project_recordings_updated(recordings)
            log_event(
                "project.open_transition_timing",
                "Deferred recording selector refresh finished",
                level="INFO",
                seq=seq,
                stage="recordings_updated",
                elapsed_ms=round((perf_counter() - started_at) * 1000.0, 2),
            )

        scope = self._project_ready_scope
        if scope is not None:
            scope.hold("recording_selectors")
            def apply_scoped_recordings() -> None:
                try:
                    scope.run(apply_recordings)
                finally:
                    scope.release("recording_selectors")
            QTimer.singleShot(0, apply_scoped_recordings)
        else:
            QTimer.singleShot(0, apply_recordings)

    def _apply_project_recordings_updated(self, recordings) -> None:
        self.project_workspace.recordings_page.set_recordings(recordings)
        self.analysis_workspace.set_recordings(recordings)
        # Page9 can render the lightweight project catalog immediately while
        # its heavier statistics-source eligibility scan runs in the worker.
        self.results_workspace.set_recordings_pending(recordings)

    def _start_import(self, source_dir: Path, adapter_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            log_event(
                "project.import_rejected",
                "Import request ignored because project context is unavailable",
                level="WARNING",
                source_dir=str(source_dir),
            )
            return
        log_event(
            "project.import_requested",
            "Project import requested",
            level="INFO",
            project_id=context.project_id,
            source_dir=str(source_dir),
            adapter_id=adapter_id,
        )
        self.project_controller.start_import(
            ImportRequest(
                project_id=context.project_id,
                source_dir=source_dir,
                adapter_id=adapter_id or None,
            )
        )

    def _discover_summary_imports(self, selection_root: Path) -> None:
        """Discover deepest eligible recording folders for Summary import."""
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                QCoreApplication.translate("ProjectFlowMixin", "Open a project before importing a recording.")
            )
            return
        self.summary_recording_controller.discover_import_recordings(selection_root)

    def _start_summary_import(self, candidate) -> None:
        """Start the existing atomic project import for a chosen candidate."""
        context = self.project_context.current_context
        source_dir = Path(getattr(candidate, "source_dir", ""))
        if context is None or not source_dir:
            self.analysis_workspace.summary_page.set_summary_error(
                QCoreApplication.translate("ProjectFlowMixin", "The import candidate is no longer available.")
            )
            return
        request = ImportRequest(
            project_id=context.project_id,
            source_dir=source_dir,
            adapter_id=getattr(candidate, "adapter_id", None) or None,
            recording_label=getattr(candidate, "display_name", None) or None,
            participant_label=getattr(candidate, "display_name", None) or None,
        )
        handle = self.project_controller.start_import(request)
        self.analysis_workspace.summary_page.bind_import_task(handle.task_id)

    def _show_summary_management(self, recording_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                QCoreApplication.translate("ProjectFlowMixin", "Open a project before managing recordings.")
            )
            return
        self.summary_recording_controller.load_deletion_preview(
            context.project_id,
            recording_id,
        )

    def _prepare_summary_recording_delete(self, recording_id: str) -> None:
        """Fetch a fresh confirmation token before showing whole-recording delete."""

        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                QCoreApplication.translate("ProjectFlowMixin", "Open a project before deleting a recording.")
            )
            return
        self.analysis_workspace.summary_page.mark_delete_pending(recording_id)
        self.summary_recording_controller.load_deletion_preview(
            context.project_id,
            recording_id,
        )

    def _request_recording_delete(self, recording_id: str) -> None:
        """Recordings page: fetch a fresh token, then ask before deleting."""
        context = self.project_context.current_context
        if context is None:
            return
        self._pending_recording_delete_id = str(recording_id)
        self.summary_recording_controller.load_deletion_preview(
            context.project_id,
            str(recording_id),
        )

    def _on_recording_delete_preview(self, recording_id: str, preview) -> None:
        if str(recording_id) != self.__dict__.get("_pending_recording_delete_id"):
            return
        self._pending_recording_delete_id = None
        parent = self.project_workspace.recordings_page
        token = str(getattr(preview, "confirmation_token", "") or "")
        if not getattr(preview, "can_delete_recording", False) or not token:
            # ``blocked_reasons`` also carries per-source rules that do not
            # gate whole-recording deletion; show only the real blockers.
            blockers = [
                str(item.reason or item.display_name)
                for item in getattr(preview, "recording_dependencies", ()) or ()
                if item.blocking
            ]
            shown = blockers[:8]
            if len(blockers) > len(shown):
                hidden = len(blockers) - len(shown)
                shown.append(QCoreApplication.translate("ProjectFlowMixin", "{hidden} more references.").format(hidden=hidden))
            QMessageBox.warning(
                parent,
                QCoreApplication.translate("ProjectFlowMixin", "Cannot delete recording"),
                "\n".join(shown)
                or QCoreApplication.translate("ProjectFlowMixin", "This recording cannot be deleted."),
            )
            return
        label = str(getattr(preview, "participant_id", "") or recording_id)
        recovery = (
            QCoreApplication.translate("ProjectFlowMixin", "It moves to the project trash and can be restored from the Recordings page. Emptying the trash deletes it permanently.")
            if getattr(preview, "recoverable", True)
            else QCoreApplication.translate("ProjectFlowMixin", "This cannot be undone.")
        )
        answer = QMessageBox.question(
            parent,
            QCoreApplication.translate("ProjectFlowMixin", "Delete recording"),
            QCoreApplication.translate("ProjectFlowMixin", "Delete recording '{label}'?\n\n{recovery}").format(label=label, recovery=recovery),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._delete_summary_recording(str(recording_id), token)

    def _request_recording_restore(self, trash_id: str, recording_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.project_workspace.recordings_page.set_trash_restoring(str(trash_id))
        self.summary_recording_controller.restore_recording(
            context.project_id,
            str(trash_id),
            str(recording_id),
        )

    def _on_recording_restored(self, receipt) -> None:
        self.project_workspace.recordings_page.set_trash_restoring("")
        context = self.project_context.current_context
        if context is None or str(receipt.project_id) != str(context.project_id):
            return
        from hmet_analyzer.application.dto.project import ProjectContext

        # Re-publishing the context reloads every analysis page's recording
        # list.  If deletion left no active recording, use the restored one.
        self.project_context.set_context(
            ProjectContext(
                project_id=context.project_id,
                name=context.name,
                recording_id=context.recording_id or str(receipt.recording_id),
                qc_state=context.qc_state,
                data_version=context.data_version,
            )
        )
        self.project_controller.refresh_recordings(context.project_id)

    def _on_recording_restore_failed(self, _recording_id: str, error: object) -> None:
        page = self.project_workspace.recordings_page
        page.set_trash_restoring("")
        QMessageBox.warning(
            page,
            QCoreApplication.translate("ProjectFlowMixin", "Cannot restore recording"),
            str(getattr(error, "message", error)),
        )

    def _load_summary_source_artifacts(
        self, recording_id: str, analysis_source_id: str
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            self.analysis_workspace.summary_page.set_summary_error(
                QCoreApplication.translate("ProjectFlowMixin", "Open a project before inspecting source history.")
            )
            return
        self.summary_recording_controller.load_source_artifact_inventory(
            context.project_id,
            recording_id,
            analysis_source_id,
        )

    def _delete_summary_artifacts(
        self,
        recording_id: str,
        analysis_source_id: str,
        artifact_ids: object,
        confirmation_token: str,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        kinds = {str(item).split(":", 1)[0] for item in (artifact_ids or ())}
        if kinds & _SYNC_RESULT_KINDS and self.sync_preview_controller.sync_task_running():
            self.analysis_workspace.summary_page.set_management_operation_failed(
                "",
                QCoreApplication.translate(
                    "ProjectFlowMixin",
                    "A sync task is running. Wait for it to finish or cancel it, then delete again.",
                ),
            )
            return
        self.summary_recording_controller.delete_source_artifacts(
            context.project_id,
            recording_id,
            analysis_source_id,
            tuple(str(artifact_id) for artifact_id in (artifact_ids or ())),
            confirmation_token,
        )

    def _delete_summary_sources(
        self,
        recording_id: str,
        source_ids: object,
        cascade_source_artifacts: bool,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.delete_sources(
            context.project_id,
            recording_id,
            tuple(str(source_id) for source_id in (source_ids or ())),
            cascade_source_artifacts=bool(cascade_source_artifacts),
        )

    def _delete_summary_recording(self, recording_id: str, confirmation_token: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.delete_recording(
            context.project_id,
            recording_id,
            confirmation_token,
        )

    def _empty_summary_trash(self, recording_id: str, confirmation_token: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        self.summary_recording_controller.empty_project_trash(
            context.project_id,
            recording_id,
            confirmation_token,
        )

    def _on_summary_import_completed(self, job) -> None:
        context = self.project_context.current_context
        if context is not None and str(job.project_id) == str(context.project_id):
            self.summary_recording_controller.load(context.project_id)

    def _on_summary_operation_succeeded(self, task_id: str, receipt) -> None:
        page = self.analysis_workspace.summary_page
        page.set_management_operation_succeeded(task_id, receipt)
        context = self.project_context.current_context
        if context is None or str(receipt.project_id) != str(context.project_id):
            return
        self._refresh_pages_after_result_delete(receipt)
        if str(task_id).startswith("summary_delete_recording_"):
            # Keep in-memory routing consistent with the backend-cleared
            # project pointer after whole-recording deletion.
            from hmet_analyzer.application.dto.project import ProjectContext

            self.project_context.set_context(
                ProjectContext(
                    project_id=context.project_id,
                    name=context.name,
                    recording_id=None,
                    qc_state=context.qc_state,
                    data_version=None,
                )
            )
            self.project_controller.refresh_recordings(context.project_id)

    def _refresh_pages_after_result_delete(self, receipt) -> None:
        """Drop deleted results from the run lists other pages keep in memory."""
        kinds = {
            str(artifact_id).split(":", 1)[0]
            for artifact_id in getattr(receipt, "deleted_artifact_ids", ()) or ()
        }
        source_deleted = bool(getattr(receipt, "deleted_source_ids", ()))
        if source_deleted or "sync_alignment" in kinds:
            recording_id = str(receipt.recording_id)
            self.analysis_workspace.sync_preview_page.forget_sync_results(
                recording_id, alignment_deleted="sync_alignment" in kinds
            )
            self.sync_preview_controller.forget_sync_results(recording_id)
            self._refresh_sync_preview_sources(force=True)
        if source_deleted or "event_run" in kinds:
            project_id, recording_id = str(receipt.project_id), str(receipt.recording_id)
            self.analysis_controller.load_visual_event_runs(project_id, recording_id)
            self.analysis_controller.load_aoi_event_runs(project_id, recording_id)
        if source_deleted or kinds & _AOI_RESULT_KINDS:
            self._refresh_aoi_review_mapping_availability()

    def _select_recording(self, recording_id: str) -> None:
        context = self.project_context.current_context
        if context is not None:
            log_event(
                "recording.selected",
                "Recording selected by the user",
                level="INFO",
                project_id=context.project_id,
                recording_id=recording_id,
            )
            self.project_controller.select_recording(
                context.project_id,
                recording_id,
            )

    def _on_project_workspace_back_requested(self) -> None:
        """Leave the create/edit form toward wherever the operator started it."""
        if self.project_workspace.consume_creation_return_to_selection():
            # Cancel from the selection page's New Project entry returns to
            # the recent-project list; the Welcome entry keeps returning to
            # the Welcome page.
            self.show_project_selection()
            return
        self.router.navigate(PrimaryRoute.WELCOME)

    def show_project_selection(self) -> None:
        """Load the V01 project list for the primary Project workspace."""
        self.router.navigate(PrimaryRoute.PROJECT)
        cached = self.project_controller.cached_projects
        if cached is not None:
            self.project_workspace.show_project_selection(
                cached, active_project_id=self.state.active_project_id
            )
            self.project_controller.list_projects_async()
            return
        # Switch the inner workspace immediately so a slow/erroring list
        # request can never leave the user looking at the create form.
        self.project_workspace.show_project_selection(
            [], active_project_id=self.state.active_project_id
        )
        self.project_controller.list_projects()

    def _show_project_selection(self, projects) -> None:
        self.project_workspace.show_project_selection(
            projects,
            active_project_id=self.state.active_project_id,
        )

    def switch_project(self, project_id: str) -> None:
        """Switch context and return to the selected project's Analysis summary."""
        self._start_project_open(project_id)

    def _show_project_task_error(self, task_id: str, error) -> None:
        if task_id.startswith(("inspect_", "import_")):
            self.project_workspace.import_page.set_error(error)
