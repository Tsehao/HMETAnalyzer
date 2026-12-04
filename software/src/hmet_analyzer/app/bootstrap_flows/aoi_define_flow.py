"""ApplicationBootstrap mixin: AOI definition page.

AOI definition (Page6): shared AOI player, SAM preload, AOI library actions, run monitor
/ tracking and mapping completion.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QDialog, QMessageBox

from headgaze_v01.api.aoi_assets import decode_rle_mask
from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.theme.palette import AOI_DEFAULT, cool_tone
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.app.pages.analysis.aoi_save_dialog import AoiSaveDialog
from hmet_analyzer.app.pages.analysis.aoi_scope_dialog import AoiScopeDialog
from hmet_analyzer.app.pages.analysis.aoi_semantic_editor import SemanticAoiEditor
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from PySide6.QtCore import QCoreApplication


class AoiDefineFlowMixin:
    """AOI definition (Page6): shared AOI player, SAM preload, AOI library actions, run
    monitor / tracking and mapping completion."""

    def _load_aoi_recording(self, recording_id: str) -> None:
        """Switch only AOI's frame-editor recording after the dirty guard."""
        context = self.project_context.current_context
        if context is None or not recording_id:
            return
        if self.aoi_controller.request_navigation("recording").value == "REQUIRE_CONFIRMATION":
            self.aoi_controller.error_occurred.emit(UserError(
                code="UNSAVED_AOI_EDIT",
                title=QCoreApplication.translate("AoiDefineFlowMixin", "AOI edit is not saved"),
                message=QCoreApplication.translate("AoiDefineFlowMixin", "Save or discard the current AOI edit before changing recording."),
                retryable=False,
            ))
            return
        source_id = self.analysis_workspace.aoi_page.analysis_source_id_for_recording(
            recording_id
        )
        self._begin_recording_load_measurement(
            "aoi_define", context.project_id, recording_id, source_id=source_id
        )
        self.aoi_controller.set_context(
            context.project_id,
            recording_id,
            analysis_source_id=source_id,
        )
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id=source_id
        )
        # Keep AOI Mapping aligned with Event Detection for native scenes.
        # An external source owns its fixation table, so its source id is the
        # mapping event context and cannot be overwritten by the native
        # selector when a recording is opened after choosing external video.
        if str(source_id).startswith("sync:"):
            selected_event_run_id = str(source_id)
        else:
            event_page = self.analysis_workspace.event_detection_page
            selected_event_run_id = getattr(event_page, "_visual_event_run_id", None)
            if getattr(event_page, "_visual_recording_id", None) != recording_id:
                selected_event_run_id = None
            selected_event_run_id = selected_event_run_id or NATIVE_EVENT_RUN_ID
        self.analysis_workspace.aoi_page.set_event_run_context(
            context.project_id,
            recording_id,
            selected_event_run_id,
        )
        # The in-memory catalog slot still describes the previous recording;
        # read the target recording's run directory so its computed-event
        # options appear without re-running detection.
        self.analysis_controller.load_aoi_event_runs(
            context.project_id,
            str(recording_id),
        )
        if str(source_id).startswith("sync:"):
            self._load_analysis_source_overlay(
                context.project_id, recording_id, source_id=source_id
            )
        else:
            self.review_controller.load_events_async(
                context.project_id,
                recording_id,
                selected_event_run_id,
            )
            self.review_controller.load_gaze_batch_async(
                context.project_id,
                recording_id,
                offset=0,
                limit=5000,
            )

    def _restore_active_aoi_player_snapshot(self, snapshot) -> None:
        """Repaint the visible video surface without restarting overlay reads."""
        source = getattr(snapshot, "source", None)
        if source is None:
            return
        context = self.project_context.current_context
        if context is None or str(getattr(source, "project_id", "")) != str(context.project_id):
            return

        presentation = getattr(snapshot, "presentation", None)
        state = getattr(snapshot, "playback_state", None)
        if self.router.current_route is PrimaryRoute.ANALYSIS:
            index = self.analysis_workspace.stack.currentIndex()
            if index == AnalysisPage.EVENTS:
                page = self.analysis_workspace.event_detection_page
                source_id = str(
                    getattr(source, "analysis_source_id", "original_scene")
                    or "original_scene"
                )
                if (
                    source_id != "original_scene"
                    or not self._event_page_accepts_recording(
                        getattr(source, "recording_id", None)
                    )
                ):
                    return
                self._record_recording_source_resolved("event", source)
                page_needs_gaze_restore = (
                    getattr(page, "_scene_source", None) != source
                    or not getattr(page, "_scene_gaze_samples", ())
                )
                if getattr(page, "_scene_source", None) != source:
                    page.set_scene_video_source(source)
                if state is not None:
                    page.set_scene_playback_state(state)
                if presentation is not None:
                    self._record_recording_frame_milestone(
                        "event", source, presentation, presented=False
                    )
                    page.set_scene_frame_presentation(presentation)
                    self._request_event_gaze_window_at(
                        presentation.frame_time_us,
                        force_publish=page_needs_gaze_restore,
                    )
                    self._record_recording_frame_milestone(
                        "event", source, presentation, presented=True
                    )
                return

            if index in {AnalysisPage.AOI_DEFINE, AnalysisPage.AOI_REVIEW}:
                page = (
                    self.analysis_workspace.aoi_page
                    if index == AnalysisPage.AOI_DEFINE
                    else self.analysis_workspace.aoi_review_page
                )
                recording_id = str(getattr(source, "recording_id", "") or "")
                expected_source_id = page.analysis_source_id_for_recording(recording_id)
                if str(getattr(source, "analysis_source_id", "original_scene")) != str(
                    expected_source_id
                ):
                    return
                page_name = "aoi_define" if index == AnalysisPage.AOI_DEFINE else "aoi_review"
                self._record_recording_source_resolved(page_name, source)
                if getattr(page, "_page6_source", None) != source:
                    # A same-pixel source revision can carry new overlay
                    # lineage.  Update the page's descriptor through the
                    # scoped snapshot path, then restore the cached frame
                    # below; do not replay source_loaded's broad consumers.
                    page.set_source(source)
                else:
                    page.ensure_page6_source(source)
                rate_combo = getattr(page, "frame_rate_combo", None)
                if rate_combo is not None:
                    rates = (0.25, 0.5, 1.0, 2.0)
                    playback_rate = float(getattr(snapshot, "playback_rate", 1.0) or 1.0)
                    nearest_index = min(
                        range(len(rates)),
                        key=lambda index: abs(rates[index] - playback_rate),
                    )
                    rate_combo.blockSignals(True)
                    rate_combo.setCurrentIndex(nearest_index)
                    rate_combo.blockSignals(False)
                page.restore_page6_playback_position(
                    getattr(snapshot, "current_frame_index", None)
                )
                if state is not None:
                    page.set_playback_state(state)
                if presentation is not None:
                    self._record_recording_frame_milestone(
                        page_name, source, presentation, presented=False
                    )
                    page.set_frame_presentation(presentation)
                    self._record_recording_frame_milestone(
                        page_name, source, presentation, presented=True
                    )
                    # Frames decoded while another page was visible skipped
                    # the AOI bridge, so a reused frame must arm it here.
                    if index == AnalysisPage.AOI_DEFINE and not self.aoi_controller.is_dirty:
                        self._sync_aoi_frame_context(presentation)
                return

    def _on_aoi_source_overlay_scope_changed(self, old_source, new_source) -> None:
        """Refresh scoped overlays while retaining an identical decoded frame."""
        if old_source is None or new_source is None:
            return
        project_id = str(getattr(new_source, "project_id", "") or "")
        recording_id = str(getattr(new_source, "recording_id", "") or "")
        source_id = str(
            getattr(new_source, "analysis_source_id", "original_scene")
            or "original_scene"
        )
        if (
            not project_id
            or not recording_id
            or str(getattr(old_source, "project_id", "") or "") != project_id
            or str(getattr(old_source, "recording_id", "") or "") != recording_id
            or str(getattr(old_source, "analysis_source_id", "original_scene") or "original_scene")
            != source_id
        ):
            return
        active_context = self.project_context.current_context
        if active_context is None or str(active_context.project_id) != project_id:
            return

        source_key = (project_id, recording_id, source_id)
        self._analysis_source_gaze_samples.pop(source_key, None)
        self._analysis_gaze_batches.pop(source_key, None)

        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page._clear_review_mapping_data()
            review_page._review_mapping_prefetch_key = None
            review_page.set_review_fixations(())
            self.review_controller.invalidate_mapping_frame_prefetch()

        is_synced_source = (
            source_id.startswith("sync:")
            or str(getattr(new_source, "analysis_source_kind", "") or "")
            == "synced_external"
        )
        if is_synced_source:
            for page in (
                self.analysis_workspace.aoi_page,
                review_page,
            ):
                page.set_analysis_source_overlay(source_id, (), ())
            self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                source_id, (), replace=True
            )
            # The request key is intentionally superseded even when the source
            # id stays the same: the projection/alignment revision changed.
            self._analysis_source_overlay_generation += 1
            self._analysis_source_overlay_active_key = None
            self._analysis_source_overlay_inflight = None
            self._load_analysis_source_overlay(
                project_id,
                recording_id,
                source_id=source_id,
            )
        else:
            for page in (
                self.analysis_workspace.aoi_page,
                review_page,
            ):
                page.set_events(())
                page.set_gaze_samples(())
            self.epoch_labeling_controller.set_analysis_source_gaze_samples(
                source_id, (), replace=True
            )
            event_page = self.analysis_workspace.event_detection_page
            if self._event_page_accepts_recording(recording_id):
                event_page.set_events(())
                event_page.set_gaze_samples(())
                self._event_playback_request_key = None
                selected_event_run_id = str(
                    getattr(new_source, "event_run_id", None)
                    or getattr(event_page, "_visual_event_run_id", None)
                    or NATIVE_EVENT_RUN_ID
                )
                self._load_event_playback_artifacts(
                    project_id,
                    recording_id,
                    selected_event_run_id,
                )
            selected_event_run_id = str(
                getattr(new_source, "event_run_id", None)
                or (
                    getattr(event_page, "_visual_event_run_id", None)
                    if self._event_page_accepts_recording(recording_id)
                    else None
                )
                or NATIVE_EVENT_RUN_ID
            )
            self.review_controller.load_events_async(
                project_id,
                recording_id,
                selected_event_run_id,
            )
            self.review_controller.load_gaze_batch_async(
                project_id,
                recording_id,
                offset=0,
                limit=5000,
            )

        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            self._load_page7_review_fixations(recording_id)
            if (
                self.router.current_route is PrimaryRoute.ANALYSIS
                and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_REVIEW
            ):
                self._load_aoi_review_frame_data(
                    self.aoi_frame_controller.current_presentation
                )

    def _load_tracking_preflight(
        self,
        recording_ids: tuple[str, ...],
        aoi_ids: tuple[str, ...],
        tracker_id: str,
        range_mode: str,
        start_frame: int | None = None,
        end_frame: int | None = None,
        analysis_source_ids_by_recording: dict[str, str] | None = None,
    ) -> None:
        self._mapping_preflight_generation += 1
        request_generation = self._mapping_preflight_generation
        context = self.project_context.current_context
        if context is None:
            (self.analysis_workspace.run_monitor_page.set_readiness_text if hasattr(self.analysis_workspace.run_monitor_page, "set_readiness_text") else self.analysis_workspace.run_monitor_page.readiness_status.setText)(
                QCoreApplication.translate("AoiDefineFlowMixin", "Open a project before checking mapping conditions.")
            )
            return

        page = self.analysis_workspace.run_monitor_page
        page.begin_preflight(
            QCoreApplication.translate("AoiDefineFlowMixin", "Preparing AOI initialization, then checking mapping conditions…")
        )

        source_map = analysis_source_ids_by_recording
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        if source_map is None and callable(source_selector):
            source_map = source_selector(recording_ids)

        def continue_preflight(_saved: tuple[tuple[str, str], ...]) -> None:
            if request_generation != self._mapping_preflight_generation:
                return
            current_context = self.project_context.current_context
            if current_context is None or current_context.project_id != context.project_id:
                return
            if source_map is None:
                self.aoi_tracking_controller.load_preflight(
                    context.project_id,
                    recording_ids,
                    aoi_ids,
                    tracker_id,
                    range_mode,
                    start_frame,
                    end_frame,
                )
            else:
                self.aoi_tracking_controller.load_preflight(
                    context.project_id,
                    recording_ids,
                    aoi_ids,
                    tracker_id,
                    range_mode,
                    start_frame,
                    end_frame,
                    analysis_source_ids_by_recording=source_map,
                )

        self.aoi_controller.auto_initialize_anchors(
            recording_ids,
            aoi_ids,
            analysis_source_ids_by_recording=source_map,
            on_finished=continue_preflight,
        )

    def _schedule_sam_preload(self) -> None:
        """Warm SAM2 once the runner is idle, never during the open storm.

        The warm-up itself is deduplicated by the controller (ready /
        in-flight); this gate only delays its start until the project-open
        burst (summary, analysis snapshot, event loads) has drained, so its
        seconds of GIL-heavy model construction no longer freeze page
        switches on entry.
        """
        adaptive_profile = getattr(self, "adaptive_profile", None)
        if adaptive_profile is not None and not getattr(adaptive_profile, "sam_auto_preload", True):
            log_event(
                "aoi.sam_preload_skipped_adaptive_tier",
                "Skipped automatic SAM2 preload under non-full hardware profile",
                level="INFO",
                effective_tier=str(getattr(adaptive_profile, "effective_tier", "")),
            )
            return
        if self._sam_preload_scheduled:
            return
        self._sam_preload_scheduled = True

        def _maybe_preload(attempt: int = 0) -> None:
            runner = getattr(self, "task_runner", None)
            if runner is not None and runner.active_tasks and attempt < 20:
                QTimer.singleShot(500, lambda: _maybe_preload(attempt + 1))
                return
            self._sam_preload_scheduled = False
            self.aoi_controller.preload_sam_model()

        QTimer.singleShot(800, _maybe_preload)

    def _open_aoi_definition_from_run_monitor(self) -> None:
        """Return to the visible AOI definition tab from Run monitor."""
        self.analysis_workspace.aoi_page.show_aoi_definition()
        self.analysis_workspace.switch_sub_page(AnalysisPage.AOI_DEFINE)

    @staticmethod
    def _selected_tracking_frame_range(page) -> tuple[int | None, int | None] | tuple[()]:
        selector = getattr(page, "selected_frame_range", None)
        if not callable(selector):
            return ()
        return tuple(selector())

    def _run_monitor_preflight(self) -> None:
        """Read the Run monitor scope and start the real mapping preflight."""
        page = self.analysis_workspace.run_monitor_page
        frame_range = self._selected_tracking_frame_range(page)
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        if callable(source_selector):
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                (page.tracker_id() if hasattr(page, "tracker_id") else str(page.tracker_combo.currentData() or "cutie")),
                (page.frame_range_mode() if hasattr(page, "frame_range_mode") else str(page.range_combo.currentData() or "FULL_VIDEO")),
                *frame_range,
                analysis_source_ids_by_recording=source_selector(
                    page.selected_recording_ids()
                ),
            )
        else:
            # Keep the legacy AOI Tracking page contract intact for older
            # integrations; only the real Run Monitor exposes source pins.
            self._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                (page.tracker_id() if hasattr(page, "tracker_id") else str(page.tracker_combo.currentData() or "cutie")),
                (page.frame_range_mode() if hasattr(page, "frame_range_mode") else str(page.range_combo.currentData() or "FULL_VIDEO")),
                *frame_range,
            )

    def _start_tracking_from_run_monitor(self) -> None:
        """Route the existing Run monitor Start run button to AOI mapping."""
        page = self.analysis_workspace.run_monitor_page
        frame_range = self._selected_tracking_frame_range(page)
        self._start_tracking(
            page.selected_recording_ids(),
            page.selected_aoi_ids(),
            (page.tracker_id() if hasattr(page, "tracker_id") else str(page.tracker_combo.currentData() or "")),
            (page.frame_range_mode() if hasattr(page, "frame_range_mode") else str(page.range_combo.currentData() or "FULL_VIDEO")),
            *frame_range,
            cutie_runtime_options=(
                page.cutie_runtime_options()
                if (page.tracker_id() if hasattr(page, "tracker_id") else str(page.tracker_combo.currentData() or "")) == "cutie"
                else None
            ),
            analysis_source_ids_by_recording=page.analysis_source_ids_by_recording(
                page.selected_recording_ids()
            ),
        )

    def _start_tracking(
        self,
        recording_ids: tuple[str, ...],
        aoi_ids: tuple[str, ...],
        tracker_id: str,
        range_mode: str,
        start_frame: int | None = None,
        end_frame: int | None = None,
        cutie_runtime_options: object | None = None,
        analysis_source_ids_by_recording: dict[str, str] | None = None,
    ) -> None:
        context = self.project_context.current_context
        if context is None:
            log_event(
                "aoi.mapping_rejected",
                "AOI mapping request ignored because project context is unavailable",
                level="WARNING",
                recording_count=len(recording_ids),
                aoi_count=len(aoi_ids),
            )
            (self.analysis_workspace.run_monitor_page.set_readiness_text if hasattr(self.analysis_workspace.run_monitor_page, "set_readiness_text") else self.analysis_workspace.run_monitor_page.readiness_status.setText)(
                QCoreApplication.translate("AoiDefineFlowMixin", "Open a project before starting mapping.")
            )
            return
        log_event(
            "aoi.mapping_requested",
            "AOI mapping requested from the Run monitor",
            level="INFO",
            project_id=context.project_id,
            recording_count=len(recording_ids),
            aoi_count=len(aoi_ids),
            tracker_id=tracker_id,
            range_mode=range_mode,
            start_frame=start_frame,
            end_frame=end_frame,
            analysis_source_ids_by_recording=analysis_source_ids_by_recording or {},
        )
        self.aoi_tracking_controller.start_tracking(
            context.project_id,
            recording_ids,
            aoi_ids,
            tracker_id,
            range_mode,
            start_frame,
            end_frame,
            cutie_runtime_options=cutie_runtime_options,
            analysis_source_ids_by_recording=analysis_source_ids_by_recording,
        )

    def _confirm_delete_aoi(self, aoi_id: str) -> None:
        page = self.analysis_workspace.aoi_page
        answer = QMessageBox.question(
            page,
            QCoreApplication.translate("AoiDefineFlowMixin", "Delete AOI"),
            QCoreApplication.translate("AoiDefineFlowMixin", "Delete AOI '{aoi_id}' from the library?\nExisting mapping and review artifacts are retained, but this library definition cannot be restored automatically.").format(aoi_id=aoi_id),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.aoi_controller.delete_aoi(aoi_id)

    def _begin_new_aoi(self) -> None:
        # Keep the controller boundary defensive as well as the visible page:
        # any legacy/integration caller entering frame AOI creation must use
        # the same paused frame before SAM2 is armed.
        if self.aoi_frame_controller.is_playing:
            log_event("aoi.frame_editor_auto_pause", "AOI frame editor paused before editing", level="INFO")
            self.aoi_frame_controller.pause()
        try:
            log_event("aoi.frame_editor_requested", "New frame AOI requested", level="INFO")
            self.aoi_controller.begin_new_aoi()
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _begin_aoi_group_reference(self, aoi_id: str, variant_id: str) -> None:
        try:
            self.aoi_controller.begin_group_reference(aoi_id, variant_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _begin_aoi_override(self, aoi_id: str) -> None:
        resolution = getattr(self.analysis_workspace.aoi_page.library, "_resolution", None)
        variant_id = getattr(resolution, "variant_id", None)
        if not variant_id:
            self.aoi_controller.error_occurred.emit(UserError(
                code="REFERENCE_RESOLUTION_FAILED",
                title=QCoreApplication.translate("AoiDefineFlowMixin", "No recording group reference"),
                message=QCoreApplication.translate("AoiDefineFlowMixin", "Select an AOI with a resolved recording group before creating an override."),
                retryable=False,
            ))
            return
        try:
            self.aoi_controller.begin_override(aoi_id, variant_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)

    def _open_tracking_anchor_editor(self, recording_id: str, aoi_id: str) -> None:
        """Open the paused AOI frame editor for a missing local anchor."""
        context = self.project_context.current_context
        page = self.analysis_workspace.aoi_page
        tracking_page = self.analysis_workspace.run_monitor_page
        if context is None:
            (tracking_page.set_readiness_text if hasattr(tracking_page, "set_readiness_text") else tracking_page.readiness_status.setText)(
                QCoreApplication.translate("AoiDefineFlowMixin", "Open a project before defining a mapping anchor.")
            )
            return

        self._pending_tracking_anchor = (str(recording_id), str(aoi_id))
        page.show_frame_editor()
        page.set_tracking_anchor_target(aoi_id)
        self.analysis_workspace.switch_sub_page(AnalysisPage.AOI_DEFINE)
        # AOI Define activation may load the page's previous recording. It must
        # run before the explicit anchor-recording load below, as it did when
        # activation was synchronous (otherwise the deferred activation would
        # revert to the old recording, because the page's own recording id only
        # updates when the new source finishes loading).
        self._ensure_analysis_page_coordinators().flush_pending()

        if self.aoi_frame_controller.current_recording_id != recording_id:
            self._load_aoi_recording(recording_id)
            return

        if self.aoi_frame_controller.is_playing:
            self.aoi_frame_controller.pause()
        self._begin_pending_tracking_anchor()

    def _begin_pending_tracking_anchor(self) -> None:
        """Start the local-anchor edit once the requested recording is paused."""
        pending = self._pending_tracking_anchor
        if pending is None:
            return
        recording_id, aoi_id = pending
        if self.aoi_frame_controller.current_recording_id != recording_id:
            return
        if self.aoi_frame_controller.is_playing:
            return
        if getattr(self.aoi_controller.editor_state, "value", "") != "PAUSED":
            return
        try:
            self.aoi_controller.begin_tracking_anchor(aoi_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            self._pending_tracking_anchor = None
        else:
            self._pending_tracking_anchor = None

    def _edit_aoi_scope(self, aoi_id: str, variant_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        aois = getattr(self.analysis_workspace.aoi_page.library, "_aois", ())
        aoi = next((item for item in aois if item.aoi_id == aoi_id), None)
        variant = next((item for item in getattr(aoi, "variants", ()) if item.variant_id == variant_id), None)
        if variant is None:
            return
        try:
            recordings = self.aoi_port.list_recording_choices(context.project_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        source_recording_id = str(
            getattr(variant, "canonical_recording_id", "")
            or getattr(self.aoi_frame_controller, "current_recording_id", "")
            or (variant.recording_ids[0] if variant.recording_ids else "")
        ).strip()
        try:
            analysis_sources = (
                tuple(
                    self.analysis_source_port.list_sources(
                        context.project_id,
                        source_recording_id,
                    )
                )
                if source_recording_id
                else ()
            )
        except UserError:
            analysis_sources = ()
        dialog = AoiScopeDialog(
            recordings,
            selected_ids=variant.recording_ids,
            scope_mode=variant.scope_mode,
            parent=self.analysis_workspace.aoi_page,
            analysis_sources=analysis_sources,
            selected_source_id=getattr(variant, "analysis_source_id", "original_scene"),
            color_hex=cool_tone(getattr(aoi, "color_hex", ""), default=AOI_DEFAULT),
        )
        self._aoi_scope_dialog = dialog

        def apply_scope() -> None:
            payload = dialog.payload()
            self.aoi_controller.update_variant_scope(
                aoi_id,
                variant_id,
                payload["scope_mode"],
                payload["recording_ids"],
                payload["analysis_source_id"],
            )
            new_color = payload.get("color_hex")
            if new_color and new_color != cool_tone(getattr(aoi, "color_hex", ""), default=AOI_DEFAULT):
                self.aoi_controller.update_aoi(aoi_id, color_hex=new_color)

        if dialog.exec() == dialog.DialogCode.Accepted:
            apply_scope()

    def _create_aoi_group(self, aoi_id: str) -> None:
        context = self.project_context.current_context
        if context is None:
            return
        try:
            recordings = self.aoi_port.list_recording_choices(context.project_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        aois = getattr(self.analysis_workspace.aoi_page.library, "_aois", ())
        aoi = next((item for item in aois if item.aoi_id == aoi_id), None)
        color_hex = cool_tone(getattr(aoi, "color_hex", "") if aoi else "", default=AOI_DEFAULT)
        dialog = AoiScopeDialog(recordings, parent=self.analysis_workspace.aoi_page, color_hex=color_hex)
        self._aoi_scope_dialog = dialog
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        payload = dialog.payload()
        selected_ids = payload["recording_ids"]
        canonical = (
            self.aoi_frame_controller.current_recording_id
            or (selected_ids[0] if selected_ids else (recordings[0].recording_id if recordings else ""))
        )
        self.aoi_controller.create_variant(
            aoi_id,
            payload["scope_mode"],
            selected_ids,
            canonical,
        )
        new_color = payload.get("color_hex")
        if new_color and new_color != color_hex:
            self.aoi_controller.update_aoi(aoi_id, color_hex=new_color)

    def _aoi_recording_choices(self, project_id: str) -> tuple | None:
        try:
            return tuple(self.aoi_port.list_recording_choices(project_id))
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return None

    def _open_aoi_save_dialog(self) -> None:
        """Collect AOI metadata for the current SAM candidate, then save it."""
        context = self.project_context.current_context
        if context is None:
            return
        recordings = self._aoi_recording_choices(context.project_id)
        if recordings is None:
            return
        page = self.analysis_workspace.aoi_page
        dialog = AoiSaveDialog(
            recordings, page._page6_current_recording_id, page, used_colors=page.used_aoi_colors()
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_aoi_candidate(dialog.payload())

    def _open_semantic_aoi_editor(self) -> None:
        """Open the YOLO semantic AOI editor for the current recording."""
        context = self.project_context.current_context
        if context is None:
            return
        recordings = self._aoi_recording_choices(context.project_id)
        if recordings is None:
            return
        if self.aoi_frame_controller.is_playing:
            self.aoi_frame_controller.pause()
        page = self.analysis_workspace.aoi_page
        if page.samEditing:
            self.aoi_controller.discard_aoi_edit()
        editor = self.__dict__.get("_semantic_aoi_editor")
        if editor is None:
            editor = SemanticAoiEditor(page)
            editor.save_requested.connect(self.aoi_controller.save_semantic_aoi)
            self._semantic_aoi_editor = editor
        recording_id = page._page6_current_recording_id
        source_id = page.analysis_source_id_for_recording(recording_id)
        editor.set_recordings(recordings, recording_id)
        editor.set_context(
            {
                "project_id": context.project_id,
                "current_recording_id": recording_id,
                "analysis_source_id": source_id,
                "analysis_source_kind": (
                    "synced_external" if str(source_id).startswith("sync:") else "original_scene"
                ),
                "analysis_source_display": str(source_id),
            }
        )
        editor.begin_create(page.used_aoi_colors())
        editor.open()

    def _update_aoi_candidate_mask(self, candidate) -> None:
        """Render the SAM candidate RLE for the QML frame item."""
        page = self.analysis_workspace.aoi_page
        mask_rle = getattr(candidate, "mask_rle", None)
        width = int(getattr(candidate, "mask_width", 0) or 0)
        height = int(getattr(candidate, "mask_height", 0) or 0)
        if not mask_rle or width <= 0 or height <= 0:
            page.set_candidate_mask_image(None)
            return
        try:
            mask = decode_rle_mask(mask_rle, width, height)
        except ValueError as error:
            log_event(
                "aoi.candidate_mask_decode_failed",
                "SAM candidate mask could not be decoded",
                level="WARNING",
                error=str(error),
            )
            page.set_candidate_mask_image(None)
            return
        pixels = np.zeros((height, width, 4), dtype=np.uint8)
        pixels[mask > 0] = (235, 99, 37, 96)  # BGRA, primary blue at about 38 %
        image = QImage(pixels.data, width, height, width * 4, QImage.Format.Format_ARGB32)
        page.set_candidate_mask_image(image.copy())

    @staticmethod
    def _render_mapping_mask_image(masks) -> QImage | None:
        """Composite one frame's persisted AOI masks for the QML frame item."""
        canvas = None
        width = height = 0
        for mask_view in masks:
            mask_width = int(getattr(mask_view, "mask_width", 0) or 0)
            mask_height = int(getattr(mask_view, "mask_height", 0) or 0)
            if canvas is None and mask_width > 0 and mask_height > 0:
                width, height = mask_width, mask_height
                canvas = np.zeros((height, width, 4), dtype=np.uint8)
            if canvas is None or (mask_width, mask_height) != (width, height):
                continue
            try:
                mask = decode_rle_mask(mask_view.mask_rle, width, height)
            except ValueError:
                continue
            color = QColor(cool_tone(getattr(mask_view, "color_hex", ""), default=AOI_DEFAULT))
            canvas[mask > 0] = (color.blue(), color.green(), color.red(), 96)  # BGRA
        if canvas is None:
            return None
        return QImage(canvas.data, width, height, width * 4, QImage.Format.Format_ARGB32).copy()

    def _save_aoi_candidate(self, payload) -> None:
        if payload:
            # The recording-card selector is the source of truth for the
            # paused frame.  Pass its immutable source pin into the AOI port;
            # the widget never opens a manifest or derives this ID itself.
            payload = dict(payload)
            page = self.analysis_workspace.aoi_page
            source_for_recording = getattr(page, "analysis_source_id_for_recording", None)
            if callable(source_for_recording):
                payload.setdefault(
                    "analysis_source_id",
                    source_for_recording(getattr(page, "_page6_current_recording_id", None)),
                )
            self.aoi_controller.save_aoi_edit(**payload)

    def _on_aoi_frame_ready(self, presentation) -> None:
        self._last_aoi_frame_presentation = presentation
        # Event Detection and the primary Review route use their own visible
        # presentation surfaces.  Do not push every decoded frame through the
        # hidden AOI Define canvas or image-context conversion.  Review still
        # receives the shared presentation through its dedicated connection;
        # this callback is only the AOI Define bridge.
        if not (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_DEFINE
        ):
            return
        page = self.analysis_workspace.aoi_page
        page.set_frame_presentation(presentation)
        if self._recording_load_perf.enabled:
            self._record_recording_frame_milestone(
                "aoi_define",
                self.aoi_frame_controller.source,
                presentation,
                presented=True,
            )
        self._sync_aoi_frame_context(presentation)

    def _sync_aoi_frame_context(self, presentation) -> None:
        """Give the AOI controller the frame the Define page is showing."""
        # The decoder resolves the persisted source descriptor before the
        # first frame.  Mirror that immutable pin into AOI Controller without
        # reloading anchors on every frame; source selection itself already
        # triggered the filtered recording-state reload.
        source = self.aoi_frame_controller.source
        if source is not None:
            self.aoi_controller.set_analysis_source(
                getattr(source, "analysis_source_id", "original_scene"),
                reload_recording_state=False,
            )
        frame = presentation.frame
        if (
            frame.width_px <= 0
            or frame.height_px <= 0
            or frame.bytes_per_line < frame.width_px * 4
            or frame.bytes_per_line % 4 != 0
            or len(frame.bgra_bytes) < frame.height_px * frame.bytes_per_line
        ):
            return
        self.aoi_controller.set_frame_context(
            frame_idx=frame.frame_index,
            frame_time_us=presentation.frame_time_us,
            image_rgb=None,
            paused=not self.aoi_frame_controller.is_playing,
            frame_generation=frame.generation,
            decoded_frame=frame,
        )
        self._begin_pending_tracking_anchor()

    def _record_aoi_frame_decoded(self, presentation) -> None:
        """Record decode completion for the currently visible shared-player page."""
        page_name = self._active_aoi_playback_page_name()
        if page_name is not None:
            self._record_recording_frame_milestone(
                page_name,
                self.aoi_frame_controller.source,
                presentation,
                presented=False,
            )

    def _active_aoi_playback_page_name(self) -> str | None:
        if self.router.current_route is PrimaryRoute.ANALYSIS:
            return {
                AnalysisPage.EVENTS: "event",
                AnalysisPage.AOI_DEFINE: "aoi_define",
                AnalysisPage.AOI_REVIEW: "aoi_review",
            }.get(self.analysis_workspace.stack.currentIndex())
        return None

    def _on_aoi_mapping_completed(self, result: object) -> None:
        """Propagate completed mapping runs to Review and Epoch pages."""
        self.__dict__.get("_published_review_target_cache", {}).clear()
        aoi_page = self.analysis_workspace.aoi_page
        review_page = self.analysis_workspace.aoi_review_page
        aoi_page.set_fixation_attribution_result(result)

        run_id = str(getattr(result, "run_id", "") or "").strip()
        recording_id = str(
            getattr(result, "recording_id", "")
            or ""
        ).strip()
        source_id = str(
            getattr(result, "analysis_source_id", "")
            or aoi_page.analysis_source_id_for_recording(recording_id)
            or "original_scene"
        ).strip() or "original_scene"

        if recording_id and run_id:
            context = self.project_context.current_context
            if context is not None:
                try:
                    self.engine.ensure_original_mapping_version(
                        context.project_id,
                        recording_id,
                        run_id,
                        source="legacy_mapping",
                        analysis_source_id=source_id,
                    )
                except Exception:
                    pass
            existing_runs = aoi_page.mapping_runs_for_recording(recording_id)
            combined_runs = (*[r for r in existing_runs if r != run_id], run_id)
            aoi_page.set_mapping_runs(recording_id, combined_runs)
            review_page.set_mapping_runs(recording_id, combined_runs)
            if hasattr(review_page, "set_mapped_source_ids_by_recording"):
                # A finished run makes its source reviewable straight away.
                mapped = dict(getattr(review_page, "_mapped_source_ids_by_recording", {}))
                mapped[recording_id] = frozenset(
                    set(mapped.get(recording_id, ())) | {source_id}
                )
                review_page.set_mapped_source_ids_by_recording(mapped)
            if hasattr(review_page, "_selected_source_by_recording"):
                review_page._selected_source_by_recording[recording_id] = source_id
            if hasattr(self.epoch_labeling_controller, "set_mapping_run_ids"):
                self.epoch_labeling_controller.set_mapping_run_ids(combined_runs)
            for page_name in ("epoch_labeling_page", "gps_epoch_page", "epoch_review_page"):
                page = getattr(self.analysis_workspace, page_name, None)
                marker = getattr(page, "mark_recording_mapped", None)
                if callable(marker):
                    marker(recording_id)
        refresh_overview = getattr(self, "_refresh_overview", None)
        if callable(refresh_overview):
            refresh_overview()

        self._review_mapping_refresh_generation += 1
        self._review_mapping_refresh_task_id = None
        self._refresh_aoi_review_mapping_availability()
