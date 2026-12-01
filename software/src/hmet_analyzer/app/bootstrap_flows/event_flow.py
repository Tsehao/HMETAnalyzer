"""ApplicationBootstrap mixin: event detection page.

Event detection (Page5): shared scene player bridge, playback artifacts, gaze windows,
event-run catalog and pipeline start.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4
import numpy as np

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID, StepState
from hmet_analyzer.app.controllers.aoi_frame_controller import AoiFrameController
from hmet_analyzer.app.controllers.event_gaze_buffer import (
    EventGazePlaybackContext,
    EventGazeWindowBuffer,
    EventGazeWindowRequest,
)
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage


class EventFlowMixin:
    """Event detection (Page5): shared scene player bridge, playback artifacts, gaze
    windows, event-run catalog and pipeline start."""

    def _load_event_scene_recording(self, recording_id: str) -> None:
        """Load the selected Event scene video through the shared AOI player."""
        context = self.project_context.current_context
        if context is None or not recording_id:
            return
        self._begin_recording_load_measurement(
            "event", context.project_id, recording_id, source_id="original_scene"
        )
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id="original_scene"
        )
        selected_run_id = getattr(
            self.analysis_workspace.event_detection_page,
            "_visual_event_run_id",
            None,
        )
        self._load_event_playback_artifacts(
            context.project_id,
            recording_id,
            selected_run_id or NATIVE_EVENT_RUN_ID,
        )
        self.analysis_controller.load_visual_event_runs(
            context.project_id,
            recording_id,
        )

    def _event_page_accepts_recording(self, recording_id: str | None) -> bool:
        page = self.analysis_workspace.event_detection_page
        expected = getattr(page, "_visual_recording_id", None) or getattr(
            page, "_current_recording_id", None
        )
        return bool(expected and recording_id and expected == recording_id)

    def _set_event_scene_source(self, source) -> None:
        if (
            source is not None
            and getattr(source, "analysis_source_id", "original_scene") != "original_scene"
        ):
            return
        if self._event_page_accepts_recording(getattr(source, "recording_id", None)):
            self.analysis_workspace.event_detection_page.set_scene_video_source(source)

    def _set_event_scene_playback_state(self, state) -> None:
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            self.analysis_workspace.event_detection_page.set_scene_playback_state(state)

    def _set_event_scene_frame(self, presentation) -> None:
        if not (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == AnalysisPage.EVENTS
        ):
            return
        if getattr(self.aoi_frame_controller, "current_source_id", None) != "original_scene":
            return
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            page = self.analysis_workspace.event_detection_page
            page.set_scene_frame_presentation(presentation)
            self._request_event_gaze_window_at(presentation.frame_time_us)
            if self._recording_load_perf.enabled:
                self._record_recording_frame_milestone(
                    "event",
                    self.aoi_frame_controller.source,
                    presentation,
                    presented=True,
                )

    def _set_event_scene_error(self, error) -> None:
        if self._event_page_accepts_recording(
            self.aoi_frame_controller.current_recording_id
        ):
            self.analysis_workspace.event_detection_page.set_scene_video_error(error)

    def _load_event_playback_artifacts(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
    ) -> None:
        """Load Event-player artefacts once, without refreshing other pages."""
        page = self.analysis_workspace.event_detection_page
        source_id = str(
            getattr(self.aoi_frame_controller, "current_source_id", None)
            or "original_scene"
        )
        request_key = (project_id, recording_id, source_id, event_run_id)
        if self._event_playback_request_key == request_key:
            return
        self._event_playback_request_key = request_key
        self._event_gaze_published_bucket = None
        gaze_context = EventGazePlaybackContext(
            project_id=str(project_id),
            recording_id=str(recording_id),
            source_id=source_id,
            event_run_id=str(event_run_id),
        )
        self._event_gaze_window_buffer.activate(gaze_context)
        self._event_playback_load_generation = (
            getattr(self, "_event_playback_load_generation", 0) + 1
        )
        generation = self._event_playback_load_generation
        # Only the accepted request may clear the player; a deduplicated
        # request returns above and leaves the visible source untouched.
        page.begin_event_source_load(project_id, recording_id, event_run_id)

        def accepts_current_selection() -> bool:
            context = self.project_context.current_context
            return bool(
                generation == self._event_playback_load_generation
                and context is not None
                and context.project_id == project_id
                and self._event_page_accepts_recording(recording_id)
                and getattr(page, "_visual_event_run_id", None) == event_run_id
                and str(
                    getattr(self.aoi_frame_controller, "current_source_id", None)
                    or "original_scene"
                ) == source_id
                and self._event_gaze_window_buffer.context == gaze_context
                and self._event_gaze_window_buffer.generation
                == gaze_context_generation
            )

        gaze_context_generation = self._event_gaze_window_buffer.generation

        def gaze_loaded(_task_id: str, samples) -> None:
            if not accepts_current_selection():
                return
            self._event_gaze_window_buffer.add_seed(gaze_context, samples)
            target_time_ms = getattr(
                page,
                "current_frame_time_ms",
                getattr(page, "_scene_frame_time_ms", None),
            )
            if target_time_ms is None:
                target_time_ms = 0.0
            self._publish_event_gaze_samples(
                gaze_context,
                target_time_ms,
                force=True,
            )
            self._request_event_gaze_window_at(int(round(target_time_ms * 1000.0)))

        def events_loaded(_task_id: str, events) -> None:
            if accepts_current_selection():
                self.analysis_workspace.event_detection_page.set_events(list(events))

        def playback_failed(kind: str, error) -> None:
            accepted = accepts_current_selection()
            # Allow a later explicit selection to retry a failed request, while
            # never clearing a newer recording/run request.
            if self._event_playback_request_key == request_key:
                self._event_playback_request_key = None
            # Gaze and events load separately, so both failures are reported.
            if accepted:
                page.set_event_playback_failed(
                    project_id, recording_id, event_run_id, kind=kind, error=error
                )

        self.task_runner.submit(
            lambda: self.review_port.get_gaze_batch(
                project_id, recording_id, 0, 5000
            ),
            task_id=f"event_player_gaze_{uuid4().hex}",
            on_succeeded=gaze_loaded,
            on_failed=lambda _task_id, error: playback_failed("gaze", error),
        )
        self.task_runner.submit(
            lambda: self.review_port.get_events(
                project_id, recording_id, event_run_id
            ),
            task_id=f"event_player_events_{uuid4().hex}",
            on_succeeded=events_loaded,
            on_failed=lambda _task_id, error: playback_failed("events", error),
        )

    def _current_event_gaze_playback_context(self) -> EventGazePlaybackContext | None:
        context = self.project_context.current_context
        page = self.analysis_workspace.event_detection_page
        recording_id = str(
            getattr(self.aoi_frame_controller, "current_recording_id", None)
            or getattr(page, "_visual_recording_id", None)
            or ""
        )
        event_run_id = str(getattr(page, "_visual_event_run_id", None) or "")
        if (
            context is None
            or not context.project_id
            or not recording_id
            or not event_run_id
            or not self._event_page_accepts_recording(recording_id)
        ):
            return None
        source_id = str(
            getattr(self.aoi_frame_controller, "current_source_id", None)
            or "original_scene"
        )
        return EventGazePlaybackContext(
            project_id=str(context.project_id),
            recording_id=recording_id,
            source_id=source_id,
            event_run_id=event_run_id,
        )

    def _request_event_gaze_window_at(
        self,
        timestamp_us: int,
        *,
        force_publish: bool = False,
    ) -> None:
        """Queue a bounded Page5 gaze range from the accepted video PTS."""
        context = self._current_event_gaze_playback_context()
        if (
            context is None
            or context.source_id != "original_scene"
            or context != self._event_gaze_window_buffer.context
        ):
            return
        target_time_ms = int(timestamp_us) / 1000.0
        self._publish_event_gaze_samples(
            context,
            target_time_ms,
            force=force_publish,
        )
        request = self._event_gaze_window_buffer.request_for_time(
            target_time_ms
        )
        if request is not None:
            self._submit_event_gaze_window_request(request)

    def _publish_event_gaze_samples(
        self,
        context: EventGazePlaybackContext,
        timestamp_ms: float,
        *,
        force: bool = False,
    ) -> None:
        """Refresh the Page5 overlay when its cached playback bucket changes."""
        if (
            self._current_event_gaze_playback_context() != context
            or self._event_gaze_window_buffer.context != context
        ):
            return
        bucket_ms = int(np.floor(float(timestamp_ms) / EventGazeWindowBuffer.WINDOW_MS))
        published_key = (
            context,
            self._event_gaze_window_buffer.generation,
            bucket_ms,
        )
        if not force and published_key == self._event_gaze_published_bucket:
            return
        page = self.analysis_workspace.event_detection_page
        page.set_gaze_samples(
            list(self._event_gaze_window_buffer.samples_for_time(timestamp_ms)),
            has_gaze_data=self._event_gaze_window_buffer.has_gaze_samples(),
        )
        self._event_gaze_published_bucket = published_key

    def _submit_event_gaze_window_request(
        self,
        request: EventGazeWindowRequest,
    ) -> None:
        review_port = self.review_port

        def completed(_task_id: str, samples) -> None:
            if (
                self._current_event_gaze_playback_context() != request.context
                and self._event_gaze_window_buffer.context == request.context
            ):
                self._event_gaze_window_buffer.clear()
            try:
                accepted = self._event_gaze_window_buffer.finish(request, samples)
            except ValueError as exc:
                # The adapter also enforces this limit while paging. Treat an
                # oversized alternate-port result as a failed bounded read,
                # rather than allowing an exception to escape a Qt callback.
                log_event(
                    "event.gaze_window_rejected",
                    "An event gaze window exceeded its playback sample limit",
                    level="WARNING",
                    project_id=request.context.project_id,
                    recording_id=request.context.recording_id,
                    start_us=request.start_us,
                    end_us=request.end_us,
                    error=str(exc),
                )
                accepted = False
            if accepted and self._current_event_gaze_playback_context() == request.context:
                page = self.analysis_workspace.event_detection_page
                target_time_ms = getattr(
                    page,
                    "current_frame_time_ms",
                    getattr(page, "_scene_frame_time_ms", None),
                )
                if target_time_ms is None:
                    target_time_ms = request.target_time_ms
                self._publish_event_gaze_samples(
                    request.context,
                    target_time_ms,
                    force=True,
                )
            self._pump_event_gaze_window_requests()

        def failed(_task_id: str, _error) -> None:
            if (
                self._current_event_gaze_playback_context() != request.context
                and self._event_gaze_window_buffer.context == request.context
            ):
                self._event_gaze_window_buffer.clear()
            self._event_gaze_window_buffer.fail(request)
            self._pump_event_gaze_window_requests()

        self.task_runner.submit(
            lambda: review_port.get_gaze_window(
                request.context.project_id,
                request.context.recording_id,
                request.start_us,
                request.end_us,
            ),
            task_id=f"event_player_gaze_window_{uuid4().hex}",
            on_succeeded=completed,
            on_failed=failed,
            context={
                "project_id": request.context.project_id,
                "recording_id": request.context.recording_id,
                "analysis_source_id": request.context.source_id,
                "event_run_id": request.context.event_run_id,
                "start_us": request.start_us,
                "end_us": request.end_us,
                "prefetch": request.prefetch,
            },
        )

    def _pump_event_gaze_window_requests(self) -> None:
        request = self._event_gaze_window_buffer.take_next_request()
        if request is not None:
            self._submit_event_gaze_window_request(request)

    def _ensure_event_page_artifacts(self, recording_id: str | None) -> None:
        """Load Event-page playback artifacts + native QA on first entry.

        These are parquet-level reads (gaze batch, events, QA aggregation).
        Running them in the project-open burst froze the GUI thread while
        they fought the summary read for the GIL, so they start only when
        the Event page actually becomes visible — once per
        (project, recording); a run selection keeps its own reload path.
        """
        context = self.project_context.current_context
        target = str(recording_id or "").strip()
        if context is None or not target:
            return
        key = (str(context.project_id), target)
        if self._event_page_artifacts_key == key:
            return
        self._event_page_artifacts_key = key
        self._load_event_playback_artifacts(
            context.project_id, target, NATIVE_EVENT_RUN_ID
        )
        self.analysis_controller.load_event_qa_summary(
            context.project_id, target, NATIVE_EVENT_RUN_ID
        )

    def _pause_event_playback(self) -> None:
        """Pause the shared player and clear any Review-only thumbnail work."""
        self.aoi_frame_controller.pause()
        # ``AoiFrameController.pause`` replays the last Review thumbnail
        # request when one exists.  Event Detection has no filmstrip, so clear
        # that UI-only request immediately after the pause.
        self.aoi_frame_controller.request_thumbnail_frames(())

    def _play_event_playback(self) -> None:
        """Start Event Detection playback without carrying Review thumbnails."""
        self.aoi_frame_controller.request_thumbnail_frames(())
        self.aoi_frame_controller.play()

    def _reload_event_runs(self, preferred_run_id: str | None = None) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.load_event_runs(
                context.project_id,
                context.recording_id,
                preferred_run_id=preferred_run_id,
            )

    def _publish_event_catalog(
        self,
        project_id: str,
        recording_id: str,
        detectors,
        event_runs,
    ) -> None:
        """Deliver the fast event-catalog tier: detectors + run directory."""
        controller = self.analysis_controller
        controller.detectors_updated.emit(list(detectors))
        if event_runs:
            controller.set_step_state("event_detection", StepState.COMPLETED)
        controller.runs_updated.emit(list(event_runs), "")
        # Identity-scoped seeding so the AOI/Review per-recording catalogs are
        # populated by the same read (Phase 1 recovery contract).
        controller.analysis_event_runs_updated.emit(
            project_id, recording_id, list(event_runs), ""
        )

    def _apply_event_run_catalog_to_aoi_pages(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str | None = None,
    ) -> None:
        """Deliver an identified catalog to both AOI surfaces.

        The controller signal already carries the query identity; this gate
        adds the project boundary so a result from a closed or switched-away
        project can never reach the current pages.
        """
        context = self.project_context.current_context
        if context is None or str(context.project_id) != str(project_id):
            return
        workspace = self.analysis_workspace
        for page in (
            workspace.aoi_page,
            workspace.aoi_review_page,
            workspace.epoch_labeling_page,
            workspace.gps_epoch_page,
            workspace.epoch_review_page,
        ):
            page.set_event_run_options_for_recording(
                project_id, recording_id, runs, preferred_run_id
            )

    def _on_analysis_event_runs_updated(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str,
    ) -> None:
        self._apply_event_run_catalog_to_aoi_pages(
            project_id,
            recording_id,
            runs,
            str(preferred_run_id or "").strip() or None,
        )

    def _on_analysis_event_runs_failed(
        self,
        project_id: str,
        recording_id: str,
        error,
    ) -> None:
        context = self.project_context.current_context
        if context is None or str(context.project_id) != str(project_id):
            return
        workspace = self.analysis_workspace
        for page in (
            workspace.aoi_page,
            workspace.aoi_review_page,
            workspace.epoch_labeling_page,
            workspace.gps_epoch_page,
            workspace.epoch_review_page,
        ):
            page.set_event_run_catalog_error(project_id, recording_id, error)

    def _on_visual_event_runs_updated_for_aoi_catalog(
        self,
        project_id: str,
        recording_id: str,
        runs,
        preferred_run_id: str,
    ) -> None:
        """Detection/batch completion refresh: update the matching catalogs.

        The preferred run id in this stream belongs to the Event page's
        player; AOI keeps its own remembered selection rule, so the catalog
        is applied without a preference.
        """
        del preferred_run_id
        self._apply_event_run_catalog_to_aoi_pages(
            project_id,
            recording_id,
            runs,
            None,
        )

    def _on_aoi_page_event_source_selected(
        self,
        recording_id: str,
        source_kind: str,
        event_run_id: str,
    ) -> None:
        """Load the swim-lane events for the AOI page's selected (source × run).

        A concrete local run (or the device-native sentinel) loads through
        the review controller with that explicit run id; a source-level
        external selection is intentionally ignored here because the
        immutable Sync overlay owns the lanes in that mode.
        """
        context = self.project_context.current_context
        if context is None:
            return
        recording_id = str(recording_id or "").strip()
        run_id = str(event_run_id or "").strip()
        if not recording_id:
            return
        if not run_id or run_id.startswith("sync:"):
            # Source-level external event pin: overlay authority, no
            # review-events load.
            return
        self.review_controller.load_events_async(
            context.project_id,
            recording_id,
            NATIVE_EVENT_RUN_ID if run_id == NATIVE_EVENT_RUN_ID else run_id,
        )

    def _forward_review_events_to_aoi_page(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        events,
    ) -> None:
        """Apply review events to AOI Page6 lanes only when they still match.

        The page records the (recording × run) pair it currently expects; a
        response from a foreign run or recording — e.g. a late Page5 load —
        is dropped here so it can never overwrite the operator's selection.
        Page7/Epoch keep their own unfiltered ``events_loaded`` consumers.
        """
        del project_id  # the page scopes its expectation per recording
        page = self.analysis_workspace.aoi_page
        expected = page.expected_events_context()
        if expected is None:
            return
        if str(recording_id or "") != expected[0] or str(event_run_id or "") != expected[1]:
            return
        page.set_events(events)

    def _save_preprocessing_draft(self, config) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.save_preprocessing_config(
                context.project_id,
                context.recording_id,
                config,
            )

    def _load_preprocessing_draft(self) -> None:
        context = self.project_context.current_context
        if context is not None and context.recording_id is not None:
            self.analysis_controller.load_preprocessing_config(
                context.project_id,
                context.recording_id,
            )

    def _start_pipeline(self, command) -> None:
        context = self.project_context.current_context
        project_id = getattr(command, "project_id", "") or (context.project_id if context else "")
        if not project_id:
            return
        from dataclasses import replace
        full_command = replace(command, project_id=project_id) if command.project_id != project_id else command
        self.analysis_controller.start_scoped_pipeline(full_command)
