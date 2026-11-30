"""ApplicationBootstrap mixin: analysis context refresh.

Project-wide analysis context refresh after a project/recording change.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from uuid import uuid4

from hmet_analyzer.app.viewmodels.aoi_define_vm import MappingAvailabilityState
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from headgaze_v01.api.errors import HeadGazeError
from hmet_analyzer.infrastructure.logging.logger import log_event
from PySide6.QtCore import QCoreApplication


class AnalysisContextFlowMixin:
    """Project-wide analysis context refresh after a project/recording change."""

    def _submit_preprocessing_method_catalog(self, context_generation: int) -> None:
        """Load the Core preprocessing method catalogue off the GUI thread.

        The catalogue is a static registry read (independent of the recording),
        so it is delivered for every project context. A failure is logged and
        an empty list is pushed; the Events page then shows the current config
        read-only.
        """
        preprocessing_port = getattr(self, "preprocessing_port", None)
        workspace = self.analysis_workspace

        def _read_preprocessing_methods():
            if preprocessing_port is None:
                return []
            try:
                return list(preprocessing_port.list_preprocessing_methods())
            except Exception as error:
                log_event(
                    "preprocessing_method_catalog_failed",
                    "Preprocessing method catalogue could not be loaded",
                    level="WARNING",
                    exc=error,
                )
                return []

        def _preprocessing_methods_loaded(_task_id: str, methods) -> None:
            if context_generation != self._analysis_context_generation:
                return
            workspace.event_detection_page.set_preprocessing_methods(methods)

        self.task_runner.submit(
            _read_preprocessing_methods,
            task_id=f"preprocessing_methods_{uuid4().hex}",
            on_succeeded=_preprocessing_methods_loaded,
            on_failed=self._on_background_refresh_failed,
        )

    def _refresh_analysis_context(self, context) -> None:
        workspace = self.analysis_workspace
        self._analysis_context_generation += 1
        context_generation = self._analysis_context_generation
        self._sync_sources_refresh_seq += 1
        self._sync_sources_inflight_key = None
        self._sync_sources_last_signature = None
        # A new analysis context supersedes every source overlay worker from
        # the previous project/recording snapshot.  The worker itself is not
        # forcibly cancelled, but its callbacks must fail the generation gate
        # and the next loader call must be allowed to create one fresh pair.
        self._analysis_source_overlay_generation += 1
        self._analysis_source_overlay_active_key = None
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_inflight = None
        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        catalog_project_id = (
            str(context.project_id) if getattr(context, "project_id", None) else None
        )
        if catalog_project_id != self._aoi_event_catalog_project_id:
            self._aoi_event_catalog_project_id = catalog_project_id
            workspace.aoi_page.clear_event_run_catalog()
            workspace.aoi_review_page.clear_event_run_catalog()
            workspace.epoch_labeling_page.clear_event_run_catalog()
            workspace.gps_epoch_page.clear_event_run_catalog()
            self._epoch_menu_event_preferences = {}
            self._epoch_revision_refresh_scopes.clear()
        if context is None:
            # A held heavy snapshot belongs to the project being left.
            self._deferred_heavy_snapshot = None
            # Invalidate project-scoped views and stop streams before the
            # next project can be selected. No backend loaders should run for
            # an empty project context.
            workspace.aoi_page.set_mapping_availability_state(
                MappingAvailabilityState.NO_MAPPING
            )
            workspace.aoi_review_page.set_mapping_availability_state(
                MappingAvailabilityState.NO_MAPPING
            )
            workspace.aoi_page.set_library_asset_root(None)
            workspace.aoi_review_page.set_current_recording(None)
            workspace.event_detection_page.reset_task_view()
            workspace.event_detection_page.set_context(None, data_ready=False)
            workspace.event_detection_page.set_project_context(None, None)
            workspace.event_detection_page.set_detectors([])
            workspace.event_detection_page.set_event_runs([])
            workspace.run_monitor_page.set_recordings(())
            self.aoi_controller.clear_context()
            self.sync_preview_controller.pause()
            self.sync_preview_controller.pause_external()
            self.aoi_frame_controller.pause()
            self.epoch_labeling_controller.pause()
            return
        # Recording choices and persisted mapping provenance are loaded by
        # separate workers.  Mark both AOI surfaces LOADING before the fast
        # recording callback can be clicked; an empty registry at this point
        # is not evidence that mapping was never run.
        workspace.aoi_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        workspace.aoi_review_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        asset_root = None
        if context.project_id:
            try:
                asset_root = self.engine.project_path(context.project_id)
            except HeadGazeError:
                # Some controller/page tests use a lightweight placeholder
                # project id. Missing preview assets must never prevent the
                # analysis workspace from refreshing its real data views.
                asset_root = None
        workspace.aoi_page.set_library_asset_root(asset_root)
        workspace.aoi_review_page.set_library_asset_root(asset_root)
        workspace.aoi_review_page.set_current_recording(context.recording_id)
        workspace.event_detection_page.reset_task_view()
        workspace.event_detection_page.set_context(
            context.recording_id,
            data_ready=context.recording_id is not None,
        )
        workspace.event_detection_page.set_project_context(
            context.project_id, context.recording_id
        )
        self._submit_preprocessing_method_catalog(context_generation)
        workspace.run_monitor_page.set_context(context)
        workspace.update_step_states(self.analysis_controller.step_states)

        # Stop the old stream immediately.  FFmpeg process reaping is
        # asynchronous, so changing project/recording no longer waits on the
        # previous raw-video pipe.
        self.sync_preview_controller.pause()
        self.sync_preview_controller.pause_external()
        self.aoi_frame_controller.pause()
        self.epoch_labeling_controller.pause()
        self.aoi_controller.set_context(
            context.project_id,
            context.recording_id,
        )
        if context.recording_id is None:
            workspace.event_detection_page.set_detectors([])
            workspace.event_detection_page.set_event_runs([])
            self.sync_preview_controller.set_recording_choices(
                context.project_id, (), None
            )
            self.aoi_frame_controller.set_recording_choices(
                context.project_id, (), None
            )
            self.epoch_labeling_controller.set_recording_choices(
                context.project_id, (), None
            )
            return

        project_id = context.project_id
        recording_id = context.recording_id
        event_port = self.event_port
        sync_port = self.sync_preview_port
        review_port = self.review_port

        # Recording metadata is independent of mapping provenance, gaze
        # batches, and detector metadata.  Publish this small payload as soon
        # as it is available so Event can paint its left browser and begin the
        # existing scene-video decode without waiting for the heavier snapshot
        # below.  The full snapshot still owns eligibility and event results.
        def _read_epoch_recording_choices():
            return tuple(sync_port.list_recording_choices(project_id))

        def _epoch_recording_choices_loaded(_task_id: str, choices) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return
            self._analysis_recording_choices = tuple(choices)
            workspace.event_detection_page.set_recording_choices(
                self._analysis_recording_choices, recording_id
            )
            self.aoi_frame_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            self.sync_preview_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            # Event-page playback artifacts and the native QA summary are
            # parquet-level reads (gaze, events) whose open-time preheat
            # collided with the summary read and froze the GUI thread for
            # seconds; they now load on the Event page's first entry per
            # (project, recording) via ``_ensure_event_page_artifacts``.
            scope = self._project_ready_scope
            if scope is not None and self._analysis_recording_choices:
                scope.hold("epoch_initial")
            self.epoch_labeling_controller.set_recording_choices(
                project_id, self._analysis_recording_choices, recording_id
            )
            if scope is not None and self._analysis_recording_choices:
                self._project_ready_epoch_generation = self.epoch_labeling_controller._generation

        self.task_runner.submit(
            _read_epoch_recording_choices,
            task_id=f"epoch_recording_choices_{uuid4().hex}",
            on_succeeded=_epoch_recording_choices_loaded,
            on_failed=self._on_background_refresh_failed,
        )

        # Fast catalog tier: detectors and the event-run directory are small
        # manifest reads.  Delivering them ahead of the heavier snapshot lets
        # the Event/AOI selectors populate without waiting for gaze, mapping
        # provenance and analysis-source discovery to finish.
        def _read_catalog():
            errors: list[tuple[str, Exception]] = []

            def catalog_read(label, fn, default):
                try:
                    return fn()
                except Exception as error:
                    errors.append((label, error))
                    return default

            return {
                "detectors": catalog_read(
                    "detectors",
                    lambda: event_port.list_detectors(
                        project_id=project_id,
                        recording_id=recording_id,
                    ),
                    [],
                ),
                "event_runs": catalog_read(
                    "event_runs",
                    lambda: event_port.list_event_runs(project_id, recording_id),
                    [],
                ),
                "errors": errors,
            }

        def _catalog_loaded(_task_id: str, catalog) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return
            for label, error in catalog["errors"]:
                user_error = error if isinstance(error, UserError) else UserError(
                    code=f"{label.upper()}_LOAD_FAILED",
                    title=QCoreApplication.translate("AnalysisContextFlowMixin", "Analysis data load failed"),
                    message=str(error),
                    retryable=True,
                )
                self.analysis_controller.error_occurred.emit(user_error)
            self._publish_event_catalog(
                project_id,
                recording_id,
                catalog["detectors"],
                catalog["event_runs"],
            )

        self.task_runner.submit(
            _read_catalog,
            task_id=f"analysis_catalog_{uuid4().hex}",
            on_succeeded=_catalog_loaded,
            on_failed=self._on_background_refresh_failed,
        )

        def _read_snapshot():
            errors = []

            def read_or_default(label, fn, default):
                try:
                    return fn()
                except Exception as error:
                    errors.append((label, error))
                    return default

            recording_choices = tuple(
                read_or_default(
                    "recording_choices",
                    lambda: tuple(sync_port.list_recording_choices(project_id)),
                    (),
                )
            )
            analysis_sources = tuple(
                read_or_default(
                    "analysis_sources",
                    lambda: tuple(self.analysis_source_port.list_sources(project_id)),
                    (),
                )
            )
            analysis_sources_by_recording: dict[str, list[object]] = {}
            selected_source_by_recording: dict[str, str] = {}
            for source in analysis_sources:
                source_recording_id = str(getattr(source, "recording_id", "") or "")
                if source_recording_id:
                    analysis_sources_by_recording.setdefault(
                        source_recording_id, []
                    ).append(source)
                    if bool(getattr(source, "selected", False)):
                        selected_source_by_recording[source_recording_id] = str(
                            getattr(source, "source_id", "") or "original_scene"
                        )
            mapping_runs_by_recording = {}
            mapping_runs_load_failures = []
            list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
            if callable(list_mapping_runs):
                for choice in recording_choices:
                    recording_id_value = str(getattr(choice, "recording_id", "") or "")
                    if not recording_id_value:
                        continue
                    try:
                        source_id = selected_source_by_recording.get(
                            recording_id_value,
                            "original_scene",
                        )
                        runs = tuple(
                            list_mapping_runs(
                                project_id,
                                recording_id_value,
                                source_id,
                            )
                        )
                        if not runs:
                            try:
                                unscoped = tuple(
                                    list_mapping_runs(project_id, recording_id_value, None)
                                )
                                if unscoped:
                                    runs = unscoped
                            except Exception:
                                pass
                        mapping_runs_by_recording[recording_id_value] = runs
                    except TypeError as error:
                        source_id = selected_source_by_recording.get(
                            recording_id_value,
                            "original_scene",
                        )
                        if (
                            source_id != "original_scene"
                            or (
                                "analysis_source_id" not in str(error)
                                and "positional" not in str(error)
                            )
                        ):
                            errors.append(("mapping_runs", error))
                            mapping_runs_load_failures.append(recording_id_value)
                            continue
                        try:
                            mapping_runs_by_recording[recording_id_value] = tuple(
                                list_mapping_runs(project_id, recording_id_value)
                            )
                        except Exception as retry_error:
                            errors.append(("mapping_runs", retry_error))
                            mapping_runs_load_failures.append(recording_id_value)
                    except Exception as error:
                        # Mapping provenance is optional decoration for the
                        # AOI recording list; a metadata read failure must not
                        # block the rest of the analysis context.
                        log_event(
                            "analysis.mapping_runs_load_skipped",
                            "Mapping run metadata unavailable for recording",
                            level="WARNING",
                            project_id=project_id,
                            recording_id=recording_id_value,
                            error=error,
                        )
                        mapping_runs_load_failures.append(recording_id_value)

            # The choice flags are computed by the same strict scene-path and
            # external-resolver probes that get_video_pair uses, but as pure
            # file-existence checks that never run ffprobe or a full-file
            # hash.  Deriving the flag from the already-loaded choices keeps
            # first analysis open off the per-recording video descriptor;
            # full descriptors are only built when an external preview is
            # actually opened (active recording first).
            external_videos_by_recording: dict[str, bool] = {
                str(getattr(choice, "recording_id", "") or ""): bool(
                    getattr(choice, "video_available", False)
                    and getattr(choice, "has_external_video", False)
                )
                for choice in recording_choices
                if str(getattr(choice, "recording_id", "") or "")
            }

            return {
                # Detectors and event runs moved to the fast catalog task
                # (``_read_catalog``) so the selectors paint before this
                # heavier batch returns.
                "recording_choices": recording_choices,
                "analysis_sources_by_recording": analysis_sources_by_recording,
                "mapped_source_ids_by_recording": self._mapped_source_ids_by_recording(
                    project_id, analysis_sources_by_recording
                ),
                "external_videos_by_recording": external_videos_by_recording,
                "mapping_runs_by_recording": mapping_runs_by_recording,
                "mapping_runs_load_failures": tuple(mapping_runs_load_failures),
                "gaze_samples": read_or_default(
                    "gaze_samples",
                    lambda: review_port.get_gaze_batch(
                        project_id,
                        recording_id,
                        0,
                        5000,
                    ),
                    [],
                ),
                "eligibility": read_or_default(
                    "eligibility",
                    lambda: event_port.get_recordings_eligibility(project_id),
                    [],
                ),
                "errors": errors,
            }

        def _snapshot_loaded(_task_id: str, snapshot) -> None:
            current = self.project_context.current_context
            if (
                context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
                or current.recording_id != recording_id
            ):
                return

            for label, error in snapshot["errors"]:
                user_error = error if isinstance(error, UserError) else UserError(
                    code=f"{label.upper()}_LOAD_FAILED",
                    title=QCoreApplication.translate("AnalysisContextFlowMixin", "Analysis data load failed"),
                    message=str(error),
                    retryable=True,
                )
                self.analysis_controller.error_occurred.emit(user_error)

            # Detectors and the event-run catalog are delivered by the fast
            # catalog task (``_catalog_loaded``); this batch owns the heavier
            # context payloads below.
            self.analysis_controller.eligibility_loaded.emit(
                list(snapshot["eligibility"])
            )
            self.review_controller.gaze_batch_loaded.emit(
                list(snapshot["gaze_samples"])
            )

            choices = tuple(snapshot["recording_choices"])
            previous_choices = tuple(self._analysis_recording_choices)
            self._analysis_recording_choices = choices
            if not (
                previous_choices == choices
                and getattr(self.sync_preview_controller, "_active_project_id", None)
                == project_id
                and getattr(self.sync_preview_controller, "_active_recording_id", None)
                == recording_id
            ):
                self.sync_preview_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
            # The fast recording-choice task normally already owns this
            # selection and has started the decoder.  Avoid invalidating that
            # in-flight first-frame request when the slower metadata snapshot
            # finishes; retain the original path as a fallback if it raced or
            # failed.
            if not (
                previous_choices == choices
                and self.aoi_frame_controller.current_recording_id == recording_id
            ):
                self.aoi_frame_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
            analysis_sources_by_recording = dict(
                snapshot.get("analysis_sources_by_recording", {})
            )
            external_videos_by_recording = dict(
                snapshot.get("external_videos_by_recording", {})
            )
            project_context = self.project_context.current_context
            project_name = (
                getattr(project_context, "name", "") if project_context else ""
            )
            if hasattr(self.analysis_workspace.aoi_page, "set_project_context"):
                self.analysis_workspace.aoi_page.set_project_context(
                    project_id, project_name
                )
            if hasattr(
                self.analysis_workspace.aoi_page, "set_external_videos_by_recording"
            ):
                self.analysis_workspace.aoi_page.set_external_videos_by_recording(
                    external_videos_by_recording
                )
            self.analysis_workspace.aoi_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.aoi_review_page.set_mapped_source_ids_by_recording(
                snapshot.get("mapped_source_ids_by_recording", {})
            )
            self.analysis_workspace.aoi_review_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.epoch_labeling_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.gps_epoch_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            self.analysis_workspace.run_monitor_page.set_analysis_sources_by_recording(
                analysis_sources_by_recording
            )
            if hasattr(self.analysis_workspace.event_detection_page, "set_analysis_sources_by_recording"):
                self.analysis_workspace.event_detection_page.set_analysis_sources_by_recording(
                    analysis_sources_by_recording
                )
            self._load_analysis_source_overlay(project_id, recording_id)
            mapping_runs_by_recording = dict(snapshot["mapping_runs_by_recording"])
            # A transient read failure must not turn a previously discovered
            # completed mapping into an unavailable Review row.  Keep the
            # last known value for failed recordings while still replacing
            # successful/empty reads from the current project snapshot.
            for failed_recording_id in snapshot.get("mapping_runs_load_failures", ()):
                for page in (
                    self.analysis_workspace.aoi_page,
                    self.analysis_workspace.aoi_review_page,
                ):
                    previous_runs = page.mapping_runs_for_recording(
                        failed_recording_id
                    )
                    if previous_runs:
                        mapping_runs_by_recording[failed_recording_id] = previous_runs
                        break
            self.analysis_workspace.aoi_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            self.analysis_workspace.aoi_review_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            if (
                choices
                and snapshot.get("mapping_runs_load_failures")
                and not mapping_runs_by_recording
            ):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                self.analysis_workspace.aoi_review_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
            self.analysis_workspace.sync_preview_page.set_external_videos_by_recording(
                snapshot.get("external_videos_by_recording", {})
            )
            self.analysis_workspace.sync_preview_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            for page_name in ("epoch_labeling_page", "gps_epoch_page", "epoch_review_page"):
                page = getattr(self.analysis_workspace, page_name, None)
                setter = getattr(page, "set_mapping_runs_by_recording", None)
                if callable(setter):
                    setter(mapping_runs_by_recording)
            self.epoch_labeling_controller.set_mapping_run_ids(
                self.analysis_workspace.aoi_review_page.mapping_runs_for_recording(
                    recording_id
                )
            )
            # ``set_recording_choices`` selects the active video row, but it
            # deliberately does not emit the user-only ``recording_selected``
            # signal.  Without this initialization path the first Review
            # screen can show the mapped recording and its video while the
            # fixation index is still empty, which makes the AOI lane and the
            # operation card look like there is no mapping.  Reuse the normal
            # Review loader; it detects an already-loaded video and does not
            # reload the decoder or trigger the Define dirty guard.
            review_page = self.analysis_workspace.aoi_review_page
            if (
                self._review_page_is_visible()
                and recording_id
                and review_page.review_recording_available(recording_id)
            ):
                self._load_aoi_review_recording(recording_id)
                self._load_aoi_review_frame_data()
            log_event(
                "analysis.mapping_runs_loaded",
                "AOI mapping availability loaded for analysis recordings",
                level="INFO",
                project_id=project_id,
                recording_id=recording_id,
                recording_count=len(choices),
                mapped_recording_count=sum(
                    bool(run_ids) for run_ids in mapping_runs_by_recording.values()
                ),
                failed_recording_count=len(
                    snapshot.get("mapping_runs_load_failures", ())
                ),
            )
            self.review_controller.load_events_async(
                project_id,
                recording_id,
                NATIVE_EVENT_RUN_ID,
            )
            # The Epoch browser normally received the choices from the fast
            # task above.  Retain this fallback for a failed/racing fast task
            # without resetting the page and restarting its source load.
            if tuple(self._analysis_recording_choices) != choices:
                scope = self._project_ready_scope
                if scope is not None and choices:
                    scope.hold("epoch_initial")
                self.epoch_labeling_controller.set_recording_choices(
                    project_id, choices, recording_id
                )
                if scope is not None and choices:
                    self._project_ready_epoch_generation = self.epoch_labeling_controller._generation

        def _snapshot_failed(_task_id: str, error) -> None:
            if context_generation != self._analysis_context_generation:
                return
            user_error = error if isinstance(error, UserError) else UserError(
                code="ANALYSIS_CONTEXT_LOAD_FAILED",
                title=QCoreApplication.translate("AnalysisContextFlowMixin", "Analysis context load failed"),
                message=str(error),
                retryable=True,
            )
            self.analysis_controller.error_occurred.emit(user_error)

        task_id = f"analysis_context_{uuid4().hex}"
        self._analysis_context_task_id = task_id

        def _submit_heavy_snapshot() -> None:
            self.task_runner.submit(
                _read_snapshot,
                task_id=task_id,
                on_succeeded=_snapshot_loaded,
                on_failed=_snapshot_failed,
            )

        if self._pending_project_open_id is not None:
            # During the staged open the summary read (the home-ready
            # boundary) is already saturating the GIL; submitting the heavy
            # context tier in parallel froze the GUI thread for seconds
            # exactly when the user starts switching pages.  Hold it until
            # the summary lands (or the fallback timer fires); recording
            # switches outside an open are unaffected.
            scope = self._project_ready_scope
            if scope is not None:
                scope.hold("analysis_snapshot_deferred")
                def submit_scoped_snapshot() -> None:
                    try:
                        scope.run(_submit_heavy_snapshot)
                    finally:
                        scope.release("analysis_snapshot_deferred")
                self._deferred_heavy_snapshot = submit_scoped_snapshot
            else:
                self._deferred_heavy_snapshot = _submit_heavy_snapshot
            # Summary readiness explicitly submits this tier; no timer races
            # work into the interaction window after project completion.
        else:
            _submit_heavy_snapshot()

    def _flush_deferred_heavy_snapshot(self) -> None:
        """Submit the held heavy snapshot tier exactly once."""
        pending = self._deferred_heavy_snapshot
        self._deferred_heavy_snapshot = None
        if pending is not None:
            pending()
