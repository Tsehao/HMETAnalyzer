"""ApplicationBootstrap mixin: Analysis signal wiring.

Signal/slot wiring between Analysis pages and their controllers.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from PySide6.QtCore import QCoreApplication


class AnalysisWiringMixin:
    """Signal/slot wiring between Analysis pages and their controllers."""

    def _setup_analysis_flow(self) -> None:
        workspace = self.analysis_workspace
        self._wire_processing_defaults()
        coordinators = self._ensure_analysis_page_coordinators()
        coordinators.coordinator(AnalysisPage.EVENTS).wire(workspace)
        page = workspace.event_detection_page

        # Review reads the selected run's real gaze and event artefacts.
        self.review_controller.gaze_batch_loaded.connect(
            workspace.aoi_page.set_gaze_samples
        )
        self.review_controller.gaze_batch_loaded.connect(
            workspace.aoi_review_page.set_gaze_samples
        )
        # AOI Page6 swim lanes follow the operator-selected (source × run)
        # pair.  The context-carrying variant lets the bootstrap drop
        # foreign-run responses; Page7 keeps its existing unfiltered
        # consumer, while Epoch uses the context-carrying variant below.
        self.review_controller.events_loaded_with_context.connect(
            self._forward_review_events_to_aoi_page
        )
        self.review_controller.events_loaded.connect(
            workspace.aoi_review_page.set_events
        )
        self.review_controller.events_loaded_with_context.connect(
            self._on_epoch_review_events_loaded
        )
        workspace.aoi_review_page.set_mask_renderer(self._render_mapping_mask_image)
        self.review_controller.mapping_frame_data_loaded.connect(
            workspace.aoi_review_page.set_mapping_frame_data
        )
        self.review_controller.mapping_frame_data_loaded.connect(
            self.epoch_labeling_controller.set_mapping_frame_data
        )
        self.review_controller.review_fixation_context_loaded.connect(
            workspace.aoi_review_page.set_review_fixation_context
        )
        self.review_controller.review_fixations_loaded.connect(
            workspace.aoi_review_page.set_review_fixations
        )
        self.review_controller.review_fixations_loaded.connect(
            workspace.epoch_labeling_page.set_timeline_fixations
        )
        self.review_controller.review_fixations_loaded.connect(
            self._on_gps_review_fixations_loaded
        )
        self.review_controller.review_fixations_loaded.connect(
            self._refresh_page7_review_overlay_after_fixations
        )
        workspace.aoi_review_page.review_current_fixation_changed.connect(
            self._prefetch_page7_review_current_fixation
        )
        self.review_controller.review_version_history_loaded.connect(
            self._on_page7_review_version_history_loaded
        )
        # A version history worker can finish before the source descriptor.
        # AOIReviewPage queues that source-mismatched DTO and emits this
        # signal after the matching source is installed, allowing the normal
        # fixation/frame initialization path to run exactly once.
        workspace.aoi_review_page.review_version_history_replayed.connect(
            self._on_page7_review_version_history_loaded
        )
        self.review_controller.review_drafts_loaded.connect(
            self._on_page7_review_drafts_loaded
        )
        self.review_controller.review_drafts_loaded_for_recording.connect(
            self._on_page7_review_drafts_loaded_for_recording
        )
        self.review_controller.review_reference_saved.connect(
            self._on_page7_review_reference_saved
        )
        self.review_controller.review_draft_created.connect(
            self._on_page7_review_draft_created
        )
        self.review_controller.review_draft_withdrawn.connect(
            self._on_page7_review_draft_withdrawn
        )
        self.review_controller.review_draft_retried.connect(
            self._on_page7_review_draft_retried
        )
        self.review_controller.review_batch_created.connect(
            self._on_page7_review_batch_created
        )
        self.review_controller.review_batch_creation_failed.connect(
            self._on_page7_review_batch_creation_failed
        )
        self.review_controller.review_batch_finished.connect(
            self._on_page7_review_batch_finished
        )
        self.review_controller.review_batch_progress.connect(
            workspace.aoi_review_page.set_review_batch_progress
        )
        self.review_controller.review_batch_cancelled.connect(
            self._on_page7_review_batch_cancelled
        )
        self.review_controller.review_fixation_commit_finished.connect(
            self._on_page7_review_fixation_committed
        )
        self.review_controller.review_session_summary_loaded.connect(
            lambda summary: self.analysis_workspace.aoi_review_page.set_review_session_summary(
                summary
            )
        )
        self.review_controller.review_session_published.connect(
            self._on_page7_review_published
        )
        self.review_controller.review_session_publish_failed.connect(
            self._on_page7_review_publish_failed
        )
        self.review_controller.error_occurred.connect(
            self._on_page7_review_settlement_error
        )
        coordinators.coordinator(AnalysisPage.SYNC).wire(workspace)

        # Wire AOI & Visual Recognition Page
        aoi_page = workspace.aoi_page
        review_page = workspace.aoi_review_page
        aoi_ctrl = self.aoi_controller
        run_page = workspace.run_monitor_page
        tracking_ctrl = self.aoi_tracking_controller
        aoi_frame_ctrl = self.aoi_frame_controller

        workspace.sub_page_changed.connect(self._on_analysis_sub_page_changed)
        # Connected second, so it runs after the new page's own activation.
        workspace.sub_page_changed.connect(lambda _index: self._schedule_visible_gaze())
        for player in (
            aoi_frame_ctrl,
            self.epoch_labeling_controller,
            self.gps_epoch_controller,
        ):
            player.frame_ready.connect(
                lambda presentation, player=player: self._on_gaze_frame_shown(
                    player, presentation
                )
            )

        aoi_ctrl.aois_loaded.connect(aoi_page.set_aois)
        aoi_ctrl.fixation_attribution_preflight_started.connect(
            aoi_page.set_mapping_preflight_started
        )
        aoi_ctrl.fixation_attribution_preflight_completed.connect(
            aoi_page.set_mapping_preflight_result
        )
        aoi_ctrl.fixation_attribution_preflight_failed.connect(
            aoi_page.set_mapping_preflight_error
        )
        aoi_ctrl.aois_loaded.connect(workspace.epoch_labeling_page.set_timeline_aois)
        aoi_ctrl.aois_loaded.connect(workspace.gps_epoch_page.set_timeline_aois)
        if hasattr(workspace, "epoch_review_page"):
            aoi_ctrl.aois_loaded.connect(workspace.epoch_review_page.set_timeline_aois)
        aoi_ctrl.aois_loaded.connect(
            lambda aois: run_page.set_aois(tuple(item.aoi_id for item in aois))
        )
        # Page7 uses the same Page6 AOI Library surface.  Keep the full
        # backend DTOs intact so names, references, variants, and previews
        # are rendered from the same source as AOI Define.
        aoi_ctrl.aois_loaded.connect(review_page.set_aois)
        aoi_page.new_aoi_requested.connect(
            lambda: aoi_ctrl.create_aoi(QCoreApplication.translate("AnalysisWiringMixin", "New AOI"), QCoreApplication.translate("AnalysisWiringMixin", "Custom AOI definition"))
        )

        coordinators.coordinator(AnalysisPage.AOI_REVIEW).wire(workspace)

        aoi_frame_ctrl.recordings_loaded.connect(aoi_page.set_recordings)
        aoi_frame_ctrl.recordings_loaded.connect(run_page.set_recordings)
        aoi_frame_ctrl.recordings_loaded.connect(review_page.set_recordings)
        aoi_frame_ctrl.current_snapshot_reused.connect(
            self._restore_active_aoi_player_snapshot
        )
        aoi_frame_ctrl.source_overlay_scope_changed.connect(
            self._on_aoi_source_overlay_scope_changed
        )
        aoi_frame_ctrl.source_loaded.connect(aoi_page.set_source)
        aoi_frame_ctrl.source_loaded.connect(review_page.set_source)
        aoi_frame_ctrl.frame_timeline_loaded.connect(aoi_page.set_frame_timeline)
        aoi_frame_ctrl.frame_timeline_loaded.connect(review_page.set_frame_timeline)
        aoi_frame_ctrl.source_loaded.connect(
            lambda source: source is not None
            and aoi_page.set_current_recording(source.recording_id)
        )
        aoi_frame_ctrl.source_loaded.connect(
            lambda source: source is not None
            and review_page.set_current_recording(source.recording_id)
        )
        aoi_frame_ctrl.source_loaded.connect(self._on_page7_review_source_loaded)
        if self._recording_load_perf.enabled:
            for page_name in ("aoi_define", "aoi_review", "event", "review"):
                aoi_frame_ctrl.source_loaded.connect(
                    lambda source, name=page_name: self._record_recording_source_resolved(
                        name, source
                    )
                )
        aoi_frame_ctrl.thumbnail_frames_ready.connect(
            self._set_aoi_review_thumbnail_frames
        )
        review_page.thumbnail_frames_requested.connect(
            self._request_aoi_review_thumbnails
        )
        aoi_frame_ctrl.playback_state_changed.connect(aoi_page.set_playback_state)
        aoi_frame_ctrl.playback_state_changed.connect(review_page.set_playback_state)
        aoi_frame_ctrl.playback_state_changed.connect(
            lambda state: self._finish_load_on_playback_error(
                self._active_aoi_playback_page_name(),
                getattr(self.project_context.current_context, "project_id", None),
                aoi_frame_ctrl.current_recording_id,
                state,
            )
        )
        aoi_frame_ctrl.playback_state_changed.connect(
            lambda _state: aoi_ctrl.set_playback_state(not aoi_frame_ctrl.is_playing)
        )
        if self._recording_load_perf.enabled:
            aoi_frame_ctrl.frame_ready.connect(self._record_aoi_frame_decoded)
        aoi_frame_ctrl.frame_ready.connect(self._on_aoi_frame_ready)
        # Resolve the exact visible mapping read before the Review canvas is
        # presented; the following callback can then synchronously reapply a
        # cache hit and start only the bounded lookahead warm-up.
        aoi_frame_ctrl.frame_ready.connect(self._load_aoi_review_frame_data)
        aoi_frame_ctrl.frame_ready.connect(
            self._set_aoi_review_frame_presentation
        )
        aoi_frame_ctrl.error_occurred.connect(aoi_page.set_error)
        aoi_frame_ctrl.error_occurred.connect(review_page.set_error)
        self.review_controller.error_occurred.connect(review_page.set_error)
        aoi_frame_ctrl.source_loaded.connect(self._set_event_scene_source)
        aoi_frame_ctrl.frame_timeline_loaded.connect(
            self.analysis_workspace.event_detection_page.set_scene_frame_timeline
        )
        aoi_frame_ctrl.playback_state_changed.connect(self._set_event_scene_playback_state)
        aoi_frame_ctrl.frame_ready.connect(self._set_event_scene_frame)
        aoi_frame_ctrl.error_occurred.connect(self._set_event_scene_error)
        aoi_ctrl.state_changed.connect(aoi_page.set_editor_state)
        aoi_ctrl.sam_prompt_activation_requested.connect(aoi_page.activate_sam_prompt)
        aoi_ctrl.sam_progress_changed.connect(aoi_page.set_sam_progress)
        # Preload owns a dedicated tri-state channel so the hidden
        # segmentation dialog (minimumDuration=0) can never pop for a
        # background warm-up event.
        aoi_ctrl.sam_preload_state_changed.connect(aoi_page.set_sam_preload_status)
        aoi_ctrl.fixation_attribution_progress_changed.connect(
            aoi_page.set_fixation_attribution_progress
        )
        aoi_ctrl.fixation_attribution_started.connect(
            aoi_page.set_fixation_attribution_started
        )
        aoi_ctrl.fixation_attribution_completed.connect(
            self._on_aoi_mapping_completed
        )
        # Batch runs report per-item failures only through these signals; the
        # run card would otherwise stay "running" forever when an item fails.
        aoi_ctrl.fixation_attribution_batch_item_completed.connect(
            aoi_page.set_fixation_attribution_batch_item_result
        )
        aoi_ctrl.fixation_attribution_batch_finished.connect(
            aoi_page.set_fixation_attribution_batch_finished
        )
        aoi_ctrl.fixation_attribution_cancelled.connect(
            aoi_page.set_fixation_attribution_cancelled
        )
        aoi_ctrl.candidate_changed.connect(aoi_page.set_candidate)
        aoi_ctrl.anchor_saved.connect(aoi_page.set_tracking_anchor_saved)
        aoi_ctrl.error_occurred.connect(aoi_page.set_error)
        aoi_ctrl.resolution_changed.connect(review_page.set_resolution)
        aoi_ctrl.state_changed.connect(review_page.set_editor_state)
        aoi_ctrl.sam_prompt_activation_requested.connect(review_page.activate_sam_prompt)
        aoi_ctrl.sam_progress_changed.connect(review_page.set_sam_progress)
        aoi_ctrl.candidate_changed.connect(review_page.set_candidate)
        aoi_ctrl.anchor_saved.connect(review_page.set_tracking_anchor_saved)
        aoi_ctrl.error_occurred.connect(review_page.set_error)
        aoi_ctrl.fixation_attribution_failed.connect(
            lambda _task_id, error: aoi_page.set_fixation_attribution_error(error)
        )
        aoi_page.sam_cancel_requested.connect(aoi_ctrl.cancel_segmentation)
        aoi_page.cancel_new_frame_aoi_requested.connect(aoi_ctrl.discard_aoi_edit)
        # The operator-selected (source × run) pair drives the swim lanes:
        # a local run loads its review events with that explicit run id,
        # the native sentinel keeps the vendor stream, and a source-level
        # external selection stays on the immutable overlay.
        aoi_page.event_source_selected.connect(
            self._on_aoi_page_event_source_selected
        )
        review_page.sam_point_requested.connect(aoi_ctrl.add_positive_point)
        review_page.undo_point_requested.connect(aoi_ctrl.undo_last_point)
        review_page.clear_points_requested.connect(aoi_ctrl.clear_points)

        # Source selection is a recording-level action shared by all
        # post-Sync analysis surfaces.  Persist it through the application
        # port, then reload active decoders so no frame/overlay cache can be
        # reused across source identities.
        aoi_page.analysis_source_changed.connect(self._set_analysis_source)
        review_page.analysis_source_changed.connect(self._set_analysis_source)
        run_page.analysis_source_changed.connect(self._set_analysis_source)
        coordinators.coordinator(AnalysisPage.EPOCH).wire(workspace)
        coordinators.coordinator(AnalysisPage.GPS_EPOCH).wire(workspace)
        coordinators.coordinator(AnalysisPage.EPOCH_REVIEW).wire(workspace)

        coordinators.coordinator(AnalysisPage.AOI_DEFINE).wire(workspace)

        # Event Detection still owns the visible event selector for review and
        # overlay context.  Mapping itself is source-pinned by AOI Library
        # definitions and does not consume that manual selection.
        page.event_overlay_requested.connect(aoi_page.set_event_run_context)
        page.run_selected.connect(
            lambda project_id, recording_id, event_run_id: aoi_page.set_event_run_context(
                project_id,
                recording_id,
                (
                    NATIVE_EVENT_RUN_ID
                    if getattr(page, "_visual_event_run_id", None) == NATIVE_EVENT_RUN_ID
                    else event_run_id
                ),
            )
        )
        page.scene_recording_selected.connect(self._load_event_scene_recording)
        page.play_requested.connect(self._play_event_playback)
        page.pause_requested.connect(self._pause_event_playback)
        page.seek_frame_requested.connect(aoi_frame_ctrl.seek_frame)
        page.step_frames_requested.connect(aoi_frame_ctrl.step_frames)
        page.playback_rate_changed.connect(aoi_frame_ctrl.set_playback_rate)
        coordinators.coordinator(AnalysisPage.RUN_MONITOR).wire(workspace)

        self.project_context.context_changed.connect(self._refresh_analysis_context)
