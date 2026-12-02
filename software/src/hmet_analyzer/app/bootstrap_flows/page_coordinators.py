"""Per-page coordinators for Analysis sub-page activation.

Each coordinator owns the load/teardown behaviour of one Analysis sub-page.
``AnalysisPageCoordinators.dispatch`` runs them on every sub-page switch.
Coordinators operate on the ApplicationBootstrap instance (``host``) and use
its attributes; bodies are moved verbatim from the former
``AnalysisNavigationMixin._on_analysis_sub_page_changed`` handler.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer

from hmet_analyzer.app.controllers.aoi_mapping_dispatch import dispatch_page6_aoi_mapping
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage


class PageCoordinator:
    """Activation/deactivation hooks for one Analysis sub-page.

    ``on_deactivate`` is called on EVERY sub-page switch for every coordinator
    whose page is not the target (not only the previously visible page). This
    mirrors the existing behaviour. ``on_activate`` is called for the target
    page only.
    """

    page: AnalysisPage

    def __init__(self, host: Any) -> None:
        self._host = host

    def wire(self, workspace: Any) -> None:
        """Connect this page's signals.

        Called once from ``AnalysisWiringMixin._setup_analysis_flow`` at the
        exact position the connections used to occupy inline. Qt invokes slots
        connected to the same signal in connection order, so the wire calls
        must keep their original sequence.
        """

    def on_activate(self) -> None:
        """Run when this page becomes the target of a sub-page switch."""

    def on_deactivate(self) -> None:
        """Run on every sub-page switch where this page is not the target."""


def _activate_aoi_surface(
    host: Any,
    *,
    page: Any,
    load_recording: Any,
    measurement_name: str,
) -> None:
    """Shared AOI Define/Review activation (SAM preload, catalog, frame replay)."""
    # Warm the shared SAM2 runtime as soon as an AOI surface becomes
    # visible so the first prompt click no longer pays the model
    # build — but behind the project-open task storm: building the
    # model is several seconds of GIL-heavy work that visibly froze
    # page switches when it ran concurrently with the open burst.
    host._schedule_sam_preload()
    context = host.project_context.current_context
    # The page's own recording is the catalog query identity; the
    # shared player and global context are only first-initialization
    # fallbacks for a page that has not selected a recording yet.
    recording_id = (
        str(getattr(page, "_page6_current_recording_id", "") or "").strip()
        or host.aoi_frame_controller.current_recording_id
        or (context.recording_id if context else None)
    )
    if context is not None and recording_id:
        # Refresh the completed event-run catalog for the page's
        # current recording off the GUI thread.  The identified
        # result is cached per recording and applied only while it is
        # still the visible one; the page keeps the operator's
        # selection and a repeat call shares an in-flight request.
        host.analysis_controller.load_aoi_event_runs(
            context.project_id,
            str(recording_id),
        )
        expected_source_id = page.analysis_source_id_for_recording(recording_id)
        if (
            host.aoi_frame_controller.current_recording_id != recording_id
            or host.aoi_frame_controller.current_source_id != expected_source_id
        ):
            load_recording(recording_id)
        host._begin_recording_load_measurement(
            measurement_name,
            context.project_id,
            recording_id,
            source_id=expected_source_id,
        )
    # Emit only the scoped player snapshot.  Replaying source_loaded
    # or frame_ready here would restart source/version overlay reads.
    host.aoi_frame_controller.replay_current_snapshot()


class EpochCoordinator(PageCoordinator):
    """Epoch labeling page (AnalysisPage.EPOCH)."""

    page = AnalysisPage.EPOCH

    def on_activate(self) -> None:
        host = self._host
        if host._refresh_epoch_revision_after_gps_save():
            return
        context = host.project_context.current_context
        target_recording_id = str(
            getattr(host.analysis_workspace, "_selected_recording_id", "")
            or host.aoi_frame_controller.current_recording_id
            or getattr(context, "recording_id", "")
            or host.epoch_labeling_controller.current_recording_id
            or ""
        ).strip()
        epoch_page = host.analysis_workspace.epoch_labeling_page
        if target_recording_id:
            if hasattr(epoch_page, "select_recording"):
                epoch_page.select_recording(target_recording_id)
            current_epoch_rec = str(host.epoch_labeling_controller.current_recording_id or "").strip()
            if current_epoch_rec != target_recording_id or host.epoch_labeling_controller.source is None:
                host._load_epoch_recording(target_recording_id)
                return
        if context is not None and target_recording_id:
            host.analysis_controller.load_aoi_event_runs(context.project_id, target_recording_id)
        source = host.epoch_labeling_controller.source
        if source is not None:
            # ReviewController shares one async event-load generation
            # across callers. Re-request on activation so an Epoch load
            # superseded while the page was hidden cannot leave its ruler
            # blank after the source is already resolved.
            host._load_epoch_timeline_events(
                host.epoch_labeling_controller.selected_event_run_id,
                str(getattr(source, "recording_id", "") or ""),
            )
            source_id = str(
                getattr(source, "analysis_source_id", "original_scene") or "original_scene"
            ).strip()
            if str(getattr(source, "kind", "") or "") == "synced_external" or source_id.startswith("sync:"):
                host._load_analysis_source_overlay(context.project_id, target_recording_id, source_id=source_id)
            aois = getattr(host.analysis_workspace.aoi_page, "_aois", ())
            if aois:
                epoch_page.set_timeline_aois(aois)
            run_id, version_id = host._published_review_target(target_recording_id)
            if run_id:
                host.review_controller.load_review_fixations(
                    context.project_id,
                    target_recording_id,
                    run_id,
                    version_id=version_id,
                )

    def on_deactivate(self) -> None:
        self._host.epoch_labeling_controller.deactivate()

    def wire(self, workspace: Any) -> None:
        """Connect the Label Epoch page and its controller signals."""
        host = self._host
        epoch_page = workspace.epoch_labeling_page
        epoch_ctrl = host.epoch_labeling_controller
        # Epoch Labeling has independent frame playback and immutable saves.
        epoch_page.event_source_selected.connect(host._on_epoch_menu_event_source_selected)
        epoch_ctrl.recordings_loaded.connect(epoch_page.set_recordings)
        epoch_ctrl.source_loaded.connect(epoch_page.set_source)
        epoch_ctrl.frame_timeline_loaded.connect(epoch_page.set_frame_timeline)
        epoch_ctrl.source_loaded.connect(host._on_epoch_source_loaded)
        epoch_ctrl.initial_load_finished.connect(host._on_project_epoch_initial_ready)
        epoch_ctrl.source_loaded.connect(
            lambda source: host._record_recording_source_resolved("epoch", source)
        )
        epoch_ctrl.annotation_context_ready_changed.connect(
            epoch_page.set_annotation_context_ready
        )
        epoch_ctrl.labels_loaded.connect(epoch_page.set_labels)
        epoch_ctrl.revision_loaded.connect(epoch_page.set_revision)
        epoch_ctrl.design_loaded.connect(epoch_page.set_experiment_design)
        epoch_ctrl.section_revision_loaded.connect(epoch_page.set_section_revision)
        epoch_ctrl.export_result_loaded.connect(epoch_page.set_export_result)
        if host._recording_load_perf.enabled:
            epoch_ctrl.frame_ready.connect(
                lambda presentation: host._record_recording_frame_milestone(
                    "epoch", epoch_ctrl.source, presentation, presented=False
                )
            )
        epoch_ctrl.frame_ready.connect(epoch_page.set_presentation)
        if host._recording_load_perf.enabled:
            epoch_ctrl.frame_ready.connect(
                lambda presentation: host._record_recording_frame_milestone(
                    "epoch", epoch_ctrl.source, presentation, presented=True
                )
            )
        epoch_ctrl.frame_ready.connect(host._load_epoch_mapping_frame_data)
        epoch_ctrl.playback_state_changed.connect(epoch_page.set_playback_state)
        epoch_ctrl.playback_state_changed.connect(
            lambda state: host._finish_load_on_playback_error(
                "epoch",
                getattr(epoch_ctrl, "_project_id", None),
                epoch_ctrl.current_recording_id,
                state,
            )
        )
        epoch_ctrl.save_state_changed.connect(epoch_page.set_save_state)
        epoch_ctrl.import_capability_loaded.connect(epoch_page.set_import_capability)
        epoch_ctrl.event_runs_loaded.connect(epoch_page.set_event_runs)
        epoch_ctrl.event_runs_loaded.connect(host._apply_epoch_menu_event_preference)
        epoch_ctrl.settings_loaded.connect(epoch_page.set_settings)
        epoch_ctrl.settings_loaded.connect(host._on_epoch_settings_loaded)
        epoch_ctrl.overlay_window_loaded.connect(epoch_page.set_overlay_window)
        epoch_ctrl.error_occurred.connect(epoch_page.set_error)
        epoch_page.recording_selected.connect(host._load_epoch_recording)
        epoch_page.play_requested.connect(epoch_ctrl.play)
        epoch_page.pause_requested.connect(epoch_ctrl.pause)
        epoch_page.seek_frame_requested.connect(epoch_ctrl.seek_frame)
        epoch_page.seek_and_play_requested.connect(epoch_ctrl.seek_and_play)
        epoch_page.step_frames_requested.connect(epoch_ctrl.step_frames)
        epoch_page.design_edit_requested.connect(epoch_ctrl.edit_experiment_design)
        epoch_ctrl.design_edit_finished.connect(epoch_page.finish_design_edit)
        epoch_page.save_section_requested.connect(epoch_ctrl.save_condition_section)
        epoch_page.delete_section_requested.connect(epoch_ctrl.delete_condition_section)
        epoch_page.finalize_sections_requested.connect(epoch_ctrl.finalize_condition_sections)
        epoch_page.reopen_sections_requested.connect(epoch_ctrl.reopen_condition_sections)
        epoch_page.export_sections_requested.connect(epoch_ctrl.export_current_sections)
        epoch_page.event_run_selected.connect(epoch_ctrl.choose_event_run)
        epoch_page.event_run_selected.connect(host._load_epoch_timeline_events)
        epoch_page.overlay_options_changed.connect(
            lambda settings: epoch_ctrl.set_overlay_options(settings, persist=True)
        )
        epoch_page.mapping_overlay_options_changed.connect(
            epoch_ctrl.set_mapping_overlay_options
        )
        epoch_page.mapping_overlay_options_changed.connect(
            lambda _show_mask, _show_semantic: host._load_epoch_mapping_frame_data()
        )
        epoch_page.playback_rate_changed.connect(epoch_ctrl.set_speed)
        epoch_page.page_deactivated.connect(epoch_ctrl.deactivate)
        # Marker-driven segmentation: the page dialog acts only through the
        # controller's marker port; state returns via controller signals.
        epoch_ctrl._batch_controller = host.recording_batch_controller
        epoch_page.bind_marker_controller(epoch_ctrl)
        epoch_page.marker_dialog_requested.connect(host._open_epoch_marker_dialog)
        epoch_page.set_mask_renderer(host._render_mapping_mask_image)


class GpsEpochCoordinator(PageCoordinator):
    """GPS Epoch page (AnalysisPage.GPS_EPOCH)."""

    page = AnalysisPage.GPS_EPOCH

    def on_activate(self) -> None:
        # GPS Epoch resolves its recording context on entry; the page's
        # showEvent request and this hook converge in the same idempotent
        # loader.
        self._host._load_gps_epoch_recording()

    def on_deactivate(self) -> None:
        self._host.gps_epoch_controller.deactivate()

    def wire(self, workspace: Any) -> None:
        """Connect the GPS Epoch page and its controller signals."""
        host = self._host
        epoch_page = workspace.epoch_labeling_page
        epoch_ctrl = host.epoch_labeling_controller
        # GPS Epoch page: same controller contract, isolated playback context.
        # Presentation layers arrive with milestones M2a-M4; the wiring below
        # already mirrors the Label Epoch signal surface so later milestones
        # only extend the page itself.
        gps_page = workspace.gps_epoch_page
        gps_ctrl = host.gps_epoch_controller
        gps_ctrl.source_loaded.connect(gps_page.set_source)
        gps_ctrl.source_loaded.connect(host._on_gps_epoch_source_loaded)
        gps_ctrl.settings_loaded.connect(host._load_gps_timeline_events)
        gps_ctrl.settings_loaded.connect(host._sync_gps_event_run_context)
        gps_ctrl.event_runs_loaded.connect(
            lambda runs: host._apply_epoch_menu_event_preference(runs, gps=True)
        )
        gps_ctrl.frame_timeline_loaded.connect(gps_page.set_frame_timeline)
        gps_ctrl.annotation_context_ready_changed.connect(
            gps_page.set_annotation_context_ready
        )
        gps_ctrl.design_loaded.connect(gps_page.set_experiment_design)
        gps_ctrl.section_revision_loaded.connect(gps_page.set_section_revision)
        gps_ctrl.frame_ready.connect(gps_page.set_presentation)
        gps_ctrl.playback_state_changed.connect(gps_page.set_playback_state)
        gps_ctrl.save_state_changed.connect(gps_page.set_save_state)
        gps_ctrl.save_state_changed.connect(host._mark_epoch_revision_after_gps_save)
        gps_ctrl.error_occurred.connect(gps_page.set_error)
        # GPS Epoch is unconditionally enterable; drawing tools remain locked until
        # at least one Factor & Level exists. Both Epoch pages inherit the same
        # project-wide Factor/Level design bidirectionally.
        epoch_page.set_gps_entry_available(True)
        epoch_ctrl.design_loaded.connect(
            gps_ctrl.sync_external_design
            if hasattr(gps_ctrl, "sync_external_design")
            else gps_page.set_experiment_design
        )
        gps_ctrl.design_loaded.connect(
            epoch_ctrl.sync_external_design
            if hasattr(epoch_ctrl, "sync_external_design")
            else epoch_page.set_experiment_design
        )
        gps_page.design_edit_requested.connect(gps_ctrl.edit_experiment_design)
        gps_ctrl.design_edit_finished.connect(gps_page.finish_design_edit)
        # Removing a factor or level that saved work uses: the page asks first.
        epoch_ctrl.design_removal_confirm_requested.connect(epoch_page.ask_design_removal)
        gps_ctrl.design_removal_confirm_requested.connect(gps_page.ask_design_removal)

        def _on_design_items_released(project_id: str) -> None:
            # A confirmed removal deleted epochs, unbound GPS zones or dropped
            # marker rules: both controllers and the zone list re-read them.
            for controller in (epoch_ctrl, gps_ctrl):
                controller.refresh_section_revision()
            host._load_gps_geofence_set(project_id, "")

        epoch_ctrl.design_items_released.connect(_on_design_items_released)
        gps_ctrl.design_items_released.connect(_on_design_items_released)
        gps_ctrl.recordings_loaded.connect(gps_page.set_recordings)
        gps_page.recording_context_requested.connect(host._load_gps_epoch_recording)
        gps_page.recording_selected.connect(host._load_gps_epoch_recording)
        gps_page.analysis_source_changed.connect(host._set_analysis_source)
        gps_page.event_source_selected.connect(
            lambda recording_id, source_id, event_run_id: host._on_epoch_menu_event_source_selected(
                recording_id, source_id, event_run_id, gps=True
            )
        )
        # Keep the rail's highlighted row aligned with the loaded context.
        gps_ctrl.source_loaded.connect(
            lambda source: gps_page.select_recording(
                str(getattr(source, "recording_id", "") or "")
            )
        )
        gps_page.play_requested.connect(gps_ctrl.play)
        gps_page.pause_requested.connect(gps_ctrl.pause)
        gps_page.seek_frame_requested.connect(gps_ctrl.seek_frame)
        gps_page.seek_and_play_requested.connect(gps_ctrl.seek_and_play)
        gps_page.step_frames_requested.connect(gps_ctrl.step_frames)
        gps_page.playback_rate_changed.connect(gps_ctrl.set_speed)
        gps_page.save_section_requested.connect(gps_ctrl.save_condition_section)
        gps_page.delete_section_requested.connect(gps_ctrl.delete_condition_section)
        gps_page.finalize_sections_requested.connect(gps_ctrl.finalize_condition_sections)
        gps_page.reopen_sections_requested.connect(gps_ctrl.reopen_condition_sections)
        gps_page.statistics_navigation_requested.connect(host._navigate_to_statistics_from_epoch)
        gps_page.page_deactivated.connect(gps_ctrl.deactivate)
        # In/Out capture follows the controller (an in-flight seek/step
        # target, otherwise the presented frame), not a possibly stale paint.
        gps_page.set_frame_index_provider(lambda: gps_ctrl.capture_frame_index)
        # Warn on the GPS card when both Epoch pages show the same recording
        # through different analysis sources (their sections are separate).
        gps_ctrl.source_loaded.connect(lambda _source: host._sync_gps_peer_source_notice())
        epoch_ctrl.source_loaded.connect(lambda _source: host._sync_gps_peer_source_notice())

        def _gps_basemap_root_provider() -> str:
            return getattr(host.app_preferences.general, "gps_basemap_root", "")

        gps_page.set_basemap_root_provider(_gps_basemap_root_provider)
        if hasattr(gps_page, "geofence_set_save_requested"):
            gps_page.geofence_set_save_requested.connect(host._save_gps_geofence_set)
        if hasattr(gps_page, "geofence_preview_requested"):
            gps_page.geofence_preview_requested.connect(host._preview_gps_geofence_epochs)
        if hasattr(gps_page, "geofence_compute_requested"):
            gps_page.geofence_compute_requested.connect(host._commit_gps_geofence_epochs)


class EpochReviewCoordinator(PageCoordinator):
    """Epoch review page (AnalysisPage.EPOCH_REVIEW)."""

    page = AnalysisPage.EPOCH_REVIEW

    def on_activate(self) -> None:
        self._host._load_epoch_review_recording()

    def on_deactivate(self) -> None:
        pass

    def wire(self, workspace: Any) -> None:
        """Connect the Epoch Review page to the shared GPS Epoch controller and bridge."""
        host = self._host
        review_page = getattr(workspace, "epoch_review_page", None)
        if review_page is None:
            return
        gps_ctrl = host.gps_epoch_controller
        gps_ctrl.source_loaded.connect(review_page.set_source)
        gps_ctrl.source_loaded.connect(
            lambda source: review_page.select_recording(
                str(getattr(source, "recording_id", "") or "")
            )
        )
        gps_ctrl.frame_timeline_loaded.connect(review_page.set_frame_timeline)
        gps_ctrl.annotation_context_ready_changed.connect(
            review_page.set_annotation_context_ready
        )
        gps_ctrl.design_loaded.connect(review_page.set_experiment_design)
        gps_ctrl.section_revision_loaded.connect(review_page.set_section_revision)
        gps_ctrl.export_result_loaded.connect(review_page.set_export_result)
        gps_ctrl.frame_ready.connect(review_page.set_presentation)
        gps_ctrl.playback_state_changed.connect(review_page.set_playback_state)
        gps_ctrl.save_state_changed.connect(review_page.set_save_state)
        gps_ctrl.error_occurred.connect(review_page.set_error)
        gps_ctrl.recordings_loaded.connect(review_page.set_recordings)

        review_page.recording_context_requested.connect(host._load_epoch_review_recording)
        review_page.recording_selected.connect(host._load_epoch_review_recording)
        review_page.analysis_source_changed.connect(host._set_analysis_source)
        review_page.event_source_selected.connect(
            lambda recording_id, source_id, event_run_id: host._on_epoch_menu_event_source_selected(
                recording_id, source_id, event_run_id, gps=True
            )
        )
        review_page.play_requested.connect(gps_ctrl.play)
        review_page.pause_requested.connect(gps_ctrl.pause)
        review_page.seek_frame_requested.connect(gps_ctrl.seek_frame)
        review_page.seek_and_play_requested.connect(gps_ctrl.seek_and_play)
        review_page.step_frames_requested.connect(gps_ctrl.step_frames)
        review_page.playback_rate_changed.connect(gps_ctrl.set_speed)
        review_page.save_section_requested.connect(gps_ctrl.save_condition_section)
        review_page.delete_section_requested.connect(gps_ctrl.delete_condition_section)
        review_page.design_edit_requested.connect(gps_ctrl.edit_experiment_design)
        gps_ctrl.design_edit_finished.connect(review_page.finish_design_edit)
        gps_ctrl.design_removal_confirm_requested.connect(review_page.ask_design_removal)
        review_page.reopen_sections_requested.connect(gps_ctrl.reopen_condition_sections)
        review_page.export_sections_requested.connect(gps_ctrl.export_current_sections)
        review_page.page_deactivated.connect(gps_ctrl.deactivate)
        review_page.set_frame_index_provider(lambda: gps_ctrl.capture_frame_index)
        review_page.set_basemap_root_provider(
            lambda: getattr(host.app_preferences.general, "gps_basemap_root", "")
        )
        if hasattr(review_page, "section_review_status_requested"):
            review_page.section_review_status_requested.connect(
                host._set_epoch_section_review_status
            )
        if hasattr(review_page, "restore_gps_section_requested"):
            review_page.restore_gps_section_requested.connect(
                host._restore_gps_epoch_section
            )
        if hasattr(review_page, "publish_review_requested"):
            review_page.publish_review_requested.connect(host._publish_epoch_review)


class AoiReviewCoordinator(PageCoordinator):
    """AOI mapping review page (AnalysisPage.AOI_REVIEW)."""

    page = AnalysisPage.AOI_REVIEW

    def on_activate(self) -> None:
        host = self._host
        _activate_aoi_surface(
            host,
            page=host.analysis_workspace.aoi_review_page,
            load_recording=host._load_aoi_review_recording,
            measurement_name="aoi_review",
        )
        QTimer.singleShot(0, host._deferred_load_aoi_review)
        # This handler used to be a second sub_page_changed listener connected
        # after the activation handler, so it ran right after activation.
        # Activation is now deferred, so it is called here to keep that order.
        host._on_review_pinned_source_sub_page_changed(AnalysisPage.AOI_REVIEW)

    def on_deactivate(self) -> None:
        # Review thumbnails are opportunistic UI work.  Forget their
        # remembered request as soon as the user leaves Page7 so pausing
        # another analysis page cannot start that decoder again.
        self._host.aoi_frame_controller.request_thumbnail_frames(())

    def wire(self, workspace: Any) -> None:
        """Connect the AOI mapping review page and its controller signals."""
        host = self._host
        review_page = workspace.aoi_review_page
        aoi_ctrl = host.aoi_controller
        aoi_frame_ctrl = host.aoi_frame_controller
        # Page7 inherits the Page6 AOI workspace.  Its recording selection and
        # library actions therefore use the same controller boundary as the
        # definition page; no page-local file or DTO lookup is introduced.
        review_page.recording_selected.connect(host._load_aoi_review_recording)
        review_page.sam2_reselect_requested.connect(
            host._begin_page7_sam_reselection
        )
        review_page.sam2_cancel_requested.connect(host._cancel_page7_sam_reselection)
        review_page.sam2_undo_requested.connect(aoi_ctrl.undo_last_point)
        review_page.sam2_clear_requested.connect(aoi_ctrl.clear_points)
        review_page.save_reference_requested.connect(
            host._save_page7_review_reference
        )
        review_page.rebuild_requested.connect(host._create_page7_rebuild_draft)
        # Resolve the real fixation/object context as soon as a mapped Review
        # recording is paused.  This keeps the two primary actions usable
        # without requiring a separate hidden "编辑" bootstrap step.
        review_page.review_context_requested.connect(
            host._prepare_page7_review_context
        )
        review_page.manual_inspection_requested.connect(
            host._prepare_page7_review_context
        )
        review_page.review_object_selected.connect(
            host._select_page7_review_object
        )
        review_page.review_version_selected.connect(
            host._on_page7_review_version_selected
        )
        review_page.review_version_delete_requested.connect(
            host._delete_page7_review_version
        )
        host.review_controller.mapping_version_deleted.connect(
            host._on_page7_mapping_version_deleted
        )
        review_page.unassign_requested.connect(host._create_page7_unassign_draft)
        review_page.fixation_decision_requested.connect(
            host._create_page7_fixation_decision_draft
        )
        # Two-tier confirmation: L1 commits one fixation immediately, L2
        # publishes the reviewed head as the recording's mapping record.
        review_page.fixation_review_commit_requested.connect(
            host._commit_page7_fixation_review
        )
        review_page.review_session_summary_requested.connect(
            host._load_page7_review_session_summary
        )
        review_page.review_session_publish_requested.connect(
            host._publish_page7_review_session
        )
        # Only enable the two confirmation entries when the port really
        # provides them; otherwise the operation area keeps its explicit
        # "entry not wired" state instead of offering a dead button.
        review_port = getattr(host.review_controller, "review_port", None)
        if callable(getattr(review_port, "commit_fixation_review", None)):
            review_page.set_fixation_commit_available(True)
        if callable(getattr(review_port, "publish_review_session", None)):
            review_page.set_review_publish_available(True)
        review_page.withdraw_review_draft_requested.connect(
            host._withdraw_page7_review_draft
        )
        review_page.retry_review_draft_requested.connect(
            host._retry_page7_review_draft
        )
        review_page.execute_pending_requested.connect(host._execute_page7_pending_reviews)
        review_page.cancel_pending_requested.connect(
            host.review_controller.cancel_review_batch
        )
        review_page.play_requested.connect(aoi_frame_ctrl.play)
        review_page.pause_requested.connect(aoi_frame_ctrl.pause)
        review_page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        review_page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        review_page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)
        review_page.new_frame_aoi_requested.connect(host._begin_new_aoi)
        review_page.aoi_selected.connect(
            lambda aoi_id: aoi_ctrl.load_resolution(
                aoi_id,
                getattr(review_page, "_page6_current_recording_id", None),
                review_page.analysis_source_id_for_recording(
                    getattr(review_page, "_page6_current_recording_id", None)
                ),
            )
        )
        review_page.edit_group_requested.connect(host._begin_aoi_group_reference)
        review_page.edit_scope_requested.connect(host._edit_aoi_scope)
        review_page.create_override_requested.connect(host._begin_aoi_override)
        review_page.create_group_requested.connect(host._create_aoi_group)
        review_page.delete_aoi_requested.connect(host._confirm_delete_aoi)
        review_page.sam_cancel_requested.connect(aoi_ctrl.cancel_segmentation)


def _connect_photo_model_flow(aoi_page: Any, photo_ctrl: Any, aoi_ctrl: Any) -> None:
    """Photo-model check and training before mapping: AOI page requests go to the controller, results come back."""

    def project_id() -> str:
        return str(aoi_ctrl.active_project_id or "")

    def source_for(recording_id: str, aoi_ids: Any) -> str:
        return aoi_ctrl.mapping_source_id(
            project_id=project_id(), recording_id=recording_id, aoi_ids=tuple(aoi_ids)
        )

    def check(aoi_ids: Any) -> None:
        photo_ctrl.check_status(project_id(), tuple(aoi_ids))

    def train(assume_no_overlap: bool, aoi_ids: Any) -> None:
        recording_id = aoi_page.photo_preview_recording_id()  # empty: the controller reports it
        photo_ctrl.train(
            project_id(),
            tuple(aoi_ids),
            recording_id,
            source_for(recording_id, aoi_ids),
            assume_no_overlap=assume_no_overlap,
        )

    def rebuild_preview(revision_id: str, aoi_ids: Any) -> None:
        recording_id = aoi_page.photo_preview_recording_id()
        photo_ctrl.rebuild_preview(
            project_id(),
            tuple(aoi_ids),
            revision_id,
            recording_id,
            source_for(recording_id, aoi_ids),
        )

    def report_failure(kind: str, error: Any, status: Any) -> None:
        message = str(getattr(error, "message", error) or "")
        if kind == "status":
            aoi_page.on_photo_check_failed(message)
        else:
            aoi_page.on_photo_task_failed(kind, message, status)

    aoi_page.photo_status_requested.connect(check)
    aoi_page.photo_train_requested.connect(train)
    aoi_page.photo_preview_requested.connect(rebuild_preview)
    aoi_page.photo_confirm_requested.connect(
        lambda revision_id, ids: photo_ctrl.confirm(project_id(), tuple(ids), revision_id)
    )
    aoi_page.photo_discard_requested.connect(
        lambda revision_id, ids: photo_ctrl.discard(project_id(), tuple(ids), revision_id)
    )
    aoi_page.photo_cancel_requested.connect(photo_ctrl.cancel)
    photo_ctrl.status_ready.connect(aoi_page.on_photo_status)
    photo_ctrl.operation_failed.connect(report_failure)
    photo_ctrl.operation_finished.connect(aoi_page.on_photo_task_finished)
    photo_ctrl.operation_cancelled.connect(aoi_page.on_photo_task_cancelled)
    photo_ctrl.progress_changed.connect(aoi_page.on_photo_progress)


class AoiDefineCoordinator(PageCoordinator):
    """AOI definition page (AnalysisPage.AOI_DEFINE)."""

    page = AnalysisPage.AOI_DEFINE

    def on_activate(self) -> None:
        host = self._host
        _activate_aoi_surface(
            host,
            page=host.analysis_workspace.aoi_page,
            load_recording=host._load_aoi_recording,
            measurement_name="aoi_define",
        )

    def wire(self, workspace: Any) -> None:
        """Connect the AOI definition page and its controller signals."""
        host = self._host
        aoi_page = workspace.aoi_page
        aoi_ctrl = host.aoi_controller
        aoi_frame_ctrl = host.aoi_frame_controller
        aoi_page.recording_selected.connect(host._load_aoi_recording)

        def _prepare_page6_mapping_inputs() -> None:
            aoi_ctrl.prepare_weighted_fixation_mapping_v3(
                aoi_ids=aoi_page.mapping_aoi_ids(aoi_ctrl.active_recording_id or None),
                config=aoi_page.mapping_v3_settings(),
            )

        aoi_page.recording_selected.connect(
            lambda _recording_id: QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        )
        aoi_ctrl.aois_loaded.connect(
            lambda _aois: QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        )
        if aoi_ctrl.active_recording_id:
            QTimer.singleShot(0, _prepare_page6_mapping_inputs)
        aoi_page.define_tracking_anchor_requested.connect(
            host._open_tracking_anchor_editor
        )
        if hasattr(aoi_page, "review_requested"):
            aoi_page.review_requested.connect(lambda: host._open_aoi_review_page())
        if hasattr(aoi_page, "open_run_monitor_requested"):
            aoi_page.open_run_monitor_requested.connect(
                lambda: workspace.switch_sub_page(AnalysisPage.RUN_MONITOR)
            )
        else:
            aoi_page.track_full_video_btn.clicked.connect(
                lambda: workspace.switch_sub_page(AnalysisPage.RUN_MONITOR)
            )
            aoi_page.open_tracking_button.clicked.connect(
                lambda: workspace.switch_sub_page(AnalysisPage.RUN_MONITOR)
            )

        def _start_aoi_fixation_attribution() -> None:
            dispatch_page6_aoi_mapping(
                aoi_ctrl,
                aoi_page,
                batch_controller=host.recording_batch_controller,
            )

        aoi_page.matching_requested.connect(_start_aoi_fixation_attribution)
        _connect_photo_model_flow(aoi_page, host.photo_model_controller, aoi_ctrl)

        aoi_page.play_requested.connect(aoi_frame_ctrl.play)
        aoi_page.pause_requested.connect(aoi_frame_ctrl.pause)
        aoi_page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        aoi_page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        aoi_page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)

        aoi_page.new_frame_aoi_requested.connect(host._begin_new_aoi)
        aoi_page.sam_point_requested.connect(aoi_ctrl.add_positive_point)
        aoi_page.undo_point_requested.connect(aoi_ctrl.undo_last_point)
        aoi_page.clear_points_requested.connect(aoi_ctrl.clear_points)
        aoi_page.save_aoi_requested.connect(host._save_aoi_candidate)
        aoi_page.aoi_save_dialog_requested.connect(host._open_aoi_save_dialog)
        aoi_page.new_semantic_aoi_requested.connect(host._open_semantic_aoi_editor)
        aoi_ctrl.candidate_changed.connect(host._update_aoi_candidate_mask)
        aoi_page.semantic_save_requested.connect(aoi_ctrl.save_semantic_aoi)
        aoi_page.tracking_anchor_requested.connect(
            lambda aoi_id, frame_idx, mask_rle: aoi_ctrl.set_anchor(
                aoi_id,
                frame_idx,
                mask_rle,
                analysis_source_id=aoi_page.analysis_source_id_for_recording(
                    aoi_frame_ctrl.current_recording_id
                ),
            )
        )
        aoi_page.aoi_selected.connect(
            lambda aoi_id: aoi_ctrl.load_resolution(
                aoi_id,
                aoi_frame_ctrl.current_recording_id,
                aoi_page.analysis_source_id_for_recording(
                    aoi_frame_ctrl.current_recording_id
                ),
            )
        )
        aoi_ctrl.resolution_changed.connect(aoi_page.set_resolution)
        aoi_page.edit_group_requested.connect(host._begin_aoi_group_reference)
        aoi_page.edit_scope_requested.connect(host._edit_aoi_scope)
        aoi_page.create_override_requested.connect(host._begin_aoi_override)
        aoi_page.create_group_requested.connect(host._create_aoi_group)
        aoi_page.delete_aoi_requested.connect(host._confirm_delete_aoi)


class EventsCoordinator(PageCoordinator):
    """Event detection page (AnalysisPage.EVENTS)."""

    page = AnalysisPage.EVENTS

    def on_activate(self) -> None:
        host = self._host
        context = host.project_context.current_context
        page = host.analysis_workspace.event_detection_page
        recording_id = (
            getattr(page, "_visual_recording_id", None)
            or getattr(page, "_current_recording_id", None)
            or host.aoi_frame_controller.current_recording_id
            or (context.recording_id if context else None)
        )
        # Playback artifacts + native QA load here on first entry instead
        # of in the project-open burst (see ``_ensure_event_page_artifacts``).
        host._ensure_event_page_artifacts(recording_id)
        if (
            context is not None
            and recording_id
            and (
                host.aoi_frame_controller.current_recording_id != recording_id
                or host.aoi_frame_controller.current_source_id != "original_scene"
            )
        ):
            host._load_event_scene_recording(recording_id)
        else:
            source = host.aoi_frame_controller.source
            if context is not None and recording_id:
                host._begin_recording_load_measurement(
                    "event",
                    context.project_id,
                    recording_id,
                    source_id=getattr(source, "analysis_source_id", "original_scene"),
                )
            host.aoi_frame_controller.replay_current_snapshot()

    def wire(self, workspace: Any) -> None:
        """Connect the Event detection page and its controller signals."""
        host = self._host
        controller = host.analysis_controller
        workspace.event_detection_page.pipeline_requested.connect(
            host._start_pipeline
        )
        workspace.event_detection_page.save_draft_requested.connect(
            host._save_preprocessing_draft
        )
        workspace.event_detection_page.load_draft_requested.connect(
            host._load_preprocessing_draft
        )
        workspace.event_detection_page.cancel_requested.connect(controller.cancel_task)
        controller.step_states_updated.connect(workspace.update_step_states)
        controller.detectors_updated.connect(
            workspace.event_detection_page.set_detectors
        )
        controller.runs_updated.connect(workspace.event_detection_page.set_event_runs)
        controller.visual_event_runs_updated.connect(
            workspace.event_detection_page.set_visual_event_runs
        )
        controller.visual_event_runs_failed.connect(
            workspace.event_detection_page.set_visual_event_runs_failed
        )
        # AOI/Review key their event-run catalog by recording.  The
        # identity-less ``runs_updated`` stream (emitted empty on every
        # context change) must not own their selector; the identity-scoped
        # signals below deliver per-recording catalogs instead.
        controller.analysis_event_runs_updated.connect(
            host._on_analysis_event_runs_updated
        )
        controller.analysis_event_runs_failed.connect(
            host._on_analysis_event_runs_failed
        )
        # Detection/batch completions refresh each affected recording's
        # catalog through the identity-carrying visual stream; seed the AOI
        # caches from it too (a directed per-recording update, not a
        # page-global refresh).
        controller.visual_event_runs_updated.connect(
            host._on_visual_event_runs_updated_for_aoi_catalog
        )
        controller.preprocessing_config_loaded.connect(
            workspace.event_detection_page.set_config_from_draft
        )
        controller.preprocessing_config_saved.connect(
            workspace.event_detection_page.set_draft_saved
        )
        controller.event_completed.connect(
            lambda run: host._reload_event_runs(getattr(run, "event_run_id", None))
        )
        controller.event_completed.connect(
            lambda _run: host._refresh_sync_preview_sources()
        )
        controller.progress_changed.connect(workspace.event_detection_page.set_progress)
        controller.task_state_changed.connect(
            workspace.event_detection_page.set_task_state
        )
        # ``error_occurred`` also carries background errors of other pages.
        controller.detection_failed.connect(
            workspace.event_detection_page.set_detection_failed
        )
        controller.eligibility_loaded.connect(
            workspace.set_recordings
        )

        controller.group_qa_loaded.connect(
            workspace.event_detection_page.set_group_qa
        )
        controller.group_qa_loaded.connect(
            lambda _summary: host._refresh_sync_preview_sources()
        )
        controller.task_state_changed.connect(host._refresh_after_detection_task)
        page = workspace.event_detection_page
        page.run_selected.connect(controller.select_event_run)
        page.run_selected.connect(host._load_event_playback_artifacts)
        page.event_overlay_requested.connect(host._load_event_playback_artifacts)

        page.preview_requested.connect(controller.load_event_preview)
        page.qa_requested.connect(controller.load_event_qa_summary)
        page.artifact_availability_requested.connect(controller.load_event_artifact_availability)
        page.note_load_requested.connect(controller.load_run_note)
        page.note_save_requested.connect(controller.save_run_note)
        page.export_requested.connect(controller.export_event_artifacts)
        page.inspect_recording_requested.connect(controller.load_event_runs)
        page.continue_to_preview_requested.connect(
            lambda: host.analysis_workspace.switch_sub_page(AnalysisPage.SYNC)
        )
        controller.event_preview_loaded.connect(page.set_preview)
        controller.event_qa_loaded.connect(page.set_qa_summary)
        controller.artifact_availability_loaded.connect(page.set_artifact_availability)
        controller.note_loaded.connect(page.set_run_note)
        controller.note_saved.connect(page.set_run_note)
        controller.event_query_state_changed.connect(page.set_event_query_state)
        controller.event_query_failed.connect(page.set_event_query_failed)
        controller.export_completed.connect(page.set_export_completed)
        controller.export_failed.connect(page.set_export_failed)


class SyncCoordinator(PageCoordinator):
    """Sync preview page (AnalysisPage.SYNC)."""

    page = AnalysisPage.SYNC

    def on_activate(self) -> None:
        self._host._refresh_sync_preview_sources()

    def wire(self, workspace: Any) -> None:
        """Connect the Sync preview page and its controller signals."""
        host = self._host
        # Wire SYN: Video Preview & Sync Page
        sync_page = workspace.sync_preview_page
        sync_ctrl = host.sync_preview_controller

        sync_ctrl.recordings_loaded.connect(sync_page.set_recordings)
        sync_ctrl.source_loaded.connect(sync_page.set_source)
        sync_ctrl.source_loaded.connect(
            lambda source: host._record_recording_source_resolved("sync", source)
        )
        sync_ctrl.sync_pair_loaded.connect(sync_page.set_sync_pair)
        sync_ctrl.event_runs_loaded.connect(sync_page.set_event_runs)
        sync_ctrl.event_sources_loaded.connect(
            lambda recording_id, sources: sync_page.set_event_sources(
                sources, recording_id=recording_id
            )
        )
        sync_ctrl.settings_loaded.connect(sync_page.set_settings)
        sync_ctrl.playback_state_changed.connect(sync_page.set_playback_state)
        sync_ctrl.playback_state_changed.connect(
            lambda state: host._finish_load_on_playback_error(
                "sync",
                getattr(sync_ctrl, "_active_project_id", None),
                getattr(sync_ctrl, "_active_recording_id", None),
                state,
            )
        )
        if host._recording_load_perf.enabled:
            sync_ctrl.frame_ready.connect(
                lambda presentation: host._record_recording_frame_milestone(
                    "sync", getattr(sync_ctrl, "_current_source", None), presentation,
                    presented=False,
                )
            )
        sync_ctrl.frame_ready.connect(sync_page.set_presentation)
        if host._recording_load_perf.enabled:
            sync_ctrl.frame_ready.connect(
                lambda presentation: host._record_recording_frame_milestone(
                    "sync", getattr(sync_ctrl, "_current_source", None), presentation,
                    presented=True,
                )
            )
        sync_ctrl.external_playback_state_changed.connect(sync_page.set_external_playback_state)
        sync_ctrl.external_frame_ready.connect(sync_page.set_external_presentation)
        sync_ctrl.gaze_transfer_state_changed.connect(sync_page.set_gaze_transfer_state)
        sync_ctrl.external_error.connect(sync_page.set_external_error)
        sync_page.external_video_link_requested.connect(sync_ctrl.set_external_video)
        sync_ctrl.external_video_link_finished.connect(sync_page.set_external_video_link_finished)
        # The recording list shows which recordings have an external video.
        sync_ctrl.external_video_link_finished.connect(
            lambda _recording_id, ok: ok and host._refresh_sync_preview_sources(force=True)
        )

        sync_page.play_requested.connect(sync_ctrl.play)
        sync_page.pause_requested.connect(sync_ctrl.pause)
        sync_page.seek_frame_requested.connect(sync_ctrl.seek_frame)
        sync_page.step_frames_requested.connect(sync_ctrl.step_frames)
        sync_page.external_play_requested.connect(sync_ctrl.play_external)
        sync_page.external_pause_requested.connect(sync_ctrl.pause_external)
        sync_page.external_seek_frame_requested.connect(sync_ctrl.seek_external_frame)
        sync_page.external_step_frames_requested.connect(sync_ctrl.step_external_frames)
        sync_page.speed_changed.connect(sync_ctrl.set_speed)
        sync_page.event_run_selected.connect(sync_ctrl.choose_event_run)
        sync_page.event_source_selected.connect(sync_ctrl.choose_event_source)
        sync_page.settings_changed.connect(sync_ctrl.save_settings)
        sync_page.source_identity_verification_requested.connect(
            sync_ctrl.verify_active_source_identity
        )
        sync_page.source_identity_verification_cancel_requested.connect(
            sync_ctrl.cancel_source_identity_verification
        )
        sync_ctrl.source_identity_verification_started.connect(
            sync_page.set_source_identity_verification_started
        )
        sync_ctrl.source_identity_verification_progress.connect(
            sync_page.set_source_identity_verification_progress
        )
        sync_ctrl.source_identity_verification_finished.connect(
            sync_page.set_source_identity_verification_finished
        )
        sync_ctrl.source_identity_verification_error.connect(
            sync_page.set_source_identity_verification_error
        )
        sync_ctrl.source_identity_verification_cancelled.connect(
            sync_page.set_source_identity_verification_cancelled
        )
        sync_page.alignment_requested.connect(sync_ctrl.run_alignment)
        sync_page.alignment_cancel_requested.connect(sync_ctrl.cancel_alignment)
        sync_page.alignment_confirmed.connect(sync_ctrl.set_alignment_confirmed)
        sync_ctrl.alignment_confirmation_finished.connect(
            sync_page.set_alignment_confirmation_finished
        )
        sync_ctrl.alignment_confirmation_error.connect(
            sync_page.set_alignment_confirmation_error
        )
        sync_page.mapping_requested.connect(
            lambda: sync_ctrl.run_gaze_transfer(
                recording_ids=sync_page.mapping_target_ids()
            )
        )
        sync_page.mapping_cancel_requested.connect(sync_ctrl.cancel_gaze_transfer)
        sync_page.save_dataset_requested.connect(
            lambda: sync_ctrl.save_materialized_action_dataset()
        )
        sync_ctrl.action_dataset_saved.connect(
            host._on_sync_dataset_saved
        )
        sync_ctrl.action_dataset_save_error.connect(
            sync_page.set_dataset_save_error
        )
        sync_ctrl.action_dataset_save_progress.connect(
            sync_page.set_dataset_save_progress
        )
        sync_ctrl.alignment_started.connect(sync_page.set_alignment_started)
        sync_ctrl.alignment_progress.connect(sync_page.set_alignment_progress)
        sync_ctrl.alignment_finished.connect(sync_page.set_alignment_finished)
        sync_ctrl.alignment_batch_finished.connect(sync_page.set_alignment_batch_finished)
        sync_ctrl.alignment_error.connect(sync_page.set_alignment_error)
        sync_ctrl.alignment_cancelled.connect(sync_page.set_alignment_cancelled)
        sync_ctrl.gaze_transfer_started.connect(sync_page.set_mapping_started)
        sync_ctrl.gaze_transfer_progress.connect(sync_page.set_mapping_progress)
        sync_ctrl.gaze_transfer_finished.connect(sync_page.set_mapping_finished)
        sync_ctrl.gaze_transfer_error.connect(sync_page.set_mapping_error)
        sync_ctrl.gaze_transfer_cancelled.connect(sync_page.set_mapping_cancelled)
        sync_page.subject_selected.connect(host._load_sync_recording)
        refresh_signal = getattr(sync_page, "refresh_subjects_requested", None)
        if refresh_signal is not None:
            refresh_signal.connect(
                lambda: host.project_context.current_context and sync_ctrl.load_project_recordings(
                    host.project_context.current_context.project_id,
                    host.project_context.current_context.recording_id,
                )
            )
        else:
            sync_page.refresh_subjects_btn.clicked.connect(
                lambda: host.project_context.current_context and sync_ctrl.load_project_recordings(
                    host.project_context.current_context.project_id,
                    host.project_context.current_context.recording_id,
                )
            )


class RunMonitorCoordinator(PageCoordinator):
    """Run monitor page (AnalysisPage.RUN_MONITOR)."""

    page = AnalysisPage.RUN_MONITOR

    def on_activate(self) -> None:
        host = self._host
        page = host.analysis_workspace.run_monitor_page
        if not page.selected_recording_ids() or not page.selected_aoi_ids():
            return
        frame_range = host._selected_tracking_frame_range(page)
        source_selector = getattr(page, "analysis_source_ids_by_recording", None)
        from hmet_analyzer.app.qml.page_host import QmlPageHost

        if callable(source_selector):
            host._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                page.tracker_id() if isinstance(page, QmlPageHost) else str(page.tracker_combo.currentData() or "cutie"),
                page.frame_range_mode() if isinstance(page, QmlPageHost) else str(page.range_combo.currentData() or "FULL_VIDEO"),
                *frame_range,
                analysis_source_ids_by_recording=source_selector(
                    page.selected_recording_ids()
                ),
            )
        else:
            # Keep the legacy AOI Tracking page contract intact for older
            # integrations; only the real Run Monitor exposes source pins.
            host._load_tracking_preflight(
                page.selected_recording_ids(),
                page.selected_aoi_ids(),
                page.tracker_id() if isinstance(page, QmlPageHost) else str(page.tracker_combo.currentData() or "cutie"),
                page.frame_range_mode() if isinstance(page, QmlPageHost) else str(page.range_combo.currentData() or "FULL_VIDEO"),
            )

    def wire(self, workspace: Any) -> None:
        """Connect the Run Monitor page and its AOI tracking controller signals."""
        host = self._host
        run_page = workspace.run_monitor_page
        tracking_ctrl = host.aoi_tracking_controller
        tracking_ctrl.capabilities_loaded.connect(run_page.set_tracker_capabilities)
        tracking_ctrl.tracking_started.connect(run_page.set_tracking_started)
        tracking_ctrl.progress_changed.connect(run_page.set_tracking_progress)
        tracking_ctrl.batch_finished.connect(run_page.set_tracking_finished)
        tracking_ctrl.batch_finished.connect(host._on_mapping_batch_finished)
        tracking_ctrl.tracking_cancelled.connect(run_page.set_tracking_cancelled)
        tracking_ctrl.preflight_loaded.connect(run_page.set_preflight_result)
        tracking_ctrl.error_occurred.connect(run_page.set_tracking_error)
        run_page.preflight_requested.connect(host._run_monitor_preflight)
        run_page.scope_changed.connect(host._run_monitor_preflight)
        run_page.start_requested.connect(host._start_tracking_from_run_monitor)
        run_page.aoi_definition_requested.connect(
            host._open_aoi_definition_from_run_monitor
        )
        run_page.review_requested.connect(host._open_mapping_review)
        run_page.cancel_requested.connect(host.task_runner.cancel)
        run_page.mapping_cancel_requested.connect(tracking_ctrl.cancel_tracking)
        tracking_ctrl.load_capabilities()


class AnalysisPageCoordinators:
    """Holds one coordinator per Analysis sub-page and dispatches switches.

    Registration order is significant. The first three entries (Epoch,
    GpsEpoch, AoiReview) define the deactivation call order, which must match
    the original handler's phase A: epoch, gps epoch, then AOI review
    thumbnail reset. The remaining coordinators have no-op deactivation.
    """

    def __init__(self, host: Any) -> None:
        self._host = host
        self._coordinators: tuple[PageCoordinator, ...] = (
            EpochCoordinator(host),
            GpsEpochCoordinator(host),
            AoiReviewCoordinator(host),
            EventsCoordinator(host),
            AoiDefineCoordinator(host),
            SyncCoordinator(host),
            RunMonitorCoordinator(host),
            EpochReviewCoordinator(host),
        )
        self._by_page: dict[AnalysisPage, PageCoordinator] = {
            coordinator.page: coordinator for coordinator in self._coordinators
        }
        # Latest requested activation as (index, generation). Every dispatch
        # bumps the generation, so a timer scheduled for an older switch finds
        # a stale generation and does nothing.
        self._generation = 0
        self._pending: tuple[int, int] | None = None

    def coordinator(self, page: AnalysisPage) -> PageCoordinator:
        """Return the coordinator registered for ``page``."""
        return self._by_page[page]

    def dispatch(self, index: int, *, deferred: bool = True) -> None:
        """Deactivate every non-target page, then activate the target page.

        Deactivation always runs synchronously, in registration order. By
        default activation is deferred by one event-loop turn so Qt paints the
        newly shown page before its load work starts ("paint first, then
        activate"). A switch that happens before the timer fires supersedes
        the pending activation, and a page that is no longer the current one
        is skipped. Pass ``deferred=False`` for the synchronous path used by
        tests and tools.
        """
        for coordinator in self._coordinators:
            if coordinator.page != index:
                coordinator.on_deactivate()
        self._generation += 1
        generation = self._generation
        if not deferred:
            self._pending = None
            self._activate(index)
            return
        self._pending = (index, generation)
        QTimer.singleShot(0, lambda: self._run_pending(generation))

    def flush_pending(self) -> None:
        """Run a pending activation now instead of waiting for the timer.

        For callers that must observe the activation before their own
        follow-up work. The later timer finds no pending entry, or a stale
        generation, and does nothing.
        """
        if self._pending is None:
            return
        index, _ = self._pending
        self._pending = None
        if self._current_stack_index() != index:
            return
        self._activate(index)

    def _run_pending(self, generation: int) -> None:
        """Timer callback: activate the pending page if it is still current."""
        if self._pending is None or self._pending[1] != generation:
            return
        index = self._pending[0]
        self._pending = None
        if self._current_stack_index() != index:
            return
        self._activate(index)

    def _current_stack_index(self) -> int:
        """Return the index of the Analysis stack's visible page."""
        try:
            return int(self._host.analysis_workspace.stack.currentIndex())
        except RuntimeError:
            # The workspace was destroyed (app closing) before the deferred
            # activation fired; treat it as "page no longer current".
            return -1

    def _activate(self, index: int) -> None:
        """Run the activation hook of the coordinator registered for ``index``."""
        target = self._by_page.get(index)
        if target is not None:
            target.on_activate()
