"""Analysis Controller managing Analysis Workspace state and algorithm jobs."""

from __future__ import annotations

import copy
from typing import Callable
from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QObject, Signal

from hmet_analyzer.application.dto.analysis import (
    EventArtifactAvailabilityView,
    EventDetectionRequestView,
    EventExtractionCommand,
    EventQASummaryView,
    GroupQASummaryView,
    EventRunDetailView,
    EventTimelineWindow,
    EventSourceMode,
    ExportEventArtifactsCommand,
    PreprocessingConfigView,
    ProcessingScope,
    ProcessingScopeMode,
    RunNoteView,
    StepState,
)
from hmet_analyzer.application.dto.common import ProgressView, TaskState
from hmet_analyzer.application.dto.project import ProjectContext
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.analysis_port import PreprocessingPort
from hmet_analyzer.application.ports.event_export_port import EventExportPort
from hmet_analyzer.application.ports.event_port import EventPort
from hmet_analyzer.application.ports.project_notes_port import ProjectNotesPort
from hmet_analyzer.application.services.analysis_pipeline_service import AnalysisPipelineService
from hmet_analyzer.application.services.event_batch_service import EventBatchService
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.app.state.project_context import ProjectContextManager
from hmet_analyzer.app.workers.task_runner import TaskHandle, TaskRunner


