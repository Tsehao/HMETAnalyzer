"""ApplicationBootstrap mixin: analysis sources and overlays.

Analysis-source selection (original_scene / sync:*), recording-load telemetry, source
overlay loading and Sync source refresh.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from dataclasses import replace
from time import sleep
from typing import Any
from uuid import uuid4
import numpy as np

from PySide6.QtCore import QTimer

from hmet_analyzer.app import foreground_activity
from hmet_analyzer.app.controllers.epoch_labeling_controller import EpochLabelingController
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from hmet_analyzer.app.viewmodels.derived_cache import gaze_index
from hmet_analyzer.app.viewmodels.timeline_model import event_blocks
from hmet_analyzer.app.workers.task_runner import TaskRunner
from hmet_analyzer.application.dto.review import EventItemView, GazeSampleView
from hmet_analyzer.application.dto.common import TaskState
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.gaze_display import fixation_key, review_blocks, smoothed_fixation_points
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.infrastructure.observability.review_playback_perf import ReviewPlaybackMetrics

from hmet_analyzer.app.bootstrap_flows._shared import (
    _log_analysis_overlay_event,
    _overlay_count,
)
from PySide6.QtCore import QCoreApplication


# Pages that draw the gaze dot and trail over the video. Nothing else reads the
# whole recording's overlay samples, so they are loaded for these pages only.
_AOI_GAZE_PAGES = (AnalysisPage.AOI_DEFINE, AnalysisPage.AOI_REVIEW)
_GPS_GAZE_PAGES = (AnalysisPage.GPS_EPOCH, AnalysisPage.EPOCH_REVIEW)
_GAZE_PAGES = (*_AOI_GAZE_PAGES, AnalysisPage.EPOCH, *_GPS_GAZE_PAGES)

# Read around the shown frame while the rest of the recording is loading.
_NEAR_GAZE_FRAMES_BEFORE = 60
_NEAR_GAZE_FRAME_COUNT = 600

# Converting this many samples for an Epoch page takes long enough to slow the
# page down while it is still opening, so it starts a moment later.
_LARGE_GAZE_SAMPLE_COUNT = 10_000
_LARGE_GAZE_DELAY_MS = 500
# A tour or a playing video holds the gaze tail read back; how often to look again.
_TAIL_BUSY_RETRY_MS = 500
# The players whose playback the gaze tail read waits for.
_PLAYER_ATTRS = (
    "aoi_frame_controller",
    "epoch_labeling_controller",
    "gps_epoch_controller",
)


class AnalysisSourceFlowMixin:
    """Analysis-source selection (original_scene / sync:*), recording-load telemetry, source
    overlay loading and Sync source refresh."""

    def _load_sync_recording(self, recording_id: str) -> None:
        """Switch only SYN's player context when its subject selector changes."""
        context = self.project_context.current_context
        if context is not None and recording_id:
            self._begin_recording_load_measurement(
                "sync", context.project_id, recording_id, source_id="original_scene"
            )
            self.sync_preview_controller.load_recording(
                context.project_id,
                recording_id,
            )

    def _begin_recording_load_measurement(
        self,
        page: str,
        project_id: str,
        recording_id: str,
        *,
        source_id: str | None = None,
    ) -> str | None:
        """Start one correlated, opt-in measurement for a visible recording load."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled:
            return None
        scope_key = (str(page), str(project_id), str(recording_id))
        existing = self._recording_loads.get(scope_key)
        if existing is not None:
            return existing
        load_id = perf.begin_recording_load(
            {
                "page": page,
                "project_id": project_id,
                "recording_id": recording_id,
                "source_id": source_id,
            }
        )
        if load_id is None:
            return None
        self._recording_loads[scope_key] = load_id
        self._recording_load_source_timers[load_id] = perf.begin_load_stage(
            load_id, "source_resolve"
        )
        return load_id

    def _record_recording_source_resolved(self, page: str, source) -> None:
        """Close source lookup timing for active page loads matching a descriptor."""
        if source is None:
            return
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene") or "original_scene"
        )
        load_id = self._recording_loads.get((page, project_id, recording_id))
        if load_id is None:
            return
        perf.update_load_context(
            load_id,
            source_id=source_id,
            source_revision=getattr(source, "source_revision", None),
        )
        timer = self._recording_load_source_timers.pop(load_id, None)
        perf.end_load_stage(
            load_id,
            "source_resolve",
            timer,
            details={"source_id": source_id},
        )

    def _record_recording_frame_milestone(
        self,
        page: str,
        source,
        presentation,
        *,
        presented: bool,
    ) -> None:
        """Record decoded/presented milestones and release a completed load."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled or source is None or presentation is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        load_id = self._recording_loads.get((page, project_id, recording_id))
        if load_id is None:
            return
        frame = getattr(presentation, "frame", None)
        details = {
            "source_id": getattr(source, "analysis_source_id", "original_scene"),
            "generation": getattr(frame, "generation", None),
        }
        if not presented:
            perf.record_load_milestone(
                load_id, "first_decoded_frame", details=details
            )
            return
        perf.record_load_milestone(
            load_id, "first_presented_frame", details=details
        )
        perf.record_load_milestone(load_id, "playable", details=details)
        perf.finish_recording_load(load_id, "success")
        self._recording_loads.pop((page, project_id, recording_id), None)
        self._recording_load_source_timers.pop(load_id, None)

    def _finish_recording_load_measurement(
        self,
        page: str | None,
        project_id: str | None,
        recording_id: str | None,
        outcome: str,
    ) -> None:
        """Close an active measurement when its decoder reports a terminal state."""
        perf = getattr(self, "_recording_load_perf", None)
        if perf is None or not perf.enabled or not page or not project_id or not recording_id:
            return
        scope_key = (page, str(project_id), str(recording_id))
        load_id = self._recording_loads.pop(scope_key, None)
        if load_id is None:
            return
        perf.finish_recording_load(load_id, outcome)
        self._recording_load_source_timers.pop(load_id, None)

    @staticmethod
    def _playback_state_is_error(state) -> bool:
        value = getattr(state, "value", state)
        return str(value or "").strip().lower() == "error"

    def _finish_load_on_playback_error(
        self, page: str | None, project_id: str | None, recording_id: str | None, state
    ) -> None:
        if self._playback_state_is_error(state):
            self._finish_recording_load_measurement(
                page, project_id, recording_id, "failed"
            )

    @staticmethod
    def _page_analysis_source_id(page, recording_id: str | None) -> str:
        """Read one page's source pin without exposing storage to the widget."""
        getter = getattr(page, "analysis_source_id_for_recording", None)
        if callable(getter):
            try:
                value = getter(recording_id)
            except (TypeError, ValueError):
                value = None
            return str(value or "original_scene").strip() or "original_scene"
        return "original_scene"

    def _set_analysis_source(self, recording_id: str, source_id: str) -> None:
        """Persist one recording's source and refresh all post-Sync views.

        The row widget only emits IDs.  This method is the sole bootstrap
        coordinator that performs the write, applies stale-context guards and
        reloads decoder-owned state after a source switch.
        """
        context = self.project_context.current_context
        project_id = str(getattr(context, "project_id", "") or "")
        recording_id = str(recording_id or "").strip()
        source_id = str(source_id or "").strip()
        if not project_id or not recording_id or not source_id:
            return
        # Do not replace an unsaved AOI edit with another pixel space.  The
        # page's existing navigation guard remains the single user-facing
        # policy for this protection.
        if recording_id == str(self.aoi_frame_controller.current_recording_id or ""):
            guard = self.aoi_controller.request_navigation("analysis_source")
            if getattr(guard, "value", guard) == "REQUIRE_CONFIRMATION":
                error = UserError(
                    code="UNSAVED_AOI_EDIT",
                    title=QCoreApplication.translate("AnalysisSourceFlowMixin", "AOI edit is not saved"),
                    message=QCoreApplication.translate("AnalysisSourceFlowMixin", "Save or discard the current AOI edit before changing data source."),
                    retryable=False,
                )
                self.analysis_workspace.aoi_page.set_error(error)
                self.analysis_workspace.aoi_review_page.set_error(error)
                return

        context_generation = self._analysis_context_generation
        selection_key = (project_id, recording_id)
        self._analysis_source_selection_generation += 1
        selection_generation = self._analysis_source_selection_generation
        self._analysis_source_selection_by_recording[selection_key] = selection_generation

        requested_source_id = source_id

        def persist():
            return self.analysis_source_port.set_active_source(
                project_id, recording_id, requested_source_id
            )

        def succeeded(_task_id: str, _selection) -> None:
            current = self.project_context.current_context
            if (
                self._analysis_source_selection_by_recording.get(selection_key)
                != selection_generation
                or context_generation != self._analysis_context_generation
                or current is None
                or str(getattr(current, "project_id", "") or "") != project_id
            ):
                return
            # A transfer source is saved as the full source that replaced it.
            source_id = str(getattr(_selection, "active_source_id", "") or requested_source_id)
            # Keep the application AOI context in lockstep with the
            # recording-card selector before either decoder publishes a new
            # frame.  This filters anchors/resolution reads to the persisted
            # source and prevents a late frame callback from carrying the
            # previous source's pixel space into the controller.
            if self.aoi_controller.active_recording_id == recording_id:
                self.aoi_controller.set_analysis_source(source_id)
            # Re-resolve both independent decoders.  Their generation tokens
            # invalidate old frames, overlays and thumbnail workers.
            if self.aoi_frame_controller.current_recording_id in {recording_id, None, ""}:
                self._begin_recording_load_measurement(
                    "aoi_define",
                    project_id,
                    recording_id,
                    source_id=source_id,
                )
                self.aoi_frame_controller.load_recording(project_id, recording_id, source_id=source_id)
            if self.epoch_labeling_controller.current_recording_id in {recording_id, None, ""}:
                self._begin_recording_load_measurement(
                    "epoch", project_id, recording_id, source_id=source_id
                )
                self.epoch_labeling_controller.load_recording(project_id, recording_id)
            # GPS owns a separate decoder. Only reload its already selected
            # recording; a source change elsewhere must not activate hidden
            # GPS recordings or replace an unrelated visible selection.
            gps_controller = self.gps_epoch_controller
            gps_source = gps_controller.source
            if (
                str(gps_controller.current_recording_id or "") == recording_id
                and str(getattr(gps_source, "project_id", "")
                        or getattr(gps_controller, "_project_id", "") or "") == project_id
            ):
                gps_controller.load_recording(project_id, recording_id)
            self._load_analysis_source_overlay(project_id, recording_id, source_id=source_id)
            self._refresh_analysis_source_rows(project_id, recording_id)
            # Mapping run availability is source-scoped as well.  Refresh the
            # Review registry so a source switch cannot leave an original
            # mapping run selectable over the external video (or vice versa).
            self._review_mapping_refresh_generation += 1
            self._review_mapping_refresh_task_id = None
            self._refresh_aoi_review_mapping_availability()

        def failed(_task_id: str, error) -> None:
            current = self.project_context.current_context
            if (
                self._analysis_source_selection_by_recording.get(selection_key)
                != selection_generation
                or context_generation != self._analysis_context_generation
                or current is None
                or str(getattr(current, "project_id", "") or "") != project_id
            ):
                return
            user_error = error if isinstance(error, UserError) else UserError(
                code="ANALYSIS_SOURCE_SELECTION_FAILED",
                title=QCoreApplication.translate("AnalysisSourceFlowMixin", "Switching the analysis data source failed"),
                message=str(error),
                retryable=True,
            )
            self.analysis_workspace.aoi_page.set_error(user_error)
            self.analysis_workspace.aoi_review_page.set_error(user_error)
            self.analysis_workspace.epoch_labeling_page.set_error(user_error)
            if str(self.gps_epoch_controller.current_recording_id or "") == recording_id:
                self.analysis_workspace.gps_epoch_page.set_error(user_error)
            self._refresh_analysis_source_rows(project_id, recording_id)

        self.task_runner.submit(
            persist,
            task_id=f"analysis_source_selection_{uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def _on_background_refresh_failed(self, task_id: str, error: object) -> None:
        """Log failed background catalog refreshes and surface them on the shared status bar."""
        log_event(
            "background_refresh.failed",
            "Background refresh task failed",
            level="WARNING",
            task_id=task_id,
            error=error,
        )
        # Reuse the analysis error channel: MainWindow prints it on the shared
        # status bar, the same path used by in-band catalog read failures.
        self.analysis_controller.error_occurred.emit(
            error if isinstance(error, UserError) else UserError(
                code="BACKGROUND_REFRESH_FAILED",
                title=QCoreApplication.translate("AnalysisSourceFlowMixin", "Background data refresh failed"),
                message=str(error),
                retryable=True,
            )
        )

    def _mapped_source_ids_by_recording(
        self, project_id: str, sources_by_recording
    ) -> dict[str, frozenset[str]]:
        """Per recording, the analysis sources that have an AOI mapping run.

        Worker-thread helper: it scans each recording's AOI run folders.
        """
        review_port = getattr(getattr(self, "review_controller", None), "review_port", None)
        list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
        if not callable(list_mapping_runs):
            return {}
        result: dict[str, frozenset[str]] = {}
        for recording_id, sources in dict(sources_by_recording or {}).items():
            # One unscoped scan first: most recordings have no AOI run at all,
            # and each scoped call walks the recording's run folders again.
            try:
                if not tuple(list_mapping_runs(project_id, str(recording_id), None)):
                    result[str(recording_id)] = frozenset()
                    continue
            except Exception:
                pass
            source_ids = {"original_scene"} | {
                str(getattr(source, "source_id", "") or "").strip()
                for source in tuple(sources or ())
                if str(getattr(source, "source_id", "") or "").strip()
            }
            mapped: set[str] = set()
            for source_id in source_ids:
                try:
                    if tuple(list_mapping_runs(project_id, str(recording_id), source_id)):
                        mapped.add(source_id)
                except Exception:
                    continue
            result[str(recording_id)] = frozenset(mapped)
        return result

    def _refresh_analysis_source_rows(self, project_id: str, recording_id: str | None = None) -> None:
        """Refresh post-Sync card selectors from the shared catalog."""
        context_generation = self._analysis_context_generation

        def read_sources():
            sources = tuple(self.analysis_source_port.list_sources(project_id))
            by_recording: dict[str, list[object]] = {}
            for source in sources:
                by_recording.setdefault(str(source.recording_id), []).append(source)
            return sources, self._mapped_source_ids_by_recording(project_id, by_recording)

        def loaded(_task_id: str, payload) -> None:
            if context_generation != self._analysis_context_generation:
                return
            # The worker returns (sources, mapped-source ids); a plain source
            # sequence (no mapping info) leaves the Review selector unfiltered.
            if (
                isinstance(payload, tuple)
                and len(payload) == 2
                and isinstance(payload[1], dict)
            ):
                sources, mapped_by_recording = payload
            else:
                sources, mapped_by_recording = payload, {}
            by_recording: dict[str, list[object]] = {}
            for source in tuple(sources or ()):
                by_recording.setdefault(str(source.recording_id), []).append(source)
            self.analysis_workspace.aoi_review_page.set_mapped_source_ids_by_recording(
                mapped_by_recording
            )
            self.analysis_workspace.aoi_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.aoi_review_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.epoch_labeling_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.gps_epoch_page.set_analysis_sources_by_recording(by_recording)
            self.analysis_workspace.run_monitor_page.set_analysis_sources_by_recording(
                by_recording
            )
            if hasattr(self.analysis_workspace.event_detection_page, "set_analysis_sources_by_recording"):
                self.analysis_workspace.event_detection_page.set_analysis_sources_by_recording(
                    by_recording
                )

        self.task_runner.submit(
            read_sources,
            task_id=f"analysis_source_catalog_{uuid4().hex}",
            on_succeeded=loaded,
            on_failed=self._on_background_refresh_failed,
        )

    def _on_sync_dataset_saved(self, result: object) -> None:
        """Show Save completion and refresh source selectors in the same turn."""
        sync_page = self.analysis_workspace.sync_preview_page
        if hasattr(sync_page, "page10_surface"):
            sync_page.page10_surface.set_dataset_materialized(result)
        context = self.project_context.current_context
        project_id = getattr(context, "project_id", None)
        recording_id = getattr(
            self.sync_preview_controller,
            "_active_recording_id",
            None,
        ) or getattr(context, "recording_id", None)
        if project_id:
            self._refresh_analysis_source_rows(project_id, recording_id)
        refresh_overview = getattr(self, "_refresh_overview", None)
        if callable(refresh_overview):
            refresh_overview()

    def _visible_gaze_page(self) -> AnalysisPage | None:
        """Return the page on screen if it draws gaze and the project is open."""
        if (
            self._pending_project_open_id is not None
            or self.router.current_route != PrimaryRoute.ANALYSIS
        ):
            return None
        try:
            index = self.analysis_workspace.stack.currentIndex()
        except RuntimeError:
            return None  # The workspace is already closed.
        return AnalysisPage(index) if index in _GAZE_PAGES else None

    def _video_is_playing(self) -> bool:
        """Whether any page's video is playing."""
        for name in _PLAYER_ATTRS:
            if bool(getattr(getattr(self, name, None), "is_playing", False)):
                return True
        return False

    def _gaze_player(self, page: AnalysisPage):
        """Return the video player shown on one gaze page."""
        if page in _AOI_GAZE_PAGES:
            return self.aoi_frame_controller
        if page in _GPS_GAZE_PAGES:
            return self.gps_epoch_controller
        return self.epoch_labeling_controller

    def _aoi_gaze_view(self, page: AnalysisPage):
        workspace = self.analysis_workspace
        return (
            workspace.aoi_review_page
            if page == AnalysisPage.AOI_REVIEW
            else workspace.aoi_page
        )

    def _gaze_source_key(self, page: AnalysisPage) -> tuple[str, str, str] | None:
        """Return the synced source whose gaze this page shows, if it has one."""
        if page in _AOI_GAZE_PAGES:
            view = self._aoi_gaze_view(page)
            context = self.project_context.current_context
            project_id = str(getattr(context, "project_id", "") or "")
            recording_id = str(getattr(view, "_page6_current_recording_id", "") or "")
            source_id = str(view.analysis_source_id_for_recording(recording_id) or "")
        else:
            source = self._gaze_player(page).source
            project_id = str(getattr(source, "project_id", "") or "")
            recording_id = str(getattr(source, "recording_id", "") or "")
            source_id = str(getattr(source, "analysis_source_id", "") or "")
        if not project_id or not recording_id or not source_id.startswith("sync:"):
            return None
        return project_id, recording_id, source_id

    def _schedule_visible_gaze(self) -> None:
        """Load the shown page's gaze after its own activation has run."""
        QTimer.singleShot(0, self._on_gaze_page_shown)

    def _on_gaze_page_shown(self) -> None:
        page = self._visible_gaze_page()
        key = self._gaze_source_key(page) if page is not None else None
        if key is None:
            return
        _batches, complete = self._analysis_gaze_batches.get(key, ((), False))
        if not complete and self._analysis_source_overlay_active_key != key:
            # Another recording or source replaced this request before it ended.
            self._load_analysis_source_overlay(key[0], key[1], source_id=key[2])
        self._update_visible_gaze()

    def _on_gaze_frame_shown(self, player, presentation) -> None:
        """Read the shown frame's gaze first if the rest is still loading."""
        state = self._analysis_source_overlay_inflight
        read_near = state.get("read_near") if state is not None else None
        if read_near is None:
            return
        page = self._visible_gaze_page()
        if (
            page is not None
            and self._gaze_player(page) is player
            and self._gaze_source_key(page) == self._analysis_source_overlay_active_key
        ):
            read_near(int(presentation.frame.frame_index))

    def _update_visible_gaze(self) -> None:
        """Show the gaze read so far, and read the rest if this page needs it."""
        page = self._visible_gaze_page()
        key = self._gaze_source_key(page) if page is not None else None
        if key is None:
            return
        self._show_loaded_gaze(page, key)
        state = self._analysis_source_overlay_inflight
        if state is None or self._analysis_source_overlay_active_key != key:
            return
        start_tail = state.pop("start_tail", None)
        if start_tail is not None:
            start_tail()
        read_near = state.get("read_near")
        if read_near is not None:
            read_near(int(self._gaze_player(page).current_frame_index))

    def _show_loaded_gaze(self, page: AnalysisPage, key: tuple[str, str, str]) -> None:
        """Give the page the newest samples; a page that has them is left alone."""
        state = self._analysis_source_overlay_inflight
        near = (
            state.get("near")
            if state is not None and self._analysis_source_overlay_active_key == key
            else None
        )
        if near is not None:
            merged, batches = near
        else:
            merged = self._analysis_source_gaze_samples.get(key)
            batches, _complete = self._analysis_gaze_batches.get(key, ((), False))
        if not merged or not batches:
            return
        if page in _AOI_GAZE_PAGES:
            view = self._aoi_gaze_view(page)
            if not view.shows_source_gaze(key[2], merged):
                view.set_analysis_source_overlay(key[2], merged, None)
            return
        player = self._gaze_player(page)
        prepared = self._analysis_gaze_prepared
        if prepared is not None and prepared[0] is batches:
            player.install_gaze_samples(prepared[1])
            return
        if self._analysis_gaze_preparing is batches:
            return
        self._analysis_gaze_preparing = batches
        fps = float(getattr(player.source, "fps", 0.0) or 0.0)

        def prepared_ready(_task_id: str, result) -> None:
            if self._analysis_gaze_preparing is not batches:
                return  # Newer samples or another project replaced this work.
            self._analysis_gaze_preparing = None
            self._analysis_gaze_prepared = (batches, result)
            current_page = self._visible_gaze_page()
            current_key = (
                self._gaze_source_key(current_page) if current_page is not None else None
            )
            if current_key is not None:
                self._show_loaded_gaze(current_page, current_key)

        def prepare_failed(_task_id: str, error) -> None:
            if self._analysis_gaze_preparing is batches:
                self._analysis_gaze_preparing = None
            _log_analysis_overlay_event(
                "analysis_source_overlay.failed",
                level="WARNING",
                part="epoch_gaze",
                error=str(error),
            )

        def submit() -> None:
            if self._analysis_gaze_preparing is not batches:
                return
            self.task_runner.submit(
                lambda: EpochLabelingController.prepare_gaze_samples(key[2], batches, fps),
                task_id=f"analysis_epoch_gaze_{uuid4().hex}",
                on_succeeded=prepared_ready,
                on_failed=prepare_failed,
            )

        if sum(map(len, batches)) < _LARGE_GAZE_SAMPLE_COUNT:
            submit()
        else:
            QTimer.singleShot(_LARGE_GAZE_DELAY_MS, submit)

    def _deliver_overlay_context(self, request_key: tuple[str, str, str]) -> None:
        """Give the Epoch pages the fixations and events that were already read."""
        project_id, recording_id, _source_id = request_key
        cached = self._analysis_source_context_cache.get(request_key)
        if cached is None:
            return
        source, events, fixations = cached
        if str(getattr(source, "kind", "") or "") != "synced_external":
            return
        self.epoch_labeling_controller.set_analysis_source_overlay(
            source.source_id, fixations
        )
        gps_controller = self.gps_epoch_controller
        if (str(gps_controller.current_recording_id or "") == recording_id
                and str(getattr(gps_controller, "_project_id", "") or "") == project_id):
            gps_controller.set_analysis_source_overlay(source.source_id, fixations)
        self._on_epoch_source_events_loaded(
            project_id, recording_id, source.source_id, events
        )

    def _load_analysis_source_overlay(
        self,
        project_id: str,
        recording_id: str,
        source_id: str | None = None,
    ) -> None:
        """Project immutable Sync rows into AOI/Review overlay DTOs.

        This is the only UI-facing bridge for mapped fixation/event rows.  It
        calls the V01 source port; neither page reads Test_Sync CSVs or
        reimplements the spatial/temporal mapping algorithm.
        """
        target_source_id = source_id or self.analysis_workspace.aoi_page.analysis_source_id_for_recording(recording_id)
        request_key = (str(project_id), str(recording_id), str(target_source_id or "original_scene"))
        context_generation = self._analysis_context_generation
        request_identity = (context_generation, *request_key)
        # AOI Define and AOI Review can both request the same source during a
        # route transition.  Gate on the complete request identity before
        # submitting either worker.  The old key-only guard was insufficient:
        # one callback could clear the key while the other half of the pair
        # was still running, allowing a second 20-30 second read to start.
        inflight = self._analysis_source_overlay_inflight
        if inflight is not None and inflight.get("identity") == request_identity:
            # The rest of the gaze can wait for a page that shows it. A page
            # that opens meanwhile still needs what has been read already.
            if inflight.get("context_done"):
                self._deliver_overlay_context(request_key)
            self._update_visible_gaze()
            return
        if (
            self._analysis_source_overlay_loaded_key == request_identity
            and request_key in self._analysis_source_gaze_samples
        ):
            self._deliver_overlay_context(request_key)
            self._update_visible_gaze()
            return
        # A different source or analysis context supersedes the previous
        # request.  Keep its worker alive if the runner cannot cancel it, but
        # its callbacks will fail both generation/current-state checks below.
        self._analysis_source_overlay_loaded_key = None
        self._analysis_source_overlay_generation += 1
        overlay_generation = self._analysis_source_overlay_generation
        self._analysis_source_overlay_active_key = request_key
        request_state: dict[str, object] = {
            "identity": request_identity,
            "generation": overlay_generation,
            "initial_gaze_done": False,
            "context_done": False,
            "tail_pending": False,
            "tail_submitted": False,
            "error_reported": False,
        }
        self._analysis_source_overlay_inflight = request_state
        playback_perf = ReviewPlaybackMetrics("analysis_source_overlay")

        def _resolve_source():
            return self.analysis_source_port.resolve_source(
                project_id, recording_id, source_id=target_source_id
            )

        def _event_views(event_rows):
            events: list[EventItemView] = []
            for row in event_rows:
                try:
                    start_us = float(row.get("action_onset_us"))
                    end_us = float(row.get("action_offset_us"))
                except (TypeError, ValueError):
                    continue

                def _frame(name: str):
                    try:
                        return int(float(row.get(name)))
                    except (TypeError, ValueError):
                        return None

                source_duration_ms = None
                try:
                    if row.get("source_onset_us") not in (None, "") and row.get(
                        "source_offset_us"
                    ) not in (None, ""):
                        source_duration_ms = (
                            float(row.get("source_offset_us"))
                            - float(row.get("source_onset_us"))
                        ) / 1000.0
                except (TypeError, ValueError):
                    source_duration_ms = None

                events.append(
                    EventItemView(
                        event_id=str(row.get("event_id") or ""),
                        event_type=str(row.get("event_type") or "event"),
                        start_time_ms=start_us / 1000.0,
                        # EventItemView stores the absolute timeline endpoint;
                        # duration_ms below is the separate elapsed span.
                        end_time_ms=end_us / 1000.0,
                        duration_ms=max(0.0, (end_us - start_us) / 1000.0),
                        start_frame=_frame("action_frame_start"),
                        end_frame=_frame("action_frame_end"),
                        source_onset_us=(
                            _frame("source_onset_us")
                            if row.get("source_onset_us") not in (None, "")
                            else None
                        ),
                        source_offset_us=(
                            _frame("source_offset_us")
                            if row.get("source_offset_us") not in (None, "")
                            else None
                        ),
                        source_duration_ms=source_duration_ms,
                        projected_interval=True,
                    )
                )
            return tuple(events)

        def _gaze_views(rows, fallback_rows=()):
            samples: list[GazeSampleView] = []
            # Fixation of each sample (None outside fixations), for the display-only steadying below.
            sample_fixations: list[str | None] = []

            def _flag(value: Any, default: bool = False) -> bool:
                if value is None:
                    return default
                if isinstance(value, str):
                    return value.strip().casefold() not in {
                        "", "0", "false", "no", "n", "f"
                    }
                return bool(value)

            for index, row in enumerate(rows or ()):
                if index and index % 250 == 0:
                    sleep(0.001)  # Let the GUI thread run; see _add_gaze_samples.
                try:
                    action_x = float(row.get("action_gaze_x"))
                    action_y = float(row.get("action_gaze_y"))
                    timestamp_key = next(
                        (
                            key
                            for key in (
                                "display_time_us",
                                "action_frame_timestamp_us",
                                "action_time_us",
                                "action_time_sec",
                                "timestamp_us",
                            )
                            if row.get(key) not in (None, "")
                        ),
                        None,
                    )
                    if timestamp_key is None:
                        continue
                    timestamp_value = float(row[timestamp_key])
                    timestamp_ms = (
                        timestamp_value * 1000.0
                        if timestamp_key == "action_time_sec"
                        else timestamp_value / 1000.0
                    )
                    raw_frame = row.get(
                        "display_action_frame_index",
                        row.get("action_frame_index", row.get("action_frame")),
                    )
                    action_frame_index = (
                        int(float(raw_frame)) if raw_frame not in (None, "") else None
                    )
                except (TypeError, ValueError):
                    continue
                synthetic = _flag(row.get("is_synthetic", False))
                raw_gaze_valid = row.get(
                    "source_gaze_valid", row.get("gaze_valid", row.get("valid"))
                )
                candidate_available = _flag(
                    row.get("candidate_available"),
                    default=bool(
                        np.isfinite(action_x)
                        and np.isfinite(action_y)
                        and _flag(raw_gaze_valid, True)
                    ),
                ) and bool(np.isfinite(action_x) and np.isfinite(action_y))
                manual_review_required = _flag(
                    row.get(
                        "manual_review_required",
                        row.get("mapping_manual_review_required"),
                    )
                )
                evidence_backed = _flag(
                    row.get("evidence_backed", row.get("mapping_evidence_backed"))
                )
                try:
                    sample_id = (
                        None
                        if synthetic or row.get("sample_id") in (None, "")
                        else int(float(row.get("sample_id")))
                    )
                except (TypeError, ValueError):
                    sample_id = None
                event_type = str(row.get("event_type") or "fixation").casefold()
                sample_fixations.append(
                    None
                    if synthetic or _flag(row.get("display_only", False)) or event_type != "fixation"
                    else fixation_key(row.get("transfer_fixation_id", row.get("fixation_id")))
                )
                samples.append(
                    GazeSampleView(
                        sample_id=sample_id,
                        timestamp_ms=timestamp_ms,
                        x_px=action_x,
                        y_px=action_y,
                        valid=_flag(raw_gaze_valid, True),
                        confidence=(
                            float(row.get("confidence"))
                            if row.get("confidence") not in (None, "")
                            else None
                        ),
                        coordinate_space="action_px",
                        action_frame_index=action_frame_index,
                        event_id=(str(row.get("event_id")) if row.get("event_id") not in (None, "") else None),
                        transfer_fixation_id=(
                            str(row.get("transfer_fixation_id"))
                            if row.get("transfer_fixation_id") not in (None, "")
                            else None
                        ),
                        is_synthetic=synthetic,
                        display_only=_flag(row.get("display_only", False)),
                        exclude_from_statistics=(
                            _flag(row.get("exclude_from_statistics", False))
                            or _flag(row.get("display_only", False))
                            or synthetic
                        ),
                        source_sample_ids=tuple(
                            int(value)
                            for value in (row.get("source_sample_ids") or ())
                            if str(value).strip()
                        ),
                        display_method=(
                            str(row.get("display_method"))
                            if row.get("display_method") not in (None, "")
                            else None
                        ),
                        candidate_available=candidate_available,
                        mapping_valid=(
                            _flag(row.get("mapping_valid"))
                            if row.get("mapping_valid") not in (None, "")
                            else None
                        ),
                        mapping_confidence=(
                            float(row.get("mapping_confidence"))
                            if row.get("mapping_confidence") not in (None, "")
                            else None
                        ),
                        confidence_level=str(row.get("confidence_level") or "UNAVAILABLE"),
                        mapping_reason=(
                            str(row.get("mapping_reason"))
                            if row.get("mapping_reason") not in (None, "")
                            else None
                        ),
                        manual_review_required=manual_review_required,
                        evidence_backed=evidence_backed,
                    )
                )
            if samples or rows:
                # Display only: steady the drawn point inside each fixation (the
                # stored results used for AOI mapping and statistics are unchanged).
                steadied = smoothed_fixation_points(
                    range(len(samples)),
                    key=lambda i: sample_fixations[i],
                    xy=lambda i: (samples[i].x_px, samples[i].y_px),
                    order=lambda i: (samples[i].timestamp_ms, samples[i].sample_id or 0),
                )
                return tuple(
                    sample if point is None else replace(sample, x_px=point[0], y_px=point[1])
                    for sample, point in zip(samples, steadied)
                )
            # A transfer without sample rows still has one usable fixation
            # centroid per event.  Preserve the previous fallback, but keep
            # it in this small gaze task rather than delaying the full gaze
            # stream behind fixation/event artifact reads.
            for index, row in enumerate(fallback_rows or ()):
                try:
                    def _first_present(*keys):
                        for key in keys:
                            value = row.get(key)
                            if value not in (None, ""):
                                return value
                        return None

                    action_x = float(
                        _first_present(
                            "action_gaze_x", "action_gaze_x_px", "position_x"
                        )
                    )
                    action_y = float(
                        _first_present(
                            "action_gaze_y", "action_gaze_y_px", "position_y"
                        )
                    )
                    timestamp_us = _first_present(
                        "action_onset_us", "action_time_us", "onset_us"
                    )
                    timestamp_ms = float(timestamp_us) / 1000.0
                except (TypeError, ValueError):
                    continue
                try:
                    raw_frame = _first_present("action_frame_start", "action_frame_index")
                    action_frame_index = int(float(raw_frame)) if raw_frame is not None else None
                except (TypeError, ValueError):
                    action_frame_index = None
                samples.append(
                    GazeSampleView(
                        sample_id=None,
                        timestamp_ms=timestamp_ms,
                        x_px=action_x,
                        y_px=action_y,
                        valid=True,
                        confidence=(
                            float(row.get("track_confidence_median"))
                            if row.get("track_confidence_median") not in (None, "")
                            else None
                        ),
                        coordinate_space="action_px",
                        action_frame_index=action_frame_index,
                        event_id=(str(row.get("event_id")) if row.get("event_id") not in (None, "") else None),
                        transfer_fixation_id=(
                            str(row.get("transfer_fixation_id"))
                            if row.get("transfer_fixation_id") not in (None, "")
                            else None
                        ),
                        is_synthetic=True,
                        display_only=True,
                        exclude_from_statistics=True,
                        display_method="fixation_centroid_fallback",
                        candidate_available=bool(
                            np.isfinite(action_x) and np.isfinite(action_y)
                        ),
                        mapping_valid=(
                            _flag(row.get("mapping_valid"))
                            if row.get("mapping_valid") not in (None, "")
                            else None
                        ),
                        mapping_confidence=(
                            float(row.get("track_confidence_median"))
                            if row.get("track_confidence_median") not in (None, "")
                            else None
                        ),
                        confidence_level=str(row.get("confidence_level") or "DISPLAY_ONLY"),
                        mapping_reason=(
                            str(row.get("mapping_reason"))
                            if row.get("mapping_reason") not in (None, "")
                            else None
                        ),
                        manual_review_required=_flag(
                            row.get(
                                "manual_review_required",
                                row.get("mapping_manual_review_required"),
                            )
                        ),
                        evidence_backed=_flag(
                            row.get("evidence_backed", row.get("mapping_evidence_backed"))
                        ),
                    )
                )
            return tuple(samples)

        def _log_context_read(source, fixation_count: int, event_count: int, event_view_count: int) -> None:
            _log_analysis_overlay_event(
                "analysis_source_overlay.context_read",
                project_id=str(project_id),
                recording_id=str(recording_id),
                requested_source_id=str(target_source_id),
                resolved_source_id=str(getattr(source, "source_id", "") or ""),
                source_kind=str(getattr(source, "kind", "") or ""),
                source_available=getattr(source, "available", None),
                fixation_row_count=fixation_count,
                event_row_count=event_count,
                event_view_count=event_view_count,
            )

        def _log_gaze_read(start_value, count_value, rows_value, samples_value, source_value) -> None:
            _log_analysis_overlay_event(
                "analysis_source_overlay.gaze_read",
                start=start_value,
                count=count_value,
                rows_count=rows_value,
                samples_count=samples_value,
                resolved_source_id=str(getattr(source_value, "source_id", "") or ""),
                source_kind=str(getattr(source_value, "kind", "") or ""),
                source_available=getattr(source_value, "available", None),
            )

        def read_context_overlay():
            started_at = playback_perf.begin()
            try:
                source = _resolve_source()
                if source.kind != "synced_external":
                    _log_context_read(source, 0, 0, 0)
                    return source, (), ()
                fixation_rows = self.analysis_source_port.fixation_transfer_rows(
                    project_id, recording_id, source.source_id
                )
                event_rows = self.analysis_source_port.event_time_projection_rows(
                    project_id, recording_id, source.source_id
                )
                event_views = _event_views(event_rows)
                # The pages' timeline blocks, built here and not on the GUI thread.
                event_blocks(event_views)
                fixation_tuple = tuple(fixation_rows)
                _log_context_read(
                    source,
                    _overlay_count(fixation_tuple),
                    _overlay_count(event_rows),
                    _overlay_count(event_views),
                )
                return source, event_views, fixation_tuple
            finally:
                playback_perf.end(
                    "external_context_overlay_ms",
                    started_at,
                    details={"source_kind": "synced_external"},
                )

        # The first visible Review frames need only a bounded gaze window.
        # The remainder is submitted after that window reaches the page, so a
        # large transfer artifact cannot delay the first gaze dot.
        initial_gaze_frame_count = 900

        def read_gaze_overlay(
            start_frame_index: int = 0,
            frame_count: int | None = None,
        ):
            started_at = playback_perf.begin()
            rows_count = 0
            samples_count = 0
            source = None
            count = None
            try:
                source = _resolve_source()
                if source.kind != "synced_external":
                    return source, (), int(start_frame_index), 0
                total_frames = int(getattr(source, "total_frames", 0) or 0)
                start = max(0, int(start_frame_index))
                count = frame_count
                if total_frames <= 0:
                    # Without a source frame count the service must retain its
                    # complete-read behavior; there is no safe tail boundary.
                    count = None
                if count is None:
                    count = (
                        max(0, total_frames - start)
                        if total_frames > 0
                        else None
                    )
                display_reader = getattr(
                    self.analysis_source_port,
                    "gaze_transfer_display_rows",
                    self.analysis_source_port.gaze_transfer_rows,
                )
                gaze_rows = display_reader(
                    project_id,
                    recording_id,
                    source.source_id,
                    start_frame_index=start,
                    frame_count=count,
                )
                rows_count = len(gaze_rows or ())
                if not _overlay_request_is_current():
                    # Another source was chosen during the read; its result is
                    # discarded, so skip the Python conversion of every row.
                    return source, (), start, count or 0, ()
                gaze_samples = _gaze_views(gaze_rows)
                # AOI and Review consume real gaze samples plus the source's
                # bounded display-only gap fill.  A fixation centroid has no
                # sample-time coordinate and can look like a real gaze mark;
                # keep an empty overlay/loading state when there are no gaze
                # candidates instead of substituting that centroid.
                samples = gaze_samples
                samples_count = len(samples)
                return source, samples, start, count or 0, gaze_samples
            finally:
                playback_perf.end(
                    "external_gaze_window_ms",
                    started_at,
                    details={
                        "start_frame": int(start_frame_index),
                        "requested_frames": int(frame_count or 0),
                        "rows": rows_count,
                        "samples": samples_count,
                    },
                )
                _log_gaze_read(
                    start_frame_index, count, rows_count, samples_count, source
                )

        def _overlay_request_is_current() -> bool:
            return bool(
                self._analysis_source_overlay_inflight is request_state
                and context_generation == self._analysis_context_generation
                and overlay_generation == self._analysis_source_overlay_generation
            )

        def _maybe_finish_overlay_request() -> None:
            """Release the single-flight gate after all owned work resolves."""
            if not _overlay_request_is_current():
                return
            if not (
                bool(request_state["initial_gaze_done"])
                and bool(request_state["context_done"])
                and not bool(request_state["tail_pending"])
            ):
                return
            self._analysis_source_overlay_inflight = None
            if self._analysis_source_overlay_active_key == request_key:
                self._analysis_source_overlay_active_key = None
            if not bool(request_state["error_reported"]):
                self._analysis_source_overlay_loaded_key = request_identity

        def _finish_overlay_part(part: str, error: object | None = None) -> None:
            if error is not None:
                _log_analysis_overlay_event(
                    "analysis_source_overlay.failed",
                    level="WARNING",
                    part=part,
                    error=str(error),
                )
            if not _overlay_request_is_current():
                return
            if part == "initial_gaze":
                request_state["initial_gaze_done"] = True
                request_state["tail_pending"] = False
            elif part == "gaze_tail":
                request_state["tail_pending"] = False
                request_state.pop("read_near", None)
                request_state.pop("near", None)
            elif part == "context":
                request_state["context_done"] = True
            if error is not None and not bool(request_state["error_reported"]):
                request_state["error_reported"] = True
                user_error = error if isinstance(error, UserError) else UserError(
                    code="ANALYSIS_SOURCE_OVERLAY_FAILED",
                    title=QCoreApplication.translate("AnalysisSourceFlowMixin", "Analysis data source overlay is unavailable"),
                    message=str(error),
                    retryable=True,
                )
                self.analysis_workspace.aoi_page.set_error(user_error)
                self.analysis_workspace.aoi_review_page.set_error(user_error)
            _maybe_finish_overlay_request()

        def loaded_context(_task_id: str, payload) -> None:
            if not _overlay_request_is_current():
                _log_analysis_overlay_event(
                    "analysis_source_overlay.result_discarded_stale",
                    level="WARNING",
                    part="context",
                    request_key=str(request_key),
                )
                return
            source, events, fixation_rows = payload
            if not hasattr(self, "_analysis_source_context_cache"):
                self._analysis_source_context_cache = {}
            self._analysis_source_context_cache[request_key] = (source, events, fixation_rows)
            self.analysis_workspace.aoi_page.set_analysis_source_overlay(
                source.source_id, None, events
            )
            self.analysis_workspace.aoi_review_page.set_analysis_source_overlay(
                source.source_id, None, events
            )
            if str(getattr(source, "kind", "") or "") == "synced_external":
                self.epoch_labeling_controller.set_analysis_source_overlay(
                    source.source_id, fixation_rows
                )
                gps_controller = self.gps_epoch_controller
                if (str(gps_controller.current_recording_id or "") == str(recording_id)
                        and str(getattr(gps_controller, "_project_id", "") or "") == str(project_id)):
                    gps_controller.set_analysis_source_overlay(source.source_id, fixation_rows)
            # Original-scene Review events are loaded through the native/run
            # event path below.  Its source-context read intentionally returns
            # an empty event tuple for non-external sources and must not erase
            # that independent stream.  A selected external source owns its
            # projected events, but only while its recording/source selection
            # is still current.
            if (
                str(getattr(source, "kind", "") or "") == "synced_external"
                and str(getattr(source, "project_id", "") or "")
                == str(project_id)
                and str(getattr(source, "recording_id", "") or "")
                == str(recording_id)
            ):
                self._on_epoch_source_events_loaded(
                    project_id,
                    recording_id,
                    source.source_id,
                    events,
                )
            playback_perf.flush()
            _finish_overlay_part("context")

        def _compute_merged_gaze_samples(
            source_id: str, samples, base=None
        ) -> tuple[GazeSampleView, ...]:
            """Pure merge of ``base`` (the cached samples) and new samples (no store).

            Runs in the gaze worker: merging and sorting ~10^5 samples on the
            GUI thread stalled the first Review entry for seconds.
            """
            key = (str(project_id), str(recording_id), str(source_id))
            def _sample_key(item, index):
                sample_id = getattr(item, "sample_id", None)
                try:
                    sample_id = int(sample_id) if sample_id is not None else None
                except (TypeError, ValueError):
                    sample_id = None
                try:
                    timestamp_ms = float(getattr(item, "timestamp_ms", 0.0))
                except (TypeError, ValueError):
                    timestamp_ms = 0.0
                return (
                    sample_id,
                    timestamp_ms,
                    getattr(item, "action_frame_index", None),
                    getattr(item, "event_id", None),
                    getattr(item, "transfer_fixation_id", None),
                    getattr(item, "display_method", None),
                )

            by_sample = {
                _sample_key(item, index): item
                for index, item in enumerate(
                    self._analysis_source_gaze_samples.get(key, ()) if base is None else base
                )
            }
            incoming = tuple(samples or ())
            has_authoritative_display = any(
                getattr(item, "display_method", None) != "fixation_centroid_fallback"
                for item in incoming
            )
            if has_authoritative_display:
                by_sample = {
                    sample_key: item
                    for sample_key, item in by_sample.items()
                    if getattr(item, "display_method", None)
                    != "fixation_centroid_fallback"
                }
            for index, item in enumerate(incoming):
                by_sample[_sample_key(item, index)] = item
            return tuple(
                sorted(
                    by_sample.values(),
                    key=lambda item: (
                        float(getattr(item, "timestamp_ms", 0.0)),
                        int(getattr(item, "sample_id", 0) or 0),
                        int(getattr(item, "action_frame_index", 0) or 0),
                    ),
                )
            )

        def read_and_merge_gaze_overlay(
            start_frame_index: int, frame_count: int | None, base=None
        ):
            """Worker: read one gaze window and pre-merge it off the GUI thread."""
            payload = read_gaze_overlay(start_frame_index, frame_count)
            if not _overlay_request_is_current():
                return payload, None, None  # discarded on arrival
            try:
                merged = _compute_merged_gaze_samples(payload[0].source_id, payload[1], base)
            except Exception:
                merged = None  # the GUI thread falls back to merging itself
            if merged is not None:
                # The AOI pages' time lookup, built here and not on the GUI thread.
                gaze_index(merged)
            blocks = review_blocks(merged) if merged is not None else None
            return payload, merged, blocks

        def loaded_gaze(_task_id: str, result) -> None:
            payload, premerged, *rest = result
            if not _overlay_request_is_current():
                _log_analysis_overlay_event(
                    "analysis_source_overlay.result_discarded_stale",
                    level="WARNING",
                    part="gaze",
                    request_key=str(request_key),
                )
                return
            source, samples, start, count, *extra = payload
            gaze_samples = extra[0] if extra else samples
            merged_samples = (
                premerged
                if premerged is not None
                else _compute_merged_gaze_samples(source.source_id, samples)
            )
            self._analysis_source_gaze_samples[
                (str(project_id), str(recording_id), str(source.source_id))
            ] = merged_samples
            if source.kind == "synced_external":
                # Review status of synced gaze is shown as a timeline lane only.
                blocks = rest[0] if rest and rest[0] is not None else review_blocks(merged_samples)
                for page in (
                    self.analysis_workspace.aoi_page,
                    getattr(self.analysis_workspace, "epoch_labeling_page", None),
                    getattr(self.analysis_workspace, "gps_epoch_page", None),
                    getattr(self.analysis_workspace, "epoch_review_page", None),
                ):
                    if page is not None and hasattr(page, "set_review_blocks"):
                        page.set_review_blocks(source.source_id, blocks)
            # An empty optional gaze window must not clear an already visible
            # source overlay (and should not create a useless Qt repaint).
            # Context/events are delivered independently below.  Only the small
            # first window goes to every page; later samples go to the page on
            # screen, and to the others when they are shown.
            if merged_samples and int(start) == 0:
                self.analysis_workspace.aoi_page.set_analysis_source_overlay(
                    source.source_id, merged_samples, None
                )
                self.analysis_workspace.aoi_review_page.set_analysis_source_overlay(
                    source.source_id, merged_samples, None
                )
            if source.kind == "synced_external" and int(start) == 0:
                self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                    source.source_id,
                    gaze_samples,
                    replace=True,
                )
                gps_controller = self.gps_epoch_controller
                if (str(gps_controller.current_recording_id or "") == str(recording_id)
                        and str(getattr(gps_controller, "_project_id", "") or "") == str(project_id)):
                    gps_controller.set_analysis_source_gaze_samples(
                        source.source_id, gaze_samples, replace=True
                    )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            next_start = int(start) + int(count)
            playback_perf.flush()
            has_tail = total_frames > next_start and int(count) > 0
            if source.kind == "synced_external":
                if int(start) == 0:
                    request_state["first_batch"] = tuple(gaze_samples)
                    batches = (request_state["first_batch"],)
                else:
                    batches = (request_state["first_batch"], tuple(gaze_samples))
                self._analysis_gaze_batches[
                    (str(project_id), str(recording_id), str(source.source_id))
                ] = (batches, not has_tail)
            if has_tail:
                # Mark the bounded initial window as resolved before handing
                # the tail to the same request.  The tail is owned here and
                # cannot cause a fresh source-overlay load.
                request_state["initial_gaze_done"] = True
                request_state["tail_pending"] = True
                def submit_tail() -> None:
                    if not _overlay_request_is_current():
                        # Superseded while waiting: release the tail slot so
                        # the stale request can finish its bookkeeping.
                        _finish_overlay_part("gaze_tail")
                        return
                    if foreground_activity.is_busy() or self._video_is_playing():
                        # A tour is open or a video is playing. The read holds
                        # the interpreter lock for about 9 s (150k rows), so
                        # tour steps froze and playback stuttered from about a
                        # second after Play until it ended (app.log,
                        # 2026-12-03 20:37 and 20:39). The first window and
                        # read_near cover playback meanwhile.
                        QTimer.singleShot(_TAIL_BUSY_RETRY_MS, submit_tail)
                        return
                    request_state["tail_submitted"] = True
                    self.task_runner.submit(
                        lambda: read_and_merge_gaze_overlay(
                            next_start,
                            total_frames - next_start,
                            merged_samples,
                        ),
                        task_id=f"analysis_source_overlay_gaze_tail_{uuid4().hex}",
                        on_succeeded=loaded_gaze,
                        on_failed=failed,
                    )

                def start_tail() -> None:
                    # The initial window already covers the start of the video,
                    # and ``read_near`` covers jumps.  Waiting a moment keeps the
                    # (large) tail read from competing with the loads that the
                    # page needs first while it opens.
                    QTimer.singleShot(
                        int(getattr(self, "analysis_gaze_tail_delay_ms", 2500)),
                        submit_tail,
                    )

                def read_near(frame_index: int) -> None:
                    """Show gaze around a later frame before the tail is ready."""
                    if (
                        not next_start <= frame_index < total_frames
                        or request_state.get("near_busy")
                    ):
                        return
                    first, last = request_state.get("near_range", (0, 0))
                    if first <= frame_index < last:
                        return
                    first = max(next_start, frame_index - _NEAR_GAZE_FRAMES_BEFORE)
                    last = min(total_frames, first + _NEAR_GAZE_FRAME_COUNT)
                    request_state["near_busy"] = True
                    # Also kept for a failed read, so playback does not repeat it
                    # for every frame. The tail still covers these frames.
                    request_state["near_range"] = (first, last)

                    def near_done() -> bool:
                        request_state["near_busy"] = False
                        return _overlay_request_is_current() and bool(
                            request_state["tail_pending"]
                        )

                    def near_loaded(_near_task_id: str, near_result) -> None:
                        near_payload, near_merged, *_near_blocks = near_result
                        if not near_done():
                            return
                        if near_merged is not None:
                            # Kept apart from the cached samples: gap filling at
                            # the edges of this window must not reach the result.
                            request_state["near"] = (
                                near_merged,
                                (request_state["first_batch"], tuple(near_payload[1])),
                            )
                        # Shows this window. If the video has moved on, it also
                        # reads the window around the new frame.
                        self._update_visible_gaze()

                    def near_failed(_near_task_id: str, near_error) -> None:
                        _log_analysis_overlay_event(
                            "analysis_source_overlay.failed",
                            level="WARNING",
                            part="gaze_near",
                            error=str(near_error),
                        )
                        near_done()

                    self.task_runner.submit(
                        lambda: read_and_merge_gaze_overlay(
                            first, last - first, merged_samples
                        ),
                        task_id=f"analysis_source_overlay_gaze_near_{uuid4().hex}",
                        on_succeeded=near_loaded,
                        on_failed=near_failed,
                    )

                # Only a page that draws gaze starts the tail. Reading it while
                # a project opened slowed every other step down.
                request_state["start_tail"] = start_tail
                request_state["read_near"] = read_near
                _maybe_finish_overlay_request()
            elif int(start) == 0:
                _finish_overlay_part("initial_gaze")
            else:
                _finish_overlay_part("gaze_tail")
            self._update_visible_gaze()

        def failed(task_id: str, error) -> None:
            task_name = str(task_id)
            if "gaze_tail_" in task_name:
                part = "gaze_tail"
            elif "_context_" in task_name:
                part = "context"
            else:
                part = "initial_gaze"
            _finish_overlay_part(part, error)

        # Submit the bounded gaze window first.  Context/event materialization
        # is useful for the right panel and timeline, but it must not occupy
        # the first available worker slot ahead of the dot needed by video
        # playback.
        self.task_runner.submit(
            lambda: read_and_merge_gaze_overlay(0, initial_gaze_frame_count),
            task_id=f"analysis_source_overlay_gaze_{uuid4().hex}",
            on_succeeded=loaded_gaze,
            on_failed=failed,
        )
        self.task_runner.submit(
            read_context_overlay,
            task_id=f"analysis_source_overlay_context_{uuid4().hex}",
            on_succeeded=loaded_context,
            on_failed=failed,
        )

    def _refresh_sync_preview_sources(self, *, force: bool = False) -> None:
        """Scan sync and mapping artifacts for all recordings without blocking UI or queuing.

        The filesystem scan runs in the shared TaskRunner pool (same pattern as
        the project-context preload in :meth:`_sync_project_context`); only the
        small result application happens on the UI side.  A project-context
        generation guard drops stale scans so a slow scan can never republish
        a previous project's recording list.
        """
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        project_id = context.project_id
        context_generation = self._analysis_context_generation
        active_recording_id = (
            getattr(self.sync_preview_controller, "_active_recording_id", None)
            or context.recording_id
        )
        sync_port = self.sync_preview_port
        if sync_port is None:
            return

        refresh_key = (project_id, context_generation, active_recording_id)
        if not force and self._sync_sources_inflight_key == refresh_key:
            return

        self._sync_sources_refresh_seq += 1
        refresh_seq = self._sync_sources_refresh_seq
        self._sync_sources_inflight_key = refresh_key

        def _scan():
            refresh = getattr(sync_port, "refresh_recording_choices", None)
            if force and callable(refresh):
                return tuple(refresh(project_id))
            return tuple(sync_port.list_recording_choices(project_id))

        def _applied(_task_id: str, choices) -> None:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            current = self.project_context.current_context
            if (
                refresh_seq != self._sync_sources_refresh_seq
                or context_generation != self._analysis_context_generation
                or current is None
                or current.project_id != project_id
            ):
                return
            choices = tuple(choices or ())
            statuses = {
                c.recording_id: {
                    "has_external": bool(getattr(c, "has_external_video", False)),
                    "has_mapping": (
                        bool(c.sync_transfer_available)
                        if hasattr(c, "sync_transfer_available")
                        else bool(getattr(c, "mapping_available", False))
                    ),
                }
                for c in choices
            }
            signature = (
                project_id,
                context_generation,
                active_recording_id,
                choices,
                tuple(
                    (rec_id, info["has_external"], info["has_mapping"])
                    for rec_id, info in sorted(statuses.items())
                ),
            )
            if not force and self._sync_sources_last_signature == signature:
                return
            self._sync_sources_last_signature = signature
            if choices:
                self.sync_preview_controller.set_recording_choices(
                    project_id, choices, active_recording_id
                )
            if statuses:
                self.analysis_workspace.sync_preview_page.set_sync_statuses(statuses)

        def _failed(_task_id: str, error) -> None:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            log_event(
                "sync.refresh_sources_failed",
                "Fast scan of sync sources failed",
                level="WARNING",
                error=str(getattr(error, "message", error)),
            )

        try:
            self.task_runner.submit(
                _scan,
                task_id=f"sync_recording_scan_{uuid4().hex}",
                on_succeeded=_applied,
                on_failed=_failed,
            )
        except Exception as err:
            if self._sync_sources_inflight_key == refresh_key:
                self._sync_sources_inflight_key = None
            log_event(
                "sync.refresh_sources_failed",
                "Fast scan of sync sources failed",
                level="WARNING",
                error=err,
            )

    def _refresh_after_detection_task(self, _task_id: str, state: TaskState) -> None:
        """Show new results of any recording; a stopped batch can leave some too."""
        if state in {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED}:
            self._refresh_sync_preview_sources(force=True)
            self._refresh_overview()
