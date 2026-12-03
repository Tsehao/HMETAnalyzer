"""ApplicationBootstrap mixin: Label Epoch and GPS Epoch.

Label Epoch and GPS Epoch: recording/source load, timeline events, GPS track and
revision refresh.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from uuid import uuid4

from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.dto.geofence import GeofenceZoneView, LatLonPointView
from hmet_analyzer.application.dto.review import EventItemView
from hmet_analyzer.app.controllers.review_controller import ReviewController
from hmet_analyzer.app.theme.palette import GEOFENCE
from hmet_analyzer.infrastructure.logging.logger import log_event
from PySide6.QtCore import QCoreApplication


class EpochFlowMixin:
    """Label Epoch and GPS Epoch: recording/source load, timeline events, GPS track and
    revision refresh."""

    def _open_epoch_marker_dialog(self) -> None:
        """Open the marker segmentation workflow for the Epoch selection."""
        from hmet_analyzer.app.widgets.epoch_marker_dialog import EpochMarkerDialog

        existing = getattr(self, "_epoch_marker_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.raise_()
                    existing.activateWindow()
                    return
            except RuntimeError:
                pass
        page = self.analysis_workspace.epoch_labeling_page
        controller = self.epoch_labeling_controller
        vm = page.vm
        dialog = EpochMarkerDialog(
            page,
            controller=controller,
            design=vm._design,
            current_frame_provider=lambda: int(vm.currentFrame),
            total_frames_provider=lambda: int(vm._total_frames),
            draft_active_provider=lambda: bool(vm._draft_dirty or vm._draft_edited_section_id),
            current_recording_provider=lambda: controller.current_recording_id,
            seek_frame=vm.seekToFrame,
            target_recording_ids=vm.selected_recording_ids(),
        )
        connections = (
            (controller.markers_loaded, dialog.set_markers),
            (controller.marker_candidates_loaded, dialog.set_candidates),
            (controller.marker_rules_loaded, dialog.set_rules),
            (controller.segmentation_preview_loaded, dialog.set_preview),
            (controller.segmentation_saved, dialog.set_saved),
            (controller.marker_error_occurred, dialog.set_error),
            (controller.epoch_batch_progress_changed, dialog.set_batch_progress),
            (controller.epoch_batch_finished, dialog.set_batch_finished),
        )
        for signal, slot in connections:
            signal.connect(slot)

        def closed(_result: int = 0) -> None:
            for signal, slot in connections:
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            if getattr(self, "_epoch_marker_dialog", None) is dialog:
                self._epoch_marker_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(closed)
        self._epoch_marker_dialog = dialog
        dialog.show()
        controller.load_markers()
        controller.discover_marker_candidates()
        design_id = str(getattr(vm._design, "design_revision_id", "") or "")
        if design_id:
            controller.load_marker_rules(design_id)

    def _load_epoch_recording(self, recording_id: str) -> None:
        """Switch only the isolated Epoch playback and annotation context."""
        context = self.project_context.current_context
        if context is not None and recording_id:
            review_page = self.analysis_workspace.aoi_review_page
            run_ids = review_page.mapping_runs_for_recording(recording_id)
            if not run_ids:
                reader = getattr(self.review_controller, "review_port", None)
                if reader and hasattr(reader, "list_mapping_runs"):
                    try:
                        run_ids = tuple(
                            reader.list_mapping_runs(context.project_id, recording_id)
                        )
                    except Exception:
                        run_ids = ()
            self.epoch_labeling_controller.set_mapping_run_ids(run_ids)
            epoch_page = self.analysis_workspace.epoch_labeling_page
            # Avoid painting the previous recording's Review data while the
            # selected recording's asynchronous payload is loading.
            epoch_page.set_timeline_events(())
            epoch_page.set_timeline_fixations(())
            self._epoch_timeline_events_request = None
            self._begin_recording_load_measurement(
                "epoch", context.project_id, recording_id
            )
            self.epoch_labeling_controller.load_recording(context.project_id, recording_id)
            # Epoch always consumes the published mapping record when the
            # recording has one; without a record it keeps the latest run.
            run_id, version_id = self._published_review_target(recording_id)
            if run_id:
                self.review_controller.load_review_fixations(
                    context.project_id,
                    recording_id,
                    run_id,
                    version_id=version_id,
                )

    def _load_epoch_review_recording(self, recording_id: str | None = None) -> None:
        """Load the selected or inherited recording into Epoch Review."""
        self._load_gps_epoch_recording(recording_id, target_review=True)

    def _load_gps_epoch_recording(
        self,
        recording_id: str | None = None,
        *,
        target_review: bool = False,
    ) -> None:
        """Load a recording into the isolated GPS Epoch context.

        An explicit id comes from the page's recording rail; without one the
        page inherits the Label Epoch context's current recording.  Repeat
        loads of the same resolved source are no-ops so page switches stay
        cheap.
        """
        context = self.project_context.current_context
        if context is None:
            return
        controller = self.gps_epoch_controller
        gps_page = self.analysis_workspace.gps_epoch_page
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        for page in (gps_page, review_page):
            if page is not None and not getattr(page, "_project_id", ""):
                page._project_id = str(context.project_id)
        peer_design = getattr(self.epoch_labeling_controller, "_design", None)
        target = str(recording_id or "").strip() or str(
            (getattr(controller, "current_recording_id", "") if target_review else "")
            or getattr(self.epoch_labeling_controller, "current_recording_id", "")
            or getattr(context, "recording_id", "")
            or ""
        ).strip()
        if not target:
            if peer_design is not None and hasattr(controller, "sync_external_design"):
                controller.sync_external_design(peer_design)
            elif hasattr(controller, "load_project_design"):
                controller.load_project_design(context.project_id)
            return
        recording_id = target
        self.analysis_controller.load_aoi_event_runs(context.project_id, recording_id)
        current_source = getattr(controller, "source", None)
        current_project_id = str(
            getattr(current_source, "project_id", "")
            or getattr(controller, "_project_id", "")
            or ""
        )
        current_recording_id = str(
            getattr(current_source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        )
        if (
            current_project_id == str(context.project_id)
            and current_recording_id == recording_id
            and current_source is not None
            and gps_page.gps_track_loaded()
        ):
            # Same source already loaded: playback stays, but Label Epoch / GPS
            # may have changed (saved/deleted/finalized/reopened) sections/design.
            if peer_design is not None and hasattr(controller, "sync_external_design"):
                controller.sync_external_design(peer_design)
            controller.refresh_section_revision()
            self._load_gps_timeline_events(getattr(controller, "settings", None))
            aois = getattr(self.analysis_workspace.aoi_page, "_aois", ())
            if aois:
                gps_page.set_timeline_aois(aois)
                if review_page is not None:
                    review_page.set_timeline_aois(aois)
            run_id, version_id = self._published_review_target(recording_id)
            if run_id:
                self.review_controller.load_review_fixations(
                    context.project_id,
                    recording_id,
                    run_id,
                    version_id=version_id,
                )
            if target_review and review_page is not None:
                if getattr(review_page, "_source", None) is None:
                    review_page.set_source(current_source)
                if getattr(controller, "_section_revision", None) is not None:
                    review_page.set_section_revision(controller._section_revision)
                if not review_page.gps_track_loaded():
                    self._load_gps_track(context.project_id, recording_id)
                    self._load_gps_geofence_set(context.project_id, recording_id)
            return
        for page in (gps_page, review_page):
            if page is not None:
                page.set_gps_track(None)
                page.set_timeline_fixations(())
        controller.load_recording(context.project_id, recording_id)
        self._load_gps_track(context.project_id, recording_id)
        self._load_gps_geofence_set(context.project_id, recording_id)
        run_id, version_id = self._published_review_target(recording_id)
        if run_id:
            self.review_controller.load_review_fixations(
                context.project_id,
                recording_id,
                run_id,
                version_id=version_id,
            )

    def _on_epoch_menu_event_source_selected(
        self, recording_id: str, source_id: str, event_run_id: str, *, gps: bool = False,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        project_id = str(context.project_id)
        recording_id = str(recording_id or "")
        source_id = str(source_id or "original_scene")
        event_run_id = str(event_run_id or NATIVE_EVENT_RUN_ID)
        controller = self.gps_epoch_controller if gps else self.epoch_labeling_controller
        if not recording_id or str(controller.current_recording_id or "") != recording_id:
            return
        if not hasattr(self, "_epoch_menu_event_preferences"):
            self._epoch_menu_event_preferences = {}
        key = (bool(gps), project_id, recording_id)
        self._epoch_menu_event_preferences[key] = (source_id, event_run_id)
        current_source_id = str(getattr(controller.source, "analysis_source_id", "original_scene") or "original_scene")
        if current_source_id != source_id:
            # Persistence success reloads the selected video. The eventual
            # event_runs_loaded signal applies the remembered event only to
            # that newly resolved source, never to the previous video.
            self._set_analysis_source(recording_id, source_id)
        else:
            self._apply_epoch_menu_event_preference(gps=gps)

    def _apply_epoch_menu_event_preference(self, _runs=None, *, gps: bool = False) -> None:
        controller = self.gps_epoch_controller if gps else self.epoch_labeling_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return
        project_id = str(getattr(source, "project_id", ""))
        recording_id = str(getattr(source, "recording_id", ""))
        if project_id != str(context.project_id):
            return
        preferred = getattr(self, "_epoch_menu_event_preferences", {}).get((bool(gps), project_id, recording_id))
        if preferred is None or preferred[0] != str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"):
            return
        if preferred[0] != "original_scene":
            return  # A synchronized video owns its immutable projected events.
        requested_run = None if preferred[1] == NATIVE_EVENT_RUN_ID else preferred[1]
        if requested_run is not None and requested_run not in {
            str(getattr(run, "event_run_id", "")) for run in controller.event_runs
        }:
            return
        if controller.selected_event_run_id != requested_run:
            controller.choose_event_run(requested_run)

    def _sync_gps_event_run_context(self, settings) -> None:
        source = self.gps_epoch_controller.source
        if source is not None:
            project_id = str(getattr(source, "project_id", ""))
            recording_id = str(getattr(source, "recording_id", ""))
            run_id = str(getattr(settings, "selected_event_run_id", "") or NATIVE_EVENT_RUN_ID)
            for page_name in ("gps_epoch_page", "epoch_review_page"):
                page = getattr(self.analysis_workspace, page_name, None)
                if page is not None and hasattr(page, "set_event_run_context"):
                    page.set_event_run_context(project_id, recording_id, run_id)

    @staticmethod
    def _analysis_source_display_name(source_id: str) -> str:
        source_id = str(source_id or "original_scene")
        if source_id == "original_scene":
            return QCoreApplication.translate("EpochFlowMixin", "Original scene video")
        if source_id.startswith("sync:"):
            return QCoreApplication.translate("EpochFlowMixin", "Synced external video")
        return source_id

    def _sync_gps_peer_source_notice(self) -> None:
        """Flag when GPS and Label Epoch show one recording via different sources."""
        page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        if page is None or not hasattr(page, "set_peer_source_notice"):
            return
        gps_source = self.gps_epoch_controller.source
        epoch_source = self.epoch_labeling_controller.source
        text, detail = "", ""
        if (
            gps_source is not None
            and epoch_source is not None
            and str(getattr(gps_source, "project_id", "")) == str(getattr(epoch_source, "project_id", ""))
            and str(getattr(gps_source, "recording_id", "")) == str(getattr(epoch_source, "recording_id", ""))
        ):
            gps_id = str(getattr(gps_source, "analysis_source_id", "original_scene") or "original_scene")
            epoch_id = str(getattr(epoch_source, "analysis_source_id", "original_scene") or "original_scene")
            if gps_id != epoch_id:
                gps_name = self._analysis_source_display_name(gps_id)
                epoch_name = self._analysis_source_display_name(epoch_id)
                text = QCoreApplication.translate("EpochFlowMixin", "Video source differs from Label Epoch (this page: {gps_name})").format(gps_name=gps_name)
                detail = (
                    QCoreApplication.translate("EpochFlowMixin", 'This page uses “{gps_name}”, the Label Epoch page uses “{epoch_name}”.\nIntervals are saved per video source: intervals saved here do not appear under the other source, and vice versa.\nTo share intervals between both pages, select the same video source on both.').format(gps_name=gps_name, epoch_name=epoch_name)
                )
        page.set_peer_source_notice(text, detail)

    def _mark_epoch_revision_after_gps_save(self, state) -> None:
        """Invalidate only the matching standard Epoch context after a GPS commit."""
        if str(getattr(state, "value", state) or "").upper() != "SAVED":
            return
        context = self.project_context.current_context
        controller = self.gps_epoch_controller
        source = controller.source
        revision = self.analysis_workspace.gps_epoch_page._section_revision
        if context is None or source is None or revision is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        if (
            not project_id or project_id != str(context.project_id)
            or not recording_id or recording_id != str(controller.current_recording_id or "")
            or str(getattr(revision, "project_id", "")) != project_id
            or str(getattr(revision, "recording_id", "")) != recording_id
            or str(getattr(revision, "analysis_source_id", "original_scene") or "original_scene") != source_id
            or str(getattr(revision, "epoch_revision_id", "")) != str(controller.current_section_revision_id or "")
        ):
            return
        self._epoch_revision_refresh_scopes.add((project_id, recording_id, source_id))

    def _refresh_epoch_revision_after_gps_save(self) -> bool:
        """Read a committed GPS revision on Epoch entry, preserving unfinished drafts."""
        controller = self.epoch_labeling_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return False
        scope = (
            str(getattr(source, "project_id", "") or ""),
            str(getattr(source, "recording_id", "") or ""),
            str(getattr(source, "analysis_source_id", "original_scene") or "original_scene"),
        )
        if (
            scope not in self._epoch_revision_refresh_scopes
            or scope[0] != str(context.project_id)
            or scope[1] != str(controller.current_recording_id or "")
        ):
            return False
        page = self.analysis_workspace.epoch_labeling_page
        draft = getattr(page, "draft_form_widget", None)
        if (
            bool(getattr(page, "_draft_dirty", False))
            or bool(getattr(page, "_draft_range_locked", False))
            or (draft is not None and draft.isVisible())
        ):
            page.set_error(QCoreApplication.translate("EpochFlowMixin", "GPS Epoch updated the interval revision of this recording. Save or cancel the current draft first, then reopen this page to load the latest result."))
            return False
        self._epoch_revision_refresh_scopes.discard(scope)
        controller.load_recording(scope[0], scope[1])
        return True

    def _on_gps_epoch_source_loaded(self, source) -> None:
        """Read GPS fixation events and AOI/fixation overlays after source resolves."""
        self._gps_timeline_events_request = None
        self._gps_timeline_events_generation = getattr(self, "_gps_timeline_events_generation", 0) + 1
        gps_page = self.analysis_workspace.gps_epoch_page
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        gps_page.set_timeline_events(())
        if review_page is not None:
            review_page.set_timeline_events(())
        if source is not None:
            self._load_gps_timeline_events()
            project_id = str(getattr(source, "project_id", "") or "")
            recording_id = str(getattr(source, "recording_id", "") or "")
            source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
            if source_id != "original_scene" and project_id and recording_id:
                self._load_analysis_source_overlay(
                    project_id, recording_id, source_id=source_id
                )
            if (
                project_id
                and recording_id
                and getattr(self, "_gps_track_key", None) not in (None, (project_id, recording_id, source_id))
                and getattr(self, "_gps_track_key", (None, None))[1] == recording_id
            ):
                # The track was read for another video source of this recording.
                self._load_gps_track(project_id, recording_id, source_id)
            aois = getattr(self.analysis_workspace.aoi_page, "_aois", ())
            if aois:
                gps_page.set_timeline_aois(aois)
                if review_page is not None:
                    review_page.set_timeline_aois(aois)
            if project_id and recording_id:
                run_id, version_id = self._published_review_target(recording_id)
                if run_id:
                    self.review_controller.load_review_fixations(
                        project_id,
                        recording_id,
                        run_id,
                        version_id=version_id,
                    )

    def _load_gps_timeline_events(self, settings=None) -> None:
        """Load vendor/computed fixation events independently of AOI mapping.

        Use the existing read-only port and task runner, not ReviewController's
        single shared request generation: changing a hidden Review source must
        not cancel the visible GPS timeline or overwrite another page.
        """
        controller = self.gps_epoch_controller
        source = controller.source
        context = self.project_context.current_context
        if source is None or context is None:
            return
        project_id = str(getattr(source, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "")
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        if (project_id != str(context.project_id) or not recording_id
                or recording_id != str(controller.current_recording_id or "")):
            return
        event_run_id = str(getattr(settings, "selected_event_run_id", "") or NATIVE_EVENT_RUN_ID)
        request = (project_id, recording_id, source_id, event_run_id, self._analysis_context_generation)
        if getattr(self, "_gps_timeline_events_request", None) == request:
            return
        self._gps_timeline_events_request = request
        self._gps_timeline_events_generation = getattr(self, "_gps_timeline_events_generation", 0) + 1
        generation = self._gps_timeline_events_generation
        page = self.analysis_workspace.gps_epoch_page
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        page.set_timeline_events(())
        if review_page is not None:
            review_page.set_timeline_events(())
        review_port = self.review_port
        source_port = self.analysis_source_port
        external = source_id.startswith("sync:") or str(getattr(source, "kind", "")) == "synced_external"

        def work():
            if not external:
                return review_port.get_events(project_id, recording_id, event_run_id)
            # These immutable rows already contain V01's verified projection;
            # this bridge only converts units for the standard event DTO.
            rows = source_port.event_time_projection_rows(project_id, recording_id, source_id)
            events = []
            for row in rows:
                start = row.get("action_onset_us")
                end = row.get("action_offset_us")
                if start is None or end is None:
                    continue
                start, end = int(start), int(end)
                events.append(EventItemView(
                    event_id=str(row.get("event_id") or ""),
                    event_type=str(row.get("event_type") or "event"),
                    start_time_ms=start / 1000.0,
                    end_time_ms=end / 1000.0,
                    duration_ms=max(0, end - start) / 1000.0,
                    start_frame=(int(row["action_frame_start"]) if row.get("action_frame_start") not in (None, "") else None),
                    end_frame=(int(row["action_frame_end"]) if row.get("action_frame_end") not in (None, "") else None),
                    projected_interval=True,
                ))
            return events

        def matches():
            current = self.gps_epoch_controller.source
            context_now = self.project_context.current_context
            return (
                generation == getattr(self, "_gps_timeline_events_generation", None)
                and request == getattr(self, "_gps_timeline_events_request", None)
                and request[4] == self._analysis_context_generation
                and context_now is not None
                and str(context_now.project_id) == project_id
                and str(getattr(current, "project_id", "")) == project_id
                and str(getattr(current, "recording_id", "")) == recording_id
                and str(getattr(current, "analysis_source_id", "original_scene") or "original_scene") == source_id
            )

        def loaded(_task_id, events):
            if matches():
                page.set_timeline_events(events)
                if review_page is not None:
                    review_page.set_timeline_events(events)

        def failed(_task_id, error):
            if matches():
                self._gps_timeline_events_request = None  # A later entry/settings refresh can retry.
                page.set_timeline_events(())
                if review_page is not None:
                    review_page.set_timeline_events(())
                log_event("gps_epoch.timeline_events_failed", "GPS timeline events could not be read",
                          level="WARNING", project_id=project_id, recording_id=recording_id,
                          error=str(error))

        self.task_runner.submit(work, task_id=f"gps_timeline_events_{uuid4().hex}",
                                on_succeeded=loaded, on_failed=failed)

    def _on_gps_review_fixations_loaded(self, fixations: list) -> None:
        context = self.project_context.current_context
        gps_page = self.analysis_workspace.gps_epoch_page
        controller = self.gps_epoch_controller
        current_source = getattr(controller, "source", None)
        current_recording_id = str(
            getattr(current_source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        )
        req_key = getattr(self.review_controller, "_review_fixation_request_key", None)
        if context is None or current_source is None or not req_key:
            return
        source_id = str(getattr(current_source, "analysis_source_id", "original_scene") or "original_scene")
        requested_source_id = str(req_key[4] or "original_scene")
        if (
            str(req_key[0]) != str(context.project_id)
            or str(getattr(current_source, "project_id", "")) != str(context.project_id)
            or str(req_key[1]) != current_recording_id
            or source_id != requested_source_id
        ):
            return
        gps_page.set_timeline_fixations(fixations)
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        if review_page is not None:
            review_page.set_timeline_fixations(fixations)

    def _gps_track_source_id(self, recording_id: str) -> str:
        """The GPS page's video source when it shows this recording."""
        source = getattr(self.gps_epoch_controller, "source", None)
        if source is not None and str(getattr(source, "recording_id", "") or "") == str(recording_id):
            return str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        return "original_scene"

    def _load_gps_track(
        self, project_id: str, recording_id: str, source_id: str | None = None
    ) -> None:
        """Fetch the cached read-only GPS projection into the page.

        Point times are given on the page's video source: a synced video runs
        about 5.5 s behind the scene clock GPS is stamped on.
        """
        gps_page = self.analysis_workspace.gps_epoch_page
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        context = self.project_context.current_context
        if context is None or str(getattr(context, "project_id", "") or "") != str(project_id):
            return
        source_id = str(source_id or self._gps_track_source_id(recording_id))
        key = (str(project_id), str(recording_id), source_id)
        self._gps_track_key = key

        def is_current() -> bool:
            current = self.project_context.current_context
            return (
                getattr(self, "_gps_track_key", None) == key
                and current is not None
                and str(getattr(current, "project_id", "") or "") == str(project_id)
            )

        def apply(track) -> None:
            if not is_current():
                return
            gps_page.set_gps_track(track)
            if review_page is not None:
                review_page.set_gps_track(track)
            if (
                track is not None
                and str(getattr(track, "source_time_basis", "scene")) == "unavailable"
                and getattr(track, "points", ())
            ):
                gps_page.set_notice(QCoreApplication.translate(
                    "EpochFlowMixin",
                    "This synced source was built without a frame sync map, so GPS points "
                    "cannot be lined up with its video. Rebuild the synced source on the Sync page.",
                ))

        def fail(error) -> None:
            if not is_current():
                return
            gps_page.set_gps_track(None, error_message=str(error))
            if review_page is not None:
                review_page.set_gps_track(None, error_message=str(error))

        def read():
            return self.gps_port.get_gps_track(project_id, recording_id, source_id)

        runner = getattr(self, "task_runner", None)
        if source_id != "original_scene" and runner is not None:
            # The first read of a synced source parses its frame sync map.
            runner.submit(
                read,
                task_id=f"gps_track_{uuid4().hex}",
                on_succeeded=lambda _task_id, track: apply(track),
                on_failed=lambda _task_id, error: fail(error),
            )
            return
        try:
            track = read()
        except Exception as error:  # noqa: BLE001 - a port failure must not block entry
            fail(error)
            return
        apply(track)

    @staticmethod
    def _geofence_zone_views_from_payload(payload: object) -> tuple[GeofenceZoneView, ...]:
        zones: list[GeofenceZoneView] = []
        for item in (payload or ()):
            if isinstance(item, GeofenceZoneView):
                zones.append(item)
                continue
            if not isinstance(item, dict):
                continue
            center_raw = item.get("center")
            center = (
                LatLonPointView(float(center_raw["lat"]), float(center_raw["lon"]))
                if isinstance(center_raw, dict) and center_raw.get("lat") is not None and center_raw.get("lon") is not None
                else None
            )
            verts = tuple(
                LatLonPointView(float(v["lat"]), float(v["lon"]))
                for v in (item.get("vertices") or ())
                if isinstance(v, dict) and v.get("lat") is not None and v.get("lon") is not None
            )
            zones.append(
                GeofenceZoneView(
                    zone_id=str(item.get("zone_id") or item.get("id") or ""),
                    name=str(item.get("name") or QCoreApplication.translate("EpochFlowMixin", "Zone")),
                    shape=str(item.get("shape") or "polygon"),
                    center=center,
                    radius_m=(float(item["radius_m"]) if item.get("radius_m") is not None else None),
                    vertices=verts,
                    factor_id=str(item.get("factor_id") or ""),
                    level_id=str(item.get("level_id") or ""),
                    priority=int(item.get("priority") or 1),
                    min_dwell_ms=int(item.get("min_dwell_ms") if item.get("min_dwell_ms") is not None else 500),
                    gap_merge_ms=int(item.get("gap_merge_ms") if item.get("gap_merge_ms") is not None else 1500),
                    buffer_m=float(item.get("buffer_m") if item.get("buffer_m") is not None else 3.0),
                    color_hex=str(item.get("color_hex") or GEOFENCE),
                    enabled=bool(item.get("enabled", True)),
                )
            )
        return tuple(zones)

    def _load_gps_geofence_set(self, project_id: str, recording_id: str) -> None:
        epoch_port = getattr(self, "epoch_port", None)
        get_gf = getattr(epoch_port, "get_geofence_set", None)
        gps_page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        if not callable(get_gf) or gps_page is None:
            return

        def _work():
            return get_gf(project_id)

        def _done(_task_id: str, gf_set) -> None:
            current = self.project_context.current_context
            if current is None or str(current.project_id) != str(project_id):
                return
            for page in (gps_page, review_page):
                if page is not None and hasattr(page, "set_geofence_set"):
                    page.set_geofence_set(gf_set)
            self._preview_gps_geofence_epochs()

        self.task_runner.submit(
            _work,
            task_id=f"gps_geofence_load_{uuid4().hex}",
            on_succeeded=_done,
            on_failed=lambda _tid, _err: None,
        )

    def _save_gps_geofence_set(self, zones_payload: object) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        save_gf = getattr(epoch_port, "save_geofence_set", None)
        gps_page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        if context is None or not callable(save_gf) or gps_page is None:
            return
        project_id = str(context.project_id)
        zones = self._geofence_zone_views_from_payload(zones_payload)
        design_rev = getattr(getattr(gps_page, "_design", None), "design_revision_id", None)

        def _work():
            return save_gf(project_id, zones, design_revision_id=design_rev)

        def _done(_task_id: str, saved_set) -> None:
            current = self.project_context.current_context
            if current is None or str(current.project_id) != project_id:
                return
            review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
            for page in (gps_page, review_page):
                if page is not None and hasattr(page, "set_geofence_set"):
                    page.set_geofence_set(saved_set)
            self._preview_gps_geofence_epochs()

        def _err(_task_id: str, error) -> None:
            if hasattr(gps_page, "set_error"):
                gps_page.set_error(str(getattr(error, "message", error)))

        self.task_runner.submit(
            _work,
            task_id=f"gps_geofence_save_{uuid4().hex}",
            on_succeeded=_done,
            on_failed=_err,
        )

    def _preview_gps_geofence_epochs(self, *_args: object) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        preview_fn = getattr(epoch_port, "preview_epochs_from_geofences", None)
        gps_page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        controller = self.gps_epoch_controller
        if context is None or not callable(preview_fn) or gps_page is None:
            return
        project_id = str(context.project_id)
        source = getattr(controller, "source", None)
        recording_id = str(
            getattr(source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        ).strip()
        if not recording_id:
            return
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        total_frames = int(getattr(source, "total_frames", 0) or getattr(gps_page, "_total_frames", 0) or 0)
        fps = float(getattr(source, "fps", 0.0) or getattr(gps_page, "_fps", 30.0) or 30.0)
        raw_zones = gps_page.geofence_zone_payloads() if hasattr(gps_page, "geofence_zone_payloads") else ()
        zones = self._geofence_zone_views_from_payload(raw_zones)

        def _work():
            return preview_fn(
                project_id,
                recording_id,
                analysis_source_id=source_id,
                total_frames=total_frames,
                frame_rate=fps,
                zones=zones,
            )

        def _done(_task_id: str, preview) -> None:
            current = self.project_context.current_context
            if current is None or str(current.project_id) != project_id:
                return
            if hasattr(gps_page, "set_geofence_preview"):
                gps_page.set_geofence_preview(preview)

        self.task_runner.submit(
            _work,
            task_id=f"gps_geofence_preview_{uuid4().hex}",
            on_succeeded=_done,
            on_failed=lambda _tid, _err: None,
        )

    def _commit_gps_geofence_epochs(self, payload: object) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        save_gf = getattr(epoch_port, "save_geofence_set", None)
        commit_fn = getattr(epoch_port, "commit_epochs_from_geofences", None)
        gps_page = getattr(self.analysis_workspace, "gps_epoch_page", None)
        controller = self.gps_epoch_controller
        if context is None or not callable(commit_fn) or gps_page is None:
            return
        project_id = str(context.project_id)
        data = dict(payload) if isinstance(payload, dict) else {}
        rec_ids = tuple(str(x).strip() for x in (data.get("recording_ids") or ()) if str(x).strip())
        if not rec_ids:
            if hasattr(gps_page, "set_notice"):
                gps_page.set_notice(QCoreApplication.translate("EpochFlowMixin", "Check at least one recording on the left to compute."))
            return
        source = getattr(controller, "source", None)
        preview_rec = str(
            getattr(source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        ).strip()
        raw_primary = str(data.get("primary_recording_id") or preview_rec or rec_ids[0]).strip()
        primary_id = raw_primary if raw_primary in rec_ids else rec_ids[0]
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        design_rev = getattr(getattr(gps_page, "_design", None), "design_revision_id", None)
        zones = self._geofence_zone_views_from_payload(
            data.get("zones") or (gps_page.geofence_zone_payloads() if hasattr(gps_page, "geofence_zone_payloads") else ())
        )
        if hasattr(gps_page, "set_geofence_computing"):
            gps_page.set_geofence_computing(True, QCoreApplication.translate("EpochFlowMixin", "Computing {rec_ids} recording(s)…").format(rec_ids=len(rec_ids)))

        def _work():
            if callable(save_gf):
                save_gf(project_id, zones, design_revision_id=design_rev)
            return commit_fn(
                project_id,
                rec_ids,
                primary_recording_id=primary_id or rec_ids[0],
                analysis_source_id=source_id,
                design_revision_id=design_rev,
                replace_previous_gps=True,
                zones=zones,
            )

        def _done(_task_id: str, result) -> None:
            if hasattr(gps_page, "set_geofence_computing"):
                gps_page.set_geofence_computing(False, "")
            current = self.project_context.current_context
            if current is None or str(current.project_id) != project_id:
                return
            primary_rev = getattr(result, "primary_revision", None)
            current_source = getattr(controller, "source", None)
            active_rec = str(
                getattr(current_source, "recording_id", "")
                or getattr(controller, "current_recording_id", "")
                or ""
            ).strip()
            if primary_rev is not None and primary_rev.recording_id == active_rec:
                controller._section_revision = primary_rev
                controller._design = primary_rev.design
                controller.design_loaded.emit(primary_rev.design)
                controller.section_revision_loaded.emit(primary_rev)
                self._epoch_revision_refresh_scopes.add((project_id, primary_rev.recording_id, source_id))
            elif primary_rev is not None:
                self._epoch_revision_refresh_scopes.add((project_id, primary_rev.recording_id, source_id))
                controller.refresh_section_revision()
            else:
                controller.refresh_section_revision()
            refresh_overview = getattr(self, "_refresh_overview", None)
            if callable(refresh_overview):
                refresh_overview()
            committed_recs = sum(1 for item in getattr(result, "results", ()) if item.status == "committed")
            added = int(getattr(result, "total_added_count", 0) or 0)
            warnings = list(getattr(result, "warnings", ()) or ())
            if hasattr(gps_page, "set_notice"):
                if added == 0 and warnings:
                    gps_page.set_notice(QCoreApplication.translate("EpochFlowMixin", "Computed 0 epoch interval(s): {value}").format(value=warnings[0]))
                else:
                    gps_page.set_notice(QCoreApplication.translate("EpochFlowMixin", "Computed {added} epoch interval(s) across {committed_recs} recording(s)").format(added=added, committed_recs=committed_recs))
            self._preview_gps_geofence_epochs()

        def _err(_task_id: str, error) -> None:
            if hasattr(gps_page, "set_geofence_computing"):
                gps_page.set_geofence_computing(False, "")
            if hasattr(gps_page, "set_error"):
                gps_page.set_error(str(getattr(error, "message", error)))

        self.task_runner.submit(
            _work,
            task_id=f"gps_geofence_commit_{uuid4().hex}",
            on_succeeded=_done,
            on_failed=_err,
        )

    def _apply_epoch_review_revision(
        self,
        project_id: str,
        source_id: str,
        revision,
        *,
        notice: str = "",
        refresh_overview: bool = False,
    ) -> None:
        current = self.project_context.current_context
        if current is None or str(current.project_id) != str(project_id) or revision is None:
            return
        controller = self.gps_epoch_controller
        current_source = getattr(controller, "source", None)
        current_rec = str(
            getattr(current_source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        )
        if current_rec and str(getattr(revision, "recording_id", "")) != current_rec:
            return
        controller._section_revision = revision
        controller._design = revision.design
        controller.design_loaded.emit(revision.design)
        controller.section_revision_loaded.emit(revision)
        self._epoch_revision_refresh_scopes.add(
            (str(project_id), str(revision.recording_id), str(source_id))
        )
        if refresh_overview:
            refresh_fn = getattr(self, "_refresh_overview", None)
            if callable(refresh_fn):
                refresh_fn()
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        if notice and review_page is not None and hasattr(review_page, "set_notice"):
            review_page.set_notice(notice)

    def _set_epoch_section_review_status(self, section_id: str, review_status: str) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        controller = self.gps_epoch_controller
        if context is None or epoch_port is None:
            return
        source = getattr(controller, "source", None)
        recording_id = str(
            getattr(source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        ).strip()
        revision = getattr(controller, "_section_revision", None) or getattr(
            review_page, "_section_revision", None
        )
        revision_id = str(getattr(revision, "epoch_revision_id", "") or "").strip()
        if not recording_id or not revision_id:
            return
        project_id = str(context.project_id)
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")

        def _work():
            return epoch_port.set_section_review_status(
                project_id,
                recording_id,
                revision_id,
                str(section_id),
                str(review_status),
                analysis_source_id=source_id,
            )

        self.task_runner.submit(
            _work,
            task_id=f"epoch_review_status_{uuid4().hex}",
            on_succeeded=lambda _tid, rev: self._apply_epoch_review_revision(
                project_id, source_id, rev
            ),
            on_failed=lambda _tid, err: (
                review_page.set_error(str(getattr(err, "message", err)))
                if review_page is not None and hasattr(review_page, "set_error")
                else None
            ),
        )

    def _restore_gps_epoch_section(self, section_id: str) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        controller = self.gps_epoch_controller
        if context is None or epoch_port is None:
            return
        source = getattr(controller, "source", None)
        recording_id = str(
            getattr(source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        ).strip()
        revision = getattr(controller, "_section_revision", None) or getattr(
            review_page, "_section_revision", None
        )
        revision_id = str(getattr(revision, "epoch_revision_id", "") or "").strip()
        if not recording_id or not revision_id or source is None:
            return
        project_id = str(context.project_id)
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")
        video_sha256 = str(getattr(source, "video_sha256", "") or "")
        total_frames = int(getattr(source, "total_frames", 0) or getattr(review_page, "_total_frames", 0) or 0)
        fps = float(getattr(source, "fps", 0.0) or getattr(review_page, "_fps", 30.0) or 30.0)

        def _work():
            return epoch_port.restore_gps_section(
                project_id,
                recording_id,
                revision_id,
                str(section_id),
                video_sha256,
                total_frames,
                frame_rate=fps,
                analysis_source_id=source_id,
            )

        self.task_runner.submit(
            _work,
            task_id=f"epoch_restore_gps_{uuid4().hex}",
            on_succeeded=lambda _tid, rev: self._apply_epoch_review_revision(
                project_id, source_id, rev, notice=QCoreApplication.translate("EpochFlowMixin", "Restored GPS auto interval")
            ),
            on_failed=lambda _tid, err: (
                review_page.set_error(str(getattr(err, "message", err)))
                if review_page is not None and hasattr(review_page, "set_error")
                else None
            ),
        )

    def _publish_epoch_review(self) -> None:
        context = self.project_context.current_context
        epoch_port = getattr(self, "epoch_port", None)
        review_page = getattr(self.analysis_workspace, "epoch_review_page", None)
        controller = self.gps_epoch_controller
        if context is None or epoch_port is None:
            return
        source = getattr(controller, "source", None)
        recording_id = str(
            getattr(source, "recording_id", "")
            or getattr(controller, "current_recording_id", "")
            or ""
        ).strip()
        revision = getattr(controller, "_section_revision", None) or getattr(
            review_page, "_section_revision", None
        )
        revision_id = str(getattr(revision, "epoch_revision_id", "") or "").strip()
        if not recording_id or not revision_id:
            return
        project_id = str(context.project_id)
        source_id = str(getattr(source, "analysis_source_id", "original_scene") or "original_scene")

        def _work():
            return epoch_port.publish_epoch_review(
                project_id,
                recording_id,
                revision_id,
                analysis_source_id=source_id,
            )

        self.task_runner.submit(
            _work,
            task_id=f"epoch_review_publish_{uuid4().hex}",
            on_succeeded=lambda _tid, rev: self._apply_epoch_review_revision(
                project_id,
                source_id,
                rev,
                notice=QCoreApplication.translate("EpochFlowMixin", "Epoch review confirmed and published"),
                refresh_overview=True,
            ),
            on_failed=lambda _tid, err: (
                review_page.set_error(str(getattr(err, "message", err)))
                if review_page is not None and hasattr(review_page, "set_error")
                else None
            ),
        )

    def _epoch_source_selection_matches(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        *,
        allow_source_unresolved: bool = False,
    ) -> bool:
        """Match an Epoch callback to its current project, recording, and source."""
        context = self.project_context.current_context
        if (
            context is None
            or str(getattr(context, "project_id", "") or "") != str(project_id)
        ):
            return False
        controller_project_id = str(
            getattr(self.epoch_labeling_controller, "_project_id", "") or ""
        ).strip()
        controller_recording_id = str(
            getattr(self.epoch_labeling_controller, "current_recording_id", "") or ""
        ).strip()
        if controller_project_id and controller_project_id != str(project_id):
            return False
        if controller_recording_id and controller_recording_id != str(recording_id):
            return False
        source = self.epoch_labeling_controller.source
        if source is None:
            return bool(allow_source_unresolved)
        return bool(
            str(getattr(source, "project_id", "") or "") == str(project_id)
            and str(getattr(source, "recording_id", "") or "") == str(recording_id)
            and str(
                getattr(source, "analysis_source_id", "original_scene")
                or "original_scene"
            ).strip()
            == str(source_id or "original_scene").strip()
        )

    def _on_epoch_source_loaded(self, source) -> None:
        scope = self._project_ready_scope
        if scope is not None:
            scope.run(self._apply_epoch_source_loaded, source)
        else:
            self._apply_epoch_source_loaded(source)

    def _apply_epoch_source_loaded(self, source) -> None:
        """Load timeline events after the matching source has reset its lanes."""
        if source is None:
            self._epoch_timeline_events_request = None
            pending = self._epoch_source_events_cache
            context = self.project_context.current_context
            project_id = str(getattr(context, "project_id", "") or "")
            recording_id = str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            if pending is not None and pending[:2] != (project_id, recording_id):
                self._epoch_source_events_cache = None
            return
        context = self.project_context.current_context
        project_id = str(getattr(context, "project_id", "") or "")
        recording_id = str(getattr(source, "recording_id", "") or "").strip()
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if (
            not project_id
            or str(getattr(source, "project_id", "") or "") != project_id
            or not recording_id
            or str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            != recording_id
            or not self._epoch_source_selection_matches(
                project_id, recording_id, source_id
            )
        ):
            self._epoch_timeline_events_request = None
            cached = self._epoch_source_events_cache
            if cached is not None and cached[:3] != (
                project_id,
                recording_id,
                source_id,
            ):
                self._epoch_source_events_cache = None
            return

        # The source-loaded signal follows EpochLabelingPage.set_source in the
        # connection order. Starting the read here means a fast native-event
        # response cannot be erased by the later recording/source reset.
        self._load_epoch_timeline_events(None, recording_id)
        cached = self._epoch_source_events_cache
        if cached is not None:
            if cached[:3] == (project_id, recording_id, source_id):
                self.analysis_workspace.epoch_labeling_page.set_timeline_events(
                    cached[3]
                )
            else:
                self._epoch_source_events_cache = None
        if (
            str(getattr(source, "kind", "") or "") == "synced_external"
            or source_id.startswith("sync:")
        ):
            # Reuse an in-flight bootstrap overlay when available; otherwise
            # load the projection now for a user-selected recording/source.
            self._load_analysis_source_overlay(
                project_id, recording_id, source_id=source_id
            )
        # Seed/re-sync timeline AOIs and fixations for the active source
        aois = getattr(self.analysis_workspace.aoi_page, "_aois", ())
        if aois:
            self.analysis_workspace.epoch_labeling_page.set_timeline_aois(aois)
        run_id, version_id = self._published_review_target(recording_id)
        if run_id:
            self.review_controller.load_review_fixations(
                project_id,
                recording_id,
                run_id,
                version_id=version_id,
            )

    def _load_epoch_timeline_events(
        self,
        event_run_id: object | None,
        recording_id: str | None = None,
    ) -> None:
        """Load Epoch's lower ruler through AOI Review's event data path."""
        context = self.project_context.current_context
        source = self.epoch_labeling_controller.source
        target_recording_id = str(
            recording_id
            or getattr(self.epoch_labeling_controller, "current_recording_id", "")
            or getattr(source, "recording_id", "")
            or ""
        ).strip()
        if context is None or not context.project_id or not target_recording_id:
            self._epoch_timeline_events_request = None
            return
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        source_recording_id = str(getattr(source, "recording_id", "") or "").strip()
        if (
            source is None
            or source_recording_id != target_recording_id
            or not self._epoch_source_selection_matches(
                context.project_id, target_recording_id, source_id
            )
        ):
            self._epoch_timeline_events_request = None
            return
        selected_run_id = str(event_run_id or "").strip() or NATIVE_EVENT_RUN_ID
        request = (
            str(context.project_id),
            target_recording_id,
            selected_run_id,
            source_id,
        )
        self._epoch_timeline_events_request = request
        if (
            str(getattr(source, "kind", "") or "") == "synced_external"
            or source_id.startswith("sync:")
        ):
            return
        applied = getattr(self, "_epoch_timeline_events_applied", None)
        if (
            applied is not None
            and applied[0] == request
            and getattr(self.analysis_workspace.epoch_labeling_page, "_timeline_events", None) is applied[1]
        ):
            # The page already shows these events (e.g. coming back from the
            # GPS Epoch or Review tab): do not read them from disk again.
            return
        self.review_controller.load_events_async(*request[:3])

    def _on_epoch_review_events_loaded(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: str,
        events,
    ) -> None:
        """Apply only the currently selected original-scene event stream."""
        request = self._epoch_timeline_events_request
        if request is None or tuple(map(str, request[:3])) != (
            str(project_id),
            str(recording_id),
            str(event_run_id or ""),
        ):
            return
        context = self.project_context.current_context
        source = self.epoch_labeling_controller.source
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if (
            context is None
            or str(getattr(context, "project_id", "") or "") != str(project_id)
            or str(
                getattr(self.epoch_labeling_controller, "current_recording_id", "")
                or ""
            )
            != str(recording_id)
            or str(getattr(source, "project_id", "") or "") != str(project_id)
            or str(getattr(source, "recording_id", "") or "") != str(recording_id)
            or source_id != request[3]
            or source_id.startswith("sync:")
            or str(getattr(source, "kind", "") or "") == "synced_external"
            or not self._epoch_source_selection_matches(
                project_id, recording_id, source_id
            )
        ):
            return
        # An empty result is authoritative for the selected source/run and
        # must clear prior event bars just like a non-empty result replaces
        # them.
        event_rows = tuple(events or ())
        self.analysis_workspace.epoch_labeling_page.set_timeline_events(event_rows)
        self._epoch_timeline_events_applied = (tuple(request), event_rows)

    def _on_epoch_source_events_loaded(
        self,
        project_id: str,
        recording_id: str,
        source_id: str,
        events,
    ) -> None:
        """Cache one external result and apply it only to its matching source."""
        scope = (str(project_id), str(recording_id), str(source_id))
        if not self._epoch_source_selection_matches(
            *scope, allow_source_unresolved=True
        ):
            return
        source = self.epoch_labeling_controller.source
        event_rows = tuple(events or ())
        self._epoch_source_events_cache = (*scope, event_rows)
        if source is not None:
            self.analysis_workspace.epoch_labeling_page.set_timeline_events(
                event_rows
            )

    def _on_epoch_settings_loaded(self, settings) -> None:
        """Refresh the lower ruler when the persisted event run is resolved."""
        source = self.epoch_labeling_controller.source
        if source is None:
            return
        self._load_epoch_timeline_events(
            getattr(settings, "selected_event_run_id", None),
            str(getattr(source, "recording_id", "") or ""),
        )

    def _load_epoch_mapping_frame_data(self, presentation=None) -> None:
        """Reuse Review's run-aware, latest-frame-wins Mapping overlay loader."""
        epoch_page = self.analysis_workspace.epoch_labeling_page
        mask_enabled = (
            epoch_page.mask_overlay_enabled()
            if hasattr(epoch_page, "mask_overlay_enabled")
            else epoch_page.show_mask_btn.isChecked()
        )
        semantic_enabled = (
            epoch_page.semantic_overlay_enabled()
            if hasattr(epoch_page, "semantic_overlay_enabled")
            else epoch_page.show_semantic_btn.isChecked()
        )
        if not (mask_enabled or semantic_enabled):
            return
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        source = self.epoch_labeling_controller.source
        if source is None:
            return
        frame = getattr(presentation, "frame", None) if presentation is not None else None
        frame_index = getattr(frame, "frame_index", None)
        if frame_index is None:
            frame_index = self.epoch_labeling_controller.current_frame_index
        target_frame = int(frame_index)
        if (
            presentation is not None
            and target_frame in self.epoch_labeling_controller._mapping_frame_cache
        ):
            return
        run_ids = self.analysis_workspace.aoi_review_page.mapping_runs_for_recording(
            source.recording_id
        )
        if run_ids:
            self.review_controller.load_mapping_frame_data_async(
                context.project_id,
                source.recording_id,
                run_ids,
                target_frame,
                playback=bool(self.epoch_labeling_controller.is_playing),
            )