class AnalysisController(QObject):
    """Controller orchestrating Analysis Workspace secondary tabs and step states."""

    step_states_updated = Signal(dict)        # dict[str, StepState]
    detectors_updated = Signal(list)          # list[DetectorDescriptorView]
    event_completed = Signal(object)          # EventRunDetailView
    runs_updated = Signal(list, str)          # list[EventRunDetailView], preferred_run_id
    visual_event_runs_updated = Signal(str, str, list, str)  # project_id, recording_id, runs, preferred_run_id
    visual_event_runs_failed = Signal(str, str, object)  # project_id, recording_id, UserError
    # Identity-scoped catalog delivery for pages that key their event-run
    # catalog by recording (AOI/Review).  ``runs_updated`` carries no
    # identity and stays reserved for the Event page's context stream.
    analysis_event_runs_updated = Signal(str, str, list, str)  # project_id, recording_id, runs, preferred_run_id
    analysis_event_runs_failed = Signal(str, str, object)  # project_id, recording_id, UserError
    preprocessing_config_loaded = Signal(object)  # PreprocessingConfigView
    preprocessing_config_saved = Signal(object)   # ProvenanceView
    error_occurred = Signal(object)           # UserError
    # Only failures of event detection: UserError, failed recording ids (empty = not started).
    # ``error_occurred`` also carries unrelated background errors.
    detection_failed = Signal(object, list)
    progress_changed = Signal(ProgressView)
    task_state_changed = Signal(str, object)
    task_cancelled = Signal(str)
    event_run_selected = Signal(object)           # EventRunDetailView
    event_preview_loaded = Signal(object)         # EventTimelineWindow
    event_qa_loaded = Signal(object)              # EventQASummaryView
    event_query_failed = Signal(str, object)      # key, UserError
    event_query_state_changed = Signal(str, object)
    diagnostics_loaded = Signal(str, object)
    note_loaded = Signal(object)
    note_saved = Signal(object)
    export_started = Signal(object)
    export_completed = Signal(object)
    export_failed = Signal(object)
    eligibility_loaded = Signal(list)             # list[RecordingEligibilityView]
    group_qa_loaded = Signal(object)              # GroupQASummaryView
    artifact_availability_loaded = Signal(object) # EventArtifactAvailabilityView


    def __init__(
        self,
        event_port: EventPort,
        preprocessing_port: PreprocessingPort,
        task_runner: TaskRunner,
        context_manager: ProjectContextManager,
        cancellation_factory: Callable[[], CancellationPort],
        event_export_port: EventExportPort | None = None,
        notes_port: ProjectNotesPort | None = None,
        event_batch_service: EventBatchService | None = None,
    ) -> None:
        super().__init__()
        self.event_port = event_port
        self.prep_port = preprocessing_port
        self.event_export_port = event_export_port
        self.notes_port = notes_port
        self.event_batch_service = event_batch_service
        self.runner = task_runner
        self.context_mgr = context_manager
        self._cancellation_factory = cancellation_factory
        self._task_handles: dict[str, TaskHandle] = {}
        self._last_pipeline_command: EventExtractionCommand | None = None
        self._last_batch_run_id: str | None = None
        self._last_batch_project_id: str | None = None
        self._visual_event_runs_generation: dict[tuple[str, str], int] = {}
        self._visual_event_runs_pending: set[tuple[str, str]] = set()
        self._aoi_event_runs_generation: dict[tuple[str, str], int] = {}
        self._aoi_event_runs_pending: set[tuple[str, str]] = set()
        self._context_key: tuple[str, str] | None = None

        self._step_states: dict[str, StepState] = {
            "preprocessing": StepState.NOT_CONFIGURED,
            "event_detection": StepState.NOT_CONFIGURED,
            "sync_preview": StepState.NOT_CONFIGURED,
            "visual_recognition": StepState.NOT_CONFIGURED,
            "aoi": StepState.NOT_CONFIGURED,
            "external_camera": StepState.NOT_CONFIGURED,
            "run_monitor": StepState.READY,
        }
        self.context_mgr.context_changed.connect(self._on_context_changed)
        if self.context_mgr.current_context is not None:
            self._on_context_changed(self.context_mgr.current_context)

    @property
    def step_states(self) -> dict[str, StepState]:
        return dict(self._step_states)

    def set_step_state(self, step_name: str, state: StepState) -> None:
        if self._step_states.get(step_name) != state:
            self._step_states[step_name] = state
            self.step_states_updated.emit(dict(self._step_states))

    def validate_preprocessing_config(self, config: PreprocessingConfigView) -> list[UserError]:
        return self.prep_port.validate_config(config)

    def _reject_detection(self, error: UserError) -> None:
        """Report that a detection the user asked for could not start."""
        self.error_occurred.emit(error)
        self.detection_failed.emit(error, [])

    def _emit_detection_failed(
        self, project_id: str, error: UserError, recording_ids: list[str]
    ) -> None:
        """Report a failed run, unless its project is no longer open."""
        context = self.context_mgr.current_context
        if context is not None and context.project_id == project_id:
            self.detection_failed.emit(error, recording_ids)

    def start_scoped_pipeline(self, command: EventExtractionCommand) -> TaskHandle | None:
        """Validate checked recording targets and dispatch the selected scope."""
        project_id = command.project_id
        if not project_id and self.context_mgr.current_context:
            project_id = self.context_mgr.current_context.project_id
        if not project_id:
            error = UserError(
                "ANALYSIS_CONTEXT_NOT_READY",
                self.tr("Analysis not ready"),
                self.tr("Select a project and a recording first."),
                False,
            )
            self._reject_detection(error)
            return None

        # 1. Validate detector availability (fail-closed)
        try:
            detectors = self.event_port.list_detectors(project_id=project_id, recording_id=command.recording_id)
        except Exception as exc:
            err = exc if isinstance(exc, UserError) else UserError(
                "DETECTOR_QUERY_FAILED",
                self.tr("Detector query failed"),
                self.tr("Cannot get the algorithm list: {exc}").format(exc=exc),
                False,
            )
            self._reject_detection(err)
            return None

        det = next((d for d in detectors if d.algorithm_id == command.detector_id), None)
        if not det or getattr(det, "availability", "available") != "available":
            reason = getattr(det, "unavailable_reason", None) if det else self.tr("The algorithm is not registered or supported in the current environment.")
            self._reject_detection(UserError(
                "DETECTOR_UNAVAILABLE",
                self.tr("Detector unavailable"),
                reason or self.tr("Algorithm {detector_id} is not available in the current mode or environment.").format(detector_id=command.detector_id),
                False,
            ))
            return None

        # 2. Get eligibility map for target validation (fail-closed)
        try:
            eligibility = self.event_port.get_recordings_eligibility(project_id)
        except Exception as exc:
            err = exc if isinstance(exc, UserError) else UserError(
                "ELIGIBILITY_QUERY_FAILED",
                self.tr("Recording eligibility check failed"),
                self.tr("Cannot get the recording readiness: {exc}").format(exc=exc),
                False,
            )
            self._reject_detection(err)
            return None

        if not eligibility:
            self._reject_detection(UserError(
                "NO_ELIGIBLE_RECORDINGS",
                self.tr("No ready recordings"),
                self.tr("The current project has no usable recording data."),
                False,
            ))
            return None

        ready_map = {
            str(getattr(item, "recording_id", "")): bool(getattr(item, "is_ready", False))
            for item in eligibility
        }

        scope = command.processing_scope or ProcessingScope()
        if scope.mode == ProcessingScopeMode.SELECTED:
            recording_ids = tuple(scope.recording_ids)
            if not recording_ids:
                self._reject_detection(UserError(
                    "NO_RECORDINGS_SELECTED",
                    self.tr("No runnable recordings"),
                    self.tr("Select at least one recording that contains gaze data."),
                    False,
                ))
                return None
            non_ready = [rid for rid in recording_ids if not ready_map.get(str(rid), False)]
            if non_ready:
                self._reject_detection(UserError(
                    "RECORDING_NOT_ELIGIBLE",
                    self.tr("Recording not ready"),
                    self.tr("Recording {value} has no usable gaze data.").format(value=', '.join(non_ready)),
                    False,
                ))
                return None
            # Validate detector availability across all target recordings
            for rid in recording_ids:
                try:
                    det_list = self.event_port.list_detectors(project_id=project_id, recording_id=rid)
                    r_det = next((d for d in det_list if d.algorithm_id == command.detector_id), None)
                    if not r_det or getattr(r_det, "availability", "available") != "available":
                        reason = getattr(r_det, "unavailable_reason", None) or self.tr("Required data fields missing")
                        self._reject_detection(UserError(
                            "DETECTOR_UNAVAILABLE",
                            self.tr("Detector unavailable"),
                            self.tr("Algorithm {detector_id} is not available for recording {rid}: {reason}").format(detector_id=command.detector_id, rid=rid, reason=reason),
                            False,
                        ))
                        return None
                except Exception as exc:
                    self._reject_detection(UserError(
                        "DETECTOR_QUERY_FAILED",
                        self.tr("Detector query failed"),
                        self.tr("Cannot check algorithm availability for recording {rid}: {exc}").format(rid=rid, exc=exc),
                        False,
                    ))
                    return None
            if len(recording_ids) == 1:
                single_cmd = replace(command, project_id=project_id, recording_id=recording_ids[0])
                return self.start_pipeline(single_cmd)
            else:
                batch_task_id = self.start_batch_pipeline(
                    project_id,
                    list(recording_ids),
                    command.detector_id,
                    command.parameters,
                    command.preprocessing_config,
                    command.source_mode,
                )
                return self._task_handles.get(batch_task_id)

        self._reject_detection(UserError(
            "INVALID_PROCESSING_SCOPE",
            self.tr("Invalid processing scope"),
            self.tr("Select at least one recording."),
            False,
        ))
        return None

    def start_pipeline(self, command: EventExtractionCommand) -> TaskHandle | None:
        """Starts a unified analysis pipeline (preprocessing + event detection) for a single recording."""
        context = self.context_mgr.current_context
        # Allow running if context is ready or if project matches and recording is specified
        if not command.project_id or not command.recording_id:
            error = UserError(
                "ANALYSIS_CONTEXT_NOT_READY",
                self.tr("Analysis not ready"),
                self.tr("Select a recording first."),
                False,
            )
            self._reject_detection(error)
            return None

        explicit_scope = (
            command.processing_scope is not None
            and command.processing_scope.mode == ProcessingScopeMode.SELECTED
            and command.recording_id in (command.processing_scope.recording_ids or ())
        )
        if (
            not explicit_scope
            and context
            and context.project_id == command.project_id
            and context.recording_id != command.recording_id
        ):
            error = UserError(
                "ANALYSIS_CONTEXT_NOT_READY",
                self.tr("Analysis not ready"),
                self.tr("The recording is not selected in the current project."),
                False,
            )
            self._reject_detection(error)
            return None

        # Validate preprocessing config
        issues = self.validate_preprocessing_config(command.preprocessing_config)
        if issues:
            self.set_step_state("preprocessing", StepState.NEEDS_ATTENTION)
            self._reject_detection(issues[0])
            return None

        task_id = f"pipeline_{uuid4().hex}"
        cancellation = self._cancellation_factory()
        frozen_command = replace(
            command,
            parameters=copy.deepcopy(dict(command.parameters or {})),
            preprocessing_config=copy.deepcopy(command.preprocessing_config),
        )
        self._last_pipeline_command = frozen_command
        context_key = (frozen_command.project_id, frozen_command.recording_id)

        # Step states describe the recording on screen, which may not be the one that runs.
        if self._context_key == context_key:
            self.set_step_state("preprocessing", StepState.RUNNING)
            self.set_step_state("event_detection", StepState.RUNNING)

        def _pipeline_fn() -> EventRunDetailView:
            def _progress(view: ProgressView) -> None:
                self.progress_changed.emit(replace(view, task_id=task_id))

            service = AnalysisPipelineService(
                preprocessing_port=self.prep_port,
                event_port=self.event_port,
            )
            receipt = service.start_preprocessing_and_events(
                frozen_command,
                progress=_progress,
                cancellation=cancellation,
            )
            return receipt.event_detail

        def _on_success(tid: str, run_detail: EventRunDetailView):
            self._task_handles.pop(tid, None)
            self.task_state_changed.emit(tid, TaskState.SUCCEEDED)
            self.load_visual_event_runs(
                context_key[0],
                context_key[1],
                preferred_run_id=getattr(run_detail, "event_run_id", None),
            )
            if self._context_key != context_key or not self._context_is_ready():
                return
            self.set_step_state("preprocessing", StepState.COMPLETED)
            self.set_step_state("event_detection", StepState.COMPLETED)
            self.event_completed.emit(run_detail)
            self.load_event_runs(
                context_key[0],
                context_key[1],
                preferred_run_id=getattr(run_detail, "event_run_id", None),
            )

        def _on_failed(tid: str, err: UserError):
            self._task_handles.pop(tid, None)
            self.task_state_changed.emit(tid, TaskState.FAILED)
            current = self._context_key == context_key and self._context_is_ready()
            if current:
                self.set_step_state("event_detection", StepState.NEEDS_ATTENTION)
                self.error_occurred.emit(err)
            # The run may belong to a checked recording that is not on screen.
            self._emit_detection_failed(context_key[0], err, [context_key[1]])

        def _on_cancelled(tid: str) -> None:
            self._task_handles.pop(tid, None)
            self.task_state_changed.emit(tid, TaskState.CANCELLED)
            self.task_cancelled.emit(tid)
            # A cancel that arrives after the result was saved still leaves a new run.
            self.load_visual_event_runs(*context_key)
            if self._context_key != context_key or not self._context_is_ready():
                return
            self.set_step_state("preprocessing", StepState.READY)
            self.set_step_state("event_detection", StepState.READY)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            _pipeline_fn,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=_on_success,
            on_failed=_on_failed,
            on_cancelled=_on_cancelled,
        )
        self._task_handles[task_id] = handle
        return handle

    def start_event_detection(self, request: EventDetectionRequestView) -> TaskHandle | None:
        """Compatibility wrapper that always routes through the unified pipeline.

        This method is kept only for older callers/tests; all new GUI flows must
        use :meth:`start_pipeline` with an :class:`EventExtractionCommand`.
        """
        if not self._request_matches_ready_context(request):
            self._reject_detection(UserError(
                "ANALYSIS_CONTEXT_NOT_READY", self.tr("Analysis not ready"),
                self.tr("Select a recording first."), False,
            ))
            return None
        try:
            validation = self.event_port.validate_request(request)
        except UserError as error:
            self.set_step_state("event_detection", StepState.NEEDS_ATTENTION)
            self._reject_detection(error)
            return None
        if not validation.valid:
            error = validation.issues[0] if validation.issues else UserError(
                "EVENT_INPUT_INVALID", self.tr("Invalid event detection input"),
                self.tr("The current parameters or data do not meet the selected detector's requirements."), True,
            )
            self.set_step_state("event_detection", StepState.NEEDS_ATTENTION)
            self._reject_detection(error)
            return None

        cmd = EventExtractionCommand(
            project_id=request.project_id,
            recording_id=request.recording_id,
            source_mode=request.source_mode,
            detector_id=request.algorithm_id,
            parameters=request.parameters,
            preprocessing_config=PreprocessingConfigView(
                validity_filter_enabled=False,
                smoothing_enabled=False,
                interpolation_enabled=False,
            ),
        )
        return self.start_pipeline(cmd)

    def load_event_runs(self, project_id: str, recording_id: str, preferred_run_id: str | None = None) -> None:
        try:
            runs = self.event_port.list_event_runs(project_id, recording_id)
            if runs:
                self.set_step_state("event_detection", StepState.COMPLETED)
            self.runs_updated.emit(runs, preferred_run_id or "")
            # Identity-scoped twin of runs_updated so recording-keyed pages
            # (AOI/Review) can accept or cache the catalog per recording
            # instead of trusting the context stream's implicit identity.
            self.analysis_event_runs_updated.emit(
                project_id, recording_id, runs, preferred_run_id or ""
            )
        except UserError as e:
            self.error_occurred.emit(e)

    def load_visual_event_runs(
        self,
        project_id: str,
        recording_id: str,
        preferred_run_id: str | None = None,
    ) -> None:
        """Refresh the Page5 source cache without changing result details."""
        request_key = (project_id, recording_id)
        # A normal recording-selection refresh can share an already-running
        # request. An exact batch result always supersedes it so its preferred
        # run ID reaches the page.
        if request_key in self._visual_event_runs_pending and not preferred_run_id:
            return
        generation = self._visual_event_runs_generation.get(request_key, 0) + 1
        self._visual_event_runs_generation[request_key] = generation
        self._visual_event_runs_pending.add(request_key)
        event_port = self.event_port

        def _on_succeeded(_task_id: str, runs: list[EventRunDetailView]) -> None:
            if self._visual_event_runs_generation.get(request_key) != generation:
                return
            self._visual_event_runs_pending.discard(request_key)
            self.visual_event_runs_updated.emit(
                project_id,
                recording_id,
                runs,
                preferred_run_id or "",
            )

        def _on_failed(_task_id: str, error: UserError) -> None:
            if self._visual_event_runs_generation.get(request_key) != generation:
                return
            self._visual_event_runs_pending.discard(request_key)
            self.visual_event_runs_failed.emit(project_id, recording_id, error)

        self.runner.submit(
            lambda: event_port.list_event_runs(project_id, recording_id),
            task_id=f"visual_event_runs_{uuid4().hex}",
            on_succeeded=_on_succeeded,
            on_failed=_on_failed,
        )

    def load_aoi_event_runs(
        self,
        project_id: str,
        recording_id: str,
        preferred_run_id: str | None = None,
    ) -> None:
        """Load one recording's event-run catalog for the AOI surfaces.

        Same contract as :meth:`load_visual_event_runs` (background directory
        read, per-identity dedup, generation-guarded delivery) but with its
        own request pipeline and signal: the AOI/Review pages own a
        per-recording catalog and must not depend on the Event page's cache
        or on the identity-less ``runs_updated`` stream.
        """
        request_key = (str(project_id), str(recording_id))
        # A repeated page-entry refresh can share an already-running request.
        # An exact result (e.g. a finished detection run) always supersedes it
        # so its preferred run ID reaches the page.
        if request_key in self._aoi_event_runs_pending and not preferred_run_id:
            return
        generation = self._aoi_event_runs_generation.get(request_key, 0) + 1
        self._aoi_event_runs_generation[request_key] = generation
        self._aoi_event_runs_pending.add(request_key)
        event_port = self.event_port

        def _on_succeeded(_task_id: str, runs: list[EventRunDetailView]) -> None:
            if self._aoi_event_runs_generation.get(request_key) != generation:
                return
            self._aoi_event_runs_pending.discard(request_key)
            self.analysis_event_runs_updated.emit(
                request_key[0],
                request_key[1],
                runs,
                preferred_run_id or "",
            )

        def _on_failed(_task_id: str, error: UserError) -> None:
            if self._aoi_event_runs_generation.get(request_key) != generation:
                return
            self._aoi_event_runs_pending.discard(request_key)
            failure = error if isinstance(error, UserError) else UserError(
                "EVENT_RUN_CATALOG_LOAD_FAILED",
                self.tr("Reading the event catalogue failed"),
                str(error),
                True,
            )
            self.analysis_event_runs_failed.emit(
                request_key[0], request_key[1], failure
            )

        self.runner.submit(
            lambda: event_port.list_event_runs(request_key[0], request_key[1]),
            task_id=f"aoi_event_runs_{uuid4().hex}",
            on_succeeded=_on_succeeded,
            on_failed=_on_failed,
        )

    def save_preprocessing_config(
        self,
        project_id: str,
        recording_id: str,
        config: PreprocessingConfigView,
    ) -> None:
        if not self._context_is_ready() or self._context_key != (project_id, recording_id):
            self.error_occurred.emit(UserError(
                "ANALYSIS_CONTEXT_NOT_READY", self.tr("Analysis not ready"),
                self.tr("No recording selected yet."), False,
            ))
            return
        try:
            prov = self.prep_port.save_config(project_id, recording_id, config)
            self.preprocessing_config_saved.emit(prov)
            self.set_step_state("preprocessing", StepState.COMPLETED)
            if self._step_states.get("event_detection") == StepState.COMPLETED:
                self.set_step_state("event_detection", StepState.STALE)
        except UserError as e:
            self.error_occurred.emit(e)

    def load_preprocessing_config(self, project_id: str, recording_id: str) -> None:
        """Load the persisted preprocessing draft for the current recording."""
        if not self._context_is_ready() or self._context_key != (project_id, recording_id):
            self.error_occurred.emit(UserError(
                "ANALYSIS_CONTEXT_NOT_READY", self.tr("Analysis not ready"),
                self.tr("No recording selected yet."), False,
            ))
            return
        try:
            config = self.prep_port.get_config(project_id, recording_id)
            self.preprocessing_config_loaded.emit(config)
        except UserError as e:
            self.error_occurred.emit(e)

    # ------------------------------------------------------------------
    # EQA-1 result query APIs
    # ------------------------------------------------------------------

    def select_event_run(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> None:
        context_key = f"{project_id}/{recording_id}/{event_run_id}"
        try:
            run = next(
                (r for r in self.event_port.list_event_runs(project_id, recording_id)
                 if r.event_run_id == event_run_id),
                None,
            )
            if run is None:
                raise UserError("EVENT_RUN_NOT_FOUND", self.tr("Event record not found"), self.tr("The selected event run does not exist."), False)
            self.event_run_selected.emit(run)
        except UserError as e:
            self.event_query_failed.emit(f"run:{context_key}", e)

    def load_event_preview(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        start_us: int = 0,
        duration_us: int = 10_000_000,
    ) -> TaskHandle | None:
        context_key = f"{project_id}/{recording_id}/{event_run_id}"
        task_id = f"event_preview_{uuid4().hex}"

        def _fn() -> EventTimelineWindow:
            return self.event_port.get_timeline_window(
                project_id, recording_id, event_run_id, start_us, duration_us
            )

        def _on_success(tid: str, window: EventTimelineWindow):
            self._task_handles.pop(tid, None)
            current_key = f"{window.project_id}/{window.recording_id}/{window.event_run_id}"
            if current_key != context_key:
                return
            self.event_query_state_changed.emit(current_key, TaskState.SUCCEEDED)
            self.event_preview_loaded.emit(window)

        self.event_query_state_changed.emit(context_key, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=_on_success,
            on_failed=lambda tid, err: self.event_query_failed.emit(f"preview:{context_key}", err),
        )
        self._task_handles[task_id] = handle
        return handle

    def load_event_qa_summary(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> TaskHandle | None:
        context_key = f"{project_id}/{recording_id}/{event_run_id}"
        task_id = f"event_qa_{uuid4().hex}"

        def _fn() -> EventQASummaryView:
            return self.event_port.get_event_qa_summary(project_id, recording_id, event_run_id)

        def _on_success(tid: str, summary: EventQASummaryView):
            self._task_handles.pop(tid, None)
            current_key = f"{summary.project_id}/{summary.recording_id}/{summary.event_run_id}"
            if current_key != context_key:
                return
            self.event_query_state_changed.emit(current_key, TaskState.SUCCEEDED)
            self.event_qa_loaded.emit(summary)

        self.event_query_state_changed.emit(context_key, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=_on_success,
            on_failed=lambda tid, err: self.event_query_failed.emit(f"qa:{context_key}", err),
        )
        self._task_handles[task_id] = handle
        return handle

    def load_event_artifact_availability(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> TaskHandle | None:
        context_key = f"{project_id}/{recording_id}/{event_run_id}"
        task_id = f"event_artifact_{uuid4().hex}"

        def _fn() -> EventArtifactAvailabilityView:
            return self.event_port.get_event_artifact_availability(
                project_id, recording_id, event_run_id
            )

        def _on_success(tid: str, availability: EventArtifactAvailabilityView) -> None:
            self._task_handles.pop(tid, None)
            result_key = (
                f"{availability.project_id}/{availability.recording_id}/"
                f"{availability.event_run_id}"
            )
            if result_key != context_key:
                return
            self.event_query_state_changed.emit(
                f"artifact:{context_key}", TaskState.SUCCEEDED
            )
            self.artifact_availability_loaded.emit(availability)

        def _on_failed(tid: str, error: UserError) -> None:
            self._task_handles.pop(tid, None)
            self.event_query_failed.emit(f"artifact:{context_key}", error)

        self.event_query_state_changed.emit(
            f"artifact:{context_key}", TaskState.RUNNING
        )
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=_on_success,
            on_failed=_on_failed,
        )
        self._task_handles[task_id] = handle
        return handle

    # ------------------------------------------------------------------
    # EQA-2 export
    # ------------------------------------------------------------------

    def export_event_artifacts(
        self,
        command: ExportEventArtifactsCommand,
    ) -> TaskHandle | None:
        if self.event_export_port is None:
            self.error_occurred.emit(UserError(
                "EXPORT_NOT_AVAILABLE", self.tr("Export unavailable"),
                self.tr("Event export is not enabled in the current backend."), False,
            ))
            return None
        task_id = f"event_export_{uuid4().hex}"

        def _fn():
            return self.event_export_port.export(command)

        self.export_started.emit(command)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=lambda tid, receipt: self.export_completed.emit(receipt),
            on_failed=lambda tid, err: self.export_failed.emit(err),
        )
        self._task_handles[task_id] = handle
        return handle

    # ------------------------------------------------------------------
    # EQA-3 notes
    # ------------------------------------------------------------------

    def load_run_note(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> None:
        if self.notes_port is None:
            return
        try:
            note = self.notes_port.get_note(project_id, recording_id, run_id=event_run_id)
            self.note_loaded.emit(note)
        except UserError as e:
            self.error_occurred.emit(e)
            self.event_query_failed.emit(f"note:{project_id}/{recording_id}/{event_run_id}", e)

    def save_run_note(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        text: str,
    ) -> TaskHandle | None:
        if self.notes_port is None:
            self.error_occurred.emit(UserError(
                "NOTES_NOT_AVAILABLE", self.tr("Notes unavailable"),
                self.tr("Saving notes is not enabled in the current backend."), False,
            ))
            return None
        task_id = f"event_note_{uuid4().hex}"

        def _fn() -> RunNoteView:
            return self.notes_port.save_note(project_id, recording_id, event_run_id, text)

        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=lambda tid, note: self.note_saved.emit(note),
            on_failed=lambda tid, err: (
                self.error_occurred.emit(err),
                self.event_query_failed.emit(f"note:{project_id}/{recording_id}/{event_run_id}", err),
            ),
        )
        self._task_handles[task_id] = handle
        return handle

    def cancel_task(self, task_id: str) -> None:
        handle = self._task_handles.get(task_id)
        if handle is not None:
            self.task_state_changed.emit(task_id, TaskState.CANCELLING)
            handle.cancel()

    def retry(self) -> TaskHandle | None:
        if (
            self._last_batch_run_id
            and self._last_batch_project_id
            and self.event_batch_service is not None
        ):
            batch = self.event_batch_service.batch_port.get_batch_run(
                self._last_batch_project_id,
                self._last_batch_run_id,
            )
            if batch is not None:
                retry_ids = self.event_batch_service.batch_port.retryable_failed_recording_ids(
                    batch.project_id,
                    batch.batch_run_id,
                )
                if retry_ids:
                    return self.start_batch_pipeline(
                        batch.project_id,
                        retry_ids,
                        batch.detector_id,
                        dict(batch.parameters),
                        batch.preprocessing_config,
                        EventSourceMode(batch.source_mode),
                    )
        if self._last_pipeline_command is not None:
            return self.start_pipeline(self._last_pipeline_command)
        return None

    def retry_event_detection(self) -> TaskHandle | None:
        return self.retry()

    def _on_context_changed(self, context: ProjectContext | None) -> None:
        if context is None:
            self._context_key = None
            for step in (
                "preprocessing",
                "event_detection",
                "sync_preview",
                "visual_recognition",
                "aoi",
                "external_camera",
            ):
                self.set_step_state(step, StepState.NOT_CONFIGURED)
            self.runs_updated.emit([], "")
            return
        ready = context.recording_id is not None
        new_key = (context.project_id, context.recording_id) if context.recording_id else None
        changed_recording = new_key != self._context_key
        self._context_key = new_key
        if not ready:
            self.set_step_state("preprocessing", StepState.NOT_CONFIGURED)
            self.set_step_state("event_detection", StepState.NOT_CONFIGURED)
            self.set_step_state("sync_preview", StepState.NOT_CONFIGURED)
            self.runs_updated.emit([], "")
            return
        if changed_recording or self._step_states["preprocessing"] is StepState.NOT_CONFIGURED:
            self.set_step_state("preprocessing", StepState.READY)
            self.set_step_state("event_detection", StepState.READY)
            self.set_step_state("sync_preview", StepState.NOT_CONFIGURED)
            self.runs_updated.emit([], "")

    def load_group_qa(
        self,
        project_id: str,
        recording_ids: tuple[str, ...],
        batch_run_id: str | None = None,
    ) -> TaskHandle | None:
        query_key = f"group_qa:{project_id}/{','.join(recording_ids)}/{batch_run_id or ''}"
        task_id = f"group_qa_{uuid4().hex}"

        def _fn() -> GroupQASummaryView:
            return self.event_port.get_group_qa_summary(
                project_id, recording_ids, batch_run_id
            )

        def _on_success(tid: str, summary: GroupQASummaryView) -> None:
            self._task_handles.pop(tid, None)
            self.event_query_state_changed.emit(query_key, TaskState.SUCCEEDED)
            self.group_qa_loaded.emit(summary)

        def _on_failed(tid: str, exc: UserError) -> None:
            self._task_handles.pop(tid, None)
            error = exc if isinstance(exc, UserError) else UserError(
                "GROUP_QA_LOAD_FAILED",
                self.tr("Loading group QA failed"),
                str(exc),
                True,
            )
            self.event_query_failed.emit(query_key, error)
            self.error_occurred.emit(error)

        self.event_query_state_changed.emit(query_key, TaskState.RUNNING)
        handle = self.runner.submit(
            _fn,
            task_id=task_id,
            on_succeeded=_on_success,
            on_failed=_on_failed,
        )
        self._task_handles[task_id] = handle
        return handle

    def start_batch_pipeline(
        self,
        project_id: str,
        recording_ids: list[str],
        detector_id: str,
        parameters: dict,
        preprocessing_config: PreprocessingConfigView,
        source_mode: EventSourceMode = EventSourceMode.RECOMPUTE,
    ) -> str:
        if self.event_batch_service is None:
            self._reject_detection(UserError(
                "NO_BATCH_SERVICE",
                self.tr("No batch service"),
                self.tr("The batch processing service is not ready; batch event detection cannot start."),
                False,
            ))
            return ""

        task_id = f"batch_evt_{uuid4().hex[:8]}"
        cancellation = self._cancellation_factory()
        self._last_batch_run_id = None
        frozen_recording_ids = [str(rid) for rid in recording_ids]
        frozen_parameters = copy.deepcopy(dict(parameters or {}))
        frozen_preprocessing = copy.deepcopy(preprocessing_config)

        def _refresh_completed_batch_runs(batch_run_id: str) -> None:
            # Group QA must refresh on every terminal batch state; the
            # persisted batch envelope only gates which visual runs can be
            # refreshed, so a missing batch port must not leave QA stale.
            self.load_group_qa(project_id, tuple(frozen_recording_ids), batch_run_id=batch_run_id)
            batch_port = getattr(self.event_batch_service, "batch_port", None)
            batch = (
                batch_port.get_batch_run(project_id, batch_run_id)
                if batch_port is not None
                else None
            )
            if batch is None:
                return
            completed_run_ids = {
                str(result.recording_id): str(result.event_run_id)
                for result in getattr(batch, "recording_results", ())
                if str(getattr(result, "status", "")).casefold() == "completed"
                and getattr(result, "event_run_id", None)
            }
            for recording_id, event_run_id in completed_run_ids.items():
                self.load_visual_event_runs(
                    project_id,
                    recording_id,
                    preferred_run_id=event_run_id,
                )
            current = self.context_mgr.current_context
            if (
                current is not None
                and current.recording_id in completed_run_ids
            ):
                self.load_event_runs(
                    project_id,
                    current.recording_id,
                    preferred_run_id=completed_run_ids.get(current.recording_id),
                )

        def _batch_task():
            cmd = EventExtractionCommand(
                project_id=project_id,
                recording_id="",
                source_mode=source_mode,
                detector_id=detector_id,
                parameters=copy.deepcopy(frozen_parameters),
                preprocessing_config=copy.deepcopy(frozen_preprocessing),
            )

            def _progress_cb(evt: ProgressView) -> None:
                # evt is already a ProgressView emitted by EventBatchService;
                # overwrite task_id so it matches the controller's task_id
                from dataclasses import replace as dc_replace
                self.progress_changed.emit(dc_replace(evt, task_id=task_id))


            result = self.event_batch_service.run_batch(
                batch_run_id=task_id,
                project_id=project_id,
                recording_ids=list(frozen_recording_ids),
                command=cmd,
                cancellation=cancellation,
                progress=_progress_cb,
            )
            self.progress_changed.emit(ProgressView(
                task_id=task_id,
                stage=self.tr("Batch processing"),
                completed=1,
                total=1,
                percent=100.0,
                message=self.tr("Batch processing finished"),
            ))
            return result

        def _on_batch_succeeded(tid: str, batch_run_id: str) -> None:
            self._task_handles.pop(tid, None)
            self._last_batch_run_id = batch_run_id
            self._last_batch_project_id = project_id
            batch_port = getattr(self.event_batch_service, "batch_port", None)
            batch = None
            if batch_port is not None:
                try:
                    batch = batch_port.get_batch_run(project_id, batch_run_id)
                except Exception as exc:  # noqa: BLE001 - the task must still end
                    self.error_occurred.emit(exc if isinstance(exc, UserError) else UserError(
                        "BATCH_RECORD_LOAD_FAILED",
                        self.tr("Reading the batch result failed"),
                        str(exc),
                        True,
                    ))
            # Progress marks a task as running, so the final state is always sent last.
            all_failed = batch is not None and batch.status == "FAILED"
            self.task_state_changed.emit(
                tid, TaskState.FAILED if all_failed else TaskState.SUCCEEDED
            )
            if batch is not None and batch.status in {"COMPLETED_WITH_ISSUES", "FAILED"}:
                failed = [r for r in batch.recording_results if r.status == "FAILED"]
                reason = next((r.error_message for r in failed if r.error_message), "")
                message = self.tr("{failed} of {total} recordings failed.").format(
                    failed=len(failed), total=len(batch.recording_results)
                )
                error = UserError(
                    "BATCH_FAILED" if all_failed else "BATCH_COMPLETED_WITH_ISSUES",
                    self.tr("Batch processing failed")
                    if all_failed
                    else self.tr("Completed with issues"),
                    f"{message} {reason}".strip(),
                    True,
                )
                self.error_occurred.emit(error)
                self._emit_detection_failed(
                    project_id, error, [str(r.recording_id) for r in failed]
                )
            _refresh_completed_batch_runs(batch_run_id)
            current = self.context_mgr.current_context
            if (
                current is not None
                and current.recording_id in frozen_recording_ids
                and batch is None
            ):
                self.load_event_runs(project_id, current.recording_id)

        def _on_batch_failed(tid: str, error: UserError) -> None:
            self._task_handles.pop(tid, None)
            self.task_state_changed.emit(tid, TaskState.FAILED)
            self.error_occurred.emit(error)
            self._emit_detection_failed(project_id, error, [])
            # Recordings finished before the failure keep their results.
            _refresh_completed_batch_runs(tid)

        def _on_batch_cancelled(tid: str) -> None:
            self._task_handles.pop(tid, None)
            self._last_batch_run_id = tid
            self._last_batch_project_id = project_id
            self.task_state_changed.emit(tid, TaskState.CANCELLED)
            self.task_cancelled.emit(tid)
            _refresh_completed_batch_runs(tid)

        self.task_state_changed.emit(task_id, TaskState.RUNNING)
        handle = self.runner.submit(
            _batch_task,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=_on_batch_succeeded,
            on_failed=_on_batch_failed,
            on_cancelled=_on_batch_cancelled,
        )
        self._task_handles[task_id] = handle
        return task_id


    def _context_is_ready(self) -> bool:
        context = self.context_mgr.current_context
        return bool(
            context
            and context.recording_id
            and context.recording_id is not None
        )

    def _request_matches_ready_context(self, request: EventDetectionRequestView) -> bool:
        context = self.context_mgr.current_context
        return bool(
            self._context_is_ready()
            and context
            and request.project_id == context.project_id
            and request.recording_id == context.recording_id
        )
