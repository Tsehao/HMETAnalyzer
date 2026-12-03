"""ApplicationBootstrap mixin: AOI mapping review page.

AOI mapping review (Page7): review recording load, drafts, batches, fixation decisions,
publishing and version history.

Split out of ``hmet_analyzer.app.bootstrap``. Methods run on the
ApplicationBootstrap instance and use attributes created in its ``__init__``.
"""

from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import QTimer

from hmet_analyzer.app.navigation.route_ids import PrimaryRoute
from hmet_analyzer.app.viewmodels.aoi_define_vm import MappingAvailabilityState
from hmet_analyzer.app.viewmodels.aoi_review_vm import FIXATION_REVIEW_OPERATIONS
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.dto.review import (
    FixationReviewCommitRequest,
    PublishReviewSessionRequest,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.app.controllers.review_controller import ReviewController
from hmet_analyzer.infrastructure.logging.logger import log_event

from hmet_analyzer.app.bootstrap_flows._shared import (
    _is_page7_executable_review_draft,
)
from hmet_analyzer.app.pages.analysis.analysis_pages import AnalysisPage
from PySide6.QtCore import QCoreApplication


class AoiReviewFlowMixin:
    """AOI mapping review (Page7): review recording load, drafts, batches, fixation
    decisions, publishing and version history."""

    def _load_aoi_review_recording(self, recording_id: str) -> None:
        """Switch Page7 only after a completed AOI mapping is available."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not recording_id:
            return
        if not review_page.review_recording_available(recording_id):
            log_event(
                "aoi.review_recording_rejected",
                "Review recording selection ignored because no completed mapping exists",
                level="INFO",
                project_id=context.project_id,
                recording_id=recording_id,
            )
            return

        # Review has no AOI Define edit guard.  Keep only the active AOI scope
        # in the shared controller and avoid reloading Page6's library and
        # recording-state tasks on every Review switch.
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        self._begin_recording_load_measurement(
            "aoi_review", context.project_id, recording_id, source_id=source_id
        )
        self.aoi_controller.set_review_context(
            context.project_id,
            recording_id,
            analysis_source_id=source_id,
        )
        if str(source_id).startswith("sync:"):
            self._load_analysis_source_overlay(
                context.project_id, recording_id, source_id=source_id
            )
        # The video source and Review fixation index load independently.  Mark
        # the target before starting the index request so a faster fixation
        # response is not discarded by the later source-loaded callback.
        review_page.begin_review_recording_load(recording_id)
        # Same catalog rule as Page6's switch: read the target recording's
        # run directory so the Review event selector restores its computed
        # options instead of the previous recording's.
        self.analysis_controller.load_aoi_event_runs(
            context.project_id,
            str(recording_id),
        )
        review_page.set_review_display_version(None)
        review_page.set_review_version_history(
            self._page7_review_version_history_by_recording.get(recording_id)
        )
        review_page.set_review_fixation_context(None)
        # An accepted reference is scoped to the paused frame/object session,
        # not to the AOI card or recording.  Persisted references are carried
        # by their REBUILD draft; restoring one here would make a later SAM2
        # session look as if it already had a saved reference.
        review_page.set_review_reference(None)
        # Fixations are requested after the version history below, so the
        # load can wait for the version it should read (one full read
        # instead of an unversioned one followed by the versioned one).
        cached_pending_ids = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        cached_drafts_by_id = self._page7_review_drafts_by_recording.get(recording_id, {})
        self._page7_review_pending_draft_ids[recording_id] = [
            draft_id
            for draft_id in cached_pending_ids
            if _is_page7_executable_review_draft(cached_drafts_by_id.get(draft_id))
        ]
        cached_drafts = tuple(
            draft
            for draft in self._page7_review_drafts_by_recording.get(
                recording_id, {}
            ).values()
            if _is_page7_executable_review_draft(draft)
        )
        review_page.set_pending_review_drafts(cached_drafts)
        review_page.set_pending_review_draft_count(
            len(self._page7_review_pending_draft_ids[recording_id])
        )
        if (
            self.aoi_frame_controller.current_recording_id == recording_id
            and self.aoi_frame_controller.current_source_id == source_id
        ):
            self._load_page7_review_drafts_for_project()
            self._load_page7_review_version_history(recording_id)
            self._load_page7_review_fixations(recording_id)
            return
        self.aoi_frame_controller.load_recording(
            context.project_id, recording_id, source_id=source_id
        )

        event_page = self.analysis_workspace.event_detection_page
        selected_event_run_id = getattr(event_page, "_visual_event_run_id", None)
        if getattr(event_page, "_visual_recording_id", None) != recording_id:
            selected_event_run_id = None
        selected_event_run_id = selected_event_run_id or NATIVE_EVENT_RUN_ID
        for page in (self.analysis_workspace.aoi_page, review_page):
            page.set_event_run_context(
                context.project_id,
                recording_id,
                selected_event_run_id,
            )
        if not str(source_id).startswith("sync:"):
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
        self._load_page7_review_drafts_for_project()
        self._load_page7_review_version_history(recording_id)
        self._load_page7_review_fixations(recording_id)

    def _load_page7_review_drafts_for_project(
        self,
        recording_ids=None,
    ) -> None:
        """Restore every mapped recording's pending Review drafts.

        Review batches are project-wide even though video playback is scoped
        to one recording.  Keep this read scoped to the current project and
        to recordings with a persisted mapping run; unmapped/ghost entries
        must never become draft-load candidates.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not context.project_id:
            return
        if recording_ids is None:
            choices = self._analysis_recording_choices or tuple(
                getattr(review_page, "_recording_choices", ())
            )
            recording_ids = tuple(
                str(getattr(choice, "recording_id", "") or "").strip()
                for choice in choices
                if str(getattr(choice, "recording_id", "") or "").strip()
                and review_page.review_recording_available(
                    str(getattr(choice, "recording_id", "") or "").strip()
                )
            )
        normalized_ids = tuple(
            dict.fromkeys(
                str(recording_id).strip()
                for recording_id in (recording_ids or ())
                if str(recording_id).strip()
                and review_page.review_recording_available(str(recording_id).strip())
            )
        )
        if normalized_ids:
            self.review_controller.load_review_drafts_for_recordings(
                context.project_id,
                normalized_ids,
            )

    def _load_page7_review_version_history(self, recording_id: str) -> None:
        """Load the selected recording's immutable mapping version history."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        normalized_recording_id = str(recording_id or "").strip()
        if (
            context is None
            or not normalized_recording_id
            or not review_page.review_recording_available(normalized_recording_id)
        ):
            return
        pending = self._pending_page7_fixation_commit
        if pending is not None and pending[0] != normalized_recording_id:
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
        run_ids = review_page.mapping_runs_for_recording(normalized_recording_id)
        if not run_ids:
            review_page.mark_review_version_history_failed()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Mapping version unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current recording has no readable mapping run; the confirmation was not submitted. Reload the mapping results and try again."),
            )
            return
        pending_scope = self._pending_page7_fixation_commit_scope
        requested_scope = self._page7_fixation_commit_scope(
            normalized_recording_id,
            mapping_run_id=run_ids[-1],
        )
        if pending is not None and pending_scope is not None and pending_scope != requested_scope:
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Confirmation not submitted"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The project, recording, mapping run or video source changed. Check the current fixation and submit again."),
            )
        cached_history = self._page7_review_version_history_by_recording.get(
            normalized_recording_id
        )
        if (
            cached_history is not None
            and str(getattr(cached_history, "mapping_run_id", "") or "").strip()
            == run_ids[-1]
            and len(getattr(cached_history, "versions", ()) or ()) >= len(run_ids)
            and not review_page.review_version_context_loading
        ):
            self._on_page7_review_version_history_loaded(cached_history)
            return
        # Mark the version context before the frame-ready signal can enqueue
        # a compatibility read.  The selected source/version must own the
        # first persisted frame payload that reaches the canvas.
        review_page.begin_review_version_history_load(
            normalized_recording_id,
            run_ids[-1],
        )
        self.review_controller.load_review_version_history(
            context.project_id,
            normalized_recording_id,
            run_ids[-1],
            mapping_run_ids=run_ids,
        )

    def _published_review_target(
        self, recording_id: str
    ) -> tuple[str | None, str | None]:
        """Resolve the recording's published mapping record, if it has one.

        Returns ``(mapping_run_id, version_id)``.  The version is ``None`` when
        no record exists, so callers keep their previous latest-run behaviour
        instead of silently switching analysis input.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        normalized_recording_id = str(recording_id or "").strip()
        if context is not None and normalized_recording_id:
            reader = getattr(
                getattr(self.review_controller, "review_port", None),
                "get_published_mapping",
                None,
            )
            if callable(reader):
                # Entering Review asks for the same record several times in
                # a burst; each read resolves paths on disk on the GUI
                # thread. Cache per recording; publish / version delete /
                # mapping completion clear the cache.
                cache = self.__dict__.setdefault("_published_review_target_cache", {})
                cache_key = (str(context.project_id), normalized_recording_id)
                if cache_key in cache:
                    published = cache[cache_key]
                else:
                    try:
                        published = reader(context.project_id, normalized_recording_id)
                    except Exception:
                        # Source discovery must never fail because an optional
                        # publication record is unreadable.
                        published = None
                    else:
                        cache[cache_key] = published
                version_id = str(
                    getattr(published, "version_id", "") or ""
                ).strip()
                run_id = str(getattr(published, "mapping_run_id", "") or "").strip()
                if version_id and run_id:
                    return run_id, version_id
        run_ids = review_page.mapping_runs_for_recording(normalized_recording_id)
        if not run_ids and context is not None:
            reader = getattr(self.review_controller, "review_port", None)
            if reader and hasattr(reader, "list_mapping_runs"):
                try:
                    run_ids = tuple(
                        reader.list_mapping_runs(context.project_id, normalized_recording_id)
                    )
                except Exception:
                    run_ids = ()
        return (run_ids[-1], None) if run_ids else (None, None)

    def _load_page7_review_fixations(self, recording_id: str, *, after_history_wait: bool = False) -> None:
        """Load the complete fixation index for the current Review source."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not recording_id:
            return
        if (
            not after_history_wait
            and getattr(review_page, "review_version_context_loading", False)
        ):
            # The version history (normally ~0.1 s) decides which version to
            # read; loading now with an unknown version means a second full
            # read once it arrives. The history handler loads the fixations;
            # this fallback only covers a history that fails or never lands.
            QTimer.singleShot(
                1500,
                lambda rid=str(recording_id): self._load_page7_review_fixations_fallback(rid),
            )
            return
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if not run_ids:
            review_page.set_review_fixations(())
            return
        # Until the operator chooses another run or version, the default load
        # follows the published mapping record.
        published_run_id, _published_version_id = self._published_review_target(
            recording_id
        )
        run_id = run_ids[-1]
        selected_version_id = review_page.review_display_version_id
        if selected_version_id:
            history = self._page7_review_version_history_by_recording.get(recording_id)
            if history:
                for v in tuple(getattr(history, "versions", ()) or ()):
                    if getattr(v, "version_id", None) == selected_version_id:
                        v_run_id = getattr(v, "mapping_run_id", None)
                        if v_run_id:
                            run_id = v_run_id
                        break
        elif (
            published_run_id
            and published_run_id in run_ids
        ):
            run_id = published_run_id
        self.review_controller.load_review_fixations(
            context.project_id,
            recording_id,
            run_id,
            version_id=review_page.review_display_version_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(recording_id),
        )

    def _load_page7_review_fixations_fallback(self, recording_id: str) -> None:
        """Load fixations if the version-history path did not already do it."""
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "").strip() != recording_id:
            return
        requested = getattr(self.review_controller, "_review_fixation_request_key", None)
        if requested is not None and len(requested) > 1 and str(requested[1]) == recording_id:
            return
        self._load_page7_review_fixations(recording_id, after_history_wait=True)

    def _prefetch_page7_review_mapping_frames(
        self,
        review_page,
        project_id: str,
        recording_id: str,
        run_ids,
        frame_index: int,
    ) -> bool:
        """Warm fixation ranges once per source/version/fixation transition.

        This method is reached from the frame-ready path, but frame identity
        alone is not a prefetch trigger.  A long fixation therefore produces
        one bounded warm-up rather than one worker submission per decoded
        frame; a new fixation or a newly loaded snapshot advances the window.
        """
        prefetch_limit = 24
        fixations = tuple(getattr(review_page, "_review_fixations", ()) or ())
        if not fixations:
            review_page._review_mapping_prefetch_key = None
            return False
        normalized: list[tuple[int, int]] = []
        for fixation in fixations:
            try:
                start = int(
                    getattr(fixation, "start_frame", None)
                    if getattr(fixation, "start_frame", None) is not None
                    else getattr(fixation, "frame_start")
                )
                end = int(
                    getattr(fixation, "end_frame", None)
                    if getattr(fixation, "end_frame", None) is not None
                    else getattr(fixation, "frame_end")
                )
            except (AttributeError, TypeError, ValueError):
                continue
            normalized.append((max(0, start), max(max(0, start), end)))
        if not normalized:
            return False
        normalized.sort()
        current = int(frame_index)
        active = next(
            (item for item in normalized if item[0] <= current <= item[1]),
            None,
        )
        next_fixation = next((item for item in normalized if item[0] > current), None)
        ranges = tuple(dict.fromkeys(item for item in (active, next_fixation) if item))
        if not ranges:
            ranges = (min(normalized, key=lambda item: abs(item[0] - current)),)
        version_id = review_page.review_display_version_id
        source_resolver = getattr(review_page, "analysis_source_id_for_recording", None)
        source_id = str(
            source_resolver(recording_id) if callable(source_resolver) else "original_scene"
        ).strip() or "original_scene"
        fixation_ids: dict[tuple[int, int], str] = {}
        for fixation in fixations:
            try:
                fixation_range = (
                    max(0, int(getattr(fixation, "start_frame"))),
                    max(
                        max(0, int(getattr(fixation, "start_frame"))),
                        int(getattr(fixation, "end_frame")),
                    ),
                )
            except (AttributeError, TypeError, ValueError):
                continue
            fixation_ids[fixation_range] = str(
                getattr(fixation, "fixation_id", "") or ""
            ).strip()
        # Slide a long active window in bounded chunks.  This keeps the tail
        # of a fixation warm without turning every decoded frame into a new
        # range submission.
        window_ranges = tuple(
            (
                start
                + max(0, (max(start, current) - start) // prefetch_limit) * prefetch_limit
                if active == (start, end)
                else start,
                end,
            )
            for start, end in ranges
        )
        transition_key = (
            str(project_id),
            str(recording_id),
            source_id,
            str(version_id or ""),
            int(getattr(review_page, "_review_fixation_snapshot_generation", 0)),
            tuple(
                (fixation_ids.get(item, ""), *item, *window_range)
                for item, window_range in zip(ranges, window_ranges)
            ),
        )
        same_transition = transition_key == getattr(
            review_page, "_review_mapping_prefetch_key", None
        )
        if not same_transition:
            review_page._review_mapping_prefetch_key = transition_key
        batch_started = False
        for (start, end), (window_start, _window_end) in zip(ranges, window_ranges):
            # Once playback enters a long fixation, slide the active window
            # forward.  Otherwise the first 24 frames would remain the only
            # warmed portion and the tail would fall back to one-frame reads.
            prefetch_start = window_start if active == (start, end) else start
            # Only the active range may publish the exact frame currently
            # visible.  Look-ahead ranges warm the cache silently and must not
            # overwrite the latest desired-frame token.
            desired_frame_index = (
                int(frame_index) if active == (start, end) else None
            )
            if version_id:
                prefetch = (
                    self.review_controller.prefetch_mapping_frame_data_for_version_range_async
                )
                kwargs = {"max_frames": prefetch_limit}
                if source_id != "original_scene":
                    kwargs["analysis_source_id"] = source_id
                if desired_frame_index is not None:
                    kwargs["desired_frame_index"] = desired_frame_index
                batch_started = bool(prefetch(
                    project_id,
                    recording_id,
                    version_id,
                    prefetch_start,
                    end,
                    **kwargs,
                )) or batch_started
            else:
                prefetch = self.review_controller.prefetch_mapping_frame_data_range_async
                kwargs = {"max_frames": prefetch_limit}
                if source_id != "original_scene":
                    kwargs["analysis_source_id"] = source_id
                if desired_frame_index is not None:
                    kwargs["desired_frame_index"] = desired_frame_index
                batch_started = bool(prefetch(
                    project_id,
                    recording_id,
                    run_ids,
                    prefetch_start,
                    end,
                    **kwargs,
                )) or batch_started
        return batch_started

    def _load_aoi_review_frame_data(self, presentation=None) -> None:
        """Request only the current Review frame's persisted mapping payload."""
        # The shared frame controller is also used by Event Detection and AOI
        # Define.  A frame callback must not start a Review artifact read while
        # that page is hidden; those queued reads were able to compete with
        # the pause click and make playback feel delayed.
        if (
            presentation is not None
            and not (
                self.router.current_route is PrimaryRoute.ANALYSIS
                and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_REVIEW
            )
        ):
            return
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not context.project_id:
            return

        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id or not review_page.review_recording_available(recording_id):
            return
        # The version-history callback establishes the immutable lineage used
        # by the frame read.  A first decoder frame can arrive earlier; keep
        # the request deferred and let the history/fixation callbacks replay
        # the latest paused frame once that context is ready.
        if review_page.review_version_context_loading:
            return
        if presentation is not None:
            frame_index = getattr(getattr(presentation, "frame", None), "frame_index", None)
        else:
            frame = (review_page.current_frame() if hasattr(review_page, "current_frame") else review_page.video_canvas.current_frame)
            frame_index = getattr(frame, "frame_index", None)
        if frame_index is None:
            return

        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if not run_ids:
            return
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        display_version_id = review_page.review_display_version_id
        playback = bool(self.aoi_frame_controller.is_playing)
        # A source-aware range reader warms the active fixation as one worker
        # task.  Do not also enqueue a latest-wins single-frame read for every
        # decoder tick while that range is in flight; the range callback will
        # publish identity-checked DTOs and the next frame callback reuses its
        # exact cache entry.  Ports without the range API retain the existing
        # single-frame fallback below.
        if playback:
            batch_started = self._prefetch_page7_review_mapping_frames(
                review_page,
                context.project_id,
                recording_id,
                run_ids,
                int(frame_index),
            )
            if batch_started:
                return
        if display_version_id:
            self.review_controller.load_mapping_frame_data_for_version_async(
                context.project_id,
                recording_id,
                display_version_id,
                int(frame_index),
                playback=playback,
                analysis_source_id=source_id,
            )
        else:
            self.review_controller.load_mapping_frame_data_async(
                context.project_id,
                recording_id,
                run_ids,
                int(frame_index),
                playback=playback,
                analysis_source_id=source_id,
            )

    def _begin_page7_sam_reselection(self, aoi_id: str) -> None:
        """Arm the existing SAM2 frame editor for a Review-only reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "SAM2 re-pick unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Make sure a reviewable recording, an AOI and the current video frame are selected."),
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Pause the video first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "SAM2 re-pick can only start from the currently frozen video frame."),
            )
            return
        # Keep the source context frozen in parallel with the editor.  The
        # adapter still validates the exact lineage when the reference is
        # accepted; this request only primes the asynchronous UI context.
        current_context = review_page.review_fixation_context
        selected_object_id = (review_page.selected_object_id() if hasattr(review_page, "selected_object_id") else review_page.review_operation_panel.selected_object_id)
        if (
            current_context is None
            or int(getattr(current_context, "frame_index", -1)) != int(frame_index)
            or str(getattr(current_context, "selected_aoi_id", "") or "")
                != normalized_aoi_id
        ):
            self.review_controller.load_review_fixation_context(
                context.project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                version_id=review_page.review_display_version_id,
                aoi_id=normalized_aoi_id,
                object_id=selected_object_id,
            )
        try:
            self.aoi_controller.begin_review_reference(normalized_aoi_id)
        except UserError as error:
            self.aoi_controller.error_occurred.emit(error)
            return
        # Invalidate a late response from a previous reference-save request
        # before exposing the new SAM2 session.  The next candidate must be
        # accepted as a new immutable reference, even for the same AOI card
        # and the same paused fixation.
        self.review_controller.invalidate_pending_review_reference()
        review_page.reset_review_reference_session()
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "SAM2 re-pick in progress"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Click the target region on the video; after inference, click “Save reference”."),
        )

    def _cancel_page7_sam_reselection(self) -> None:
        """Discard the uncommitted Review SAM2 candidate and prompt points."""
        review_page = self.analysis_workspace.aoi_review_page
        self.aoi_controller.discard_aoi_edit()
        review_page.clear_review_reference()
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "SAM2 re-pick cancelled"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Unsaved clicks and masks were discarded; the original mapping is unchanged."),
        )

    def _save_page7_review_reference(self) -> None:
        """Persist the current SAM2 candidate as a Review-scoped reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        aoi_id = (review_page.selected_aoi_id() if hasattr(review_page, "selected_aoi_id") else review_page.review_operation_panel.selected_aoi_id)
        candidate = review_page.candidate
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not aoi_id
            or candidate is None
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Cannot save reference"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Finish the SAM2 segmentation of the current paused frame first, and keep the AOI and recording unchanged."),
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Pause the video first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "A review reference can only be bound to the current frozen frame."),
            )
            return
        if bool(getattr(candidate, "is_fallback", False)) or not getattr(candidate, "mask_rle", None):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Reference cannot be saved"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current candidate is not an acceptable real SAM2 mask."),
            )
            return
        (review_page.set_reference_save_pending(True) if hasattr(review_page, "set_reference_save_pending") else review_page.review_operation_panel.set_reference_save_pending(True))
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Saving reference"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Writing the review reference with source/video/model provenance; the AOI library is not modified."),
        )
        self.review_controller.accept_review_reference(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            aoi_id,
            candidate,
            version_id=review_page.review_display_version_id,
            scope_recording_ids=(recording_id,),
        )

    def _on_page7_review_reference_saved(self, reference) -> None:
        """Finish SAM2 editing after the Review reference is durably accepted."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id or reference is None:
            return
        self._page7_review_references[recording_id] = reference
        review_page.set_review_reference(reference)
        self.aoi_controller.finish_review_reference(keep_candidate=True)
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Reference saved"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Saved {reference}; you can now adjust the fixation frame range and click “Add to pending”.").format(reference=getattr(reference, 'reference_id', 'Review reference')),
        )

    def _select_page7_review_object(self, object_id: str) -> None:
        """Reload the frozen context for an explicitly selected object."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        current = review_page.review_fixation_context
        normalized_object_id = str(object_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or current is None
            or normalized_object_id not in tuple(getattr(current, "object_ids", ()) or ())
        ):
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Switching object"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Selected object {normalized_object_id}; re-checking the version lineage of the current fixation.").format(normalized_object_id=normalized_object_id),
        )
        self.review_controller.load_review_fixation_context(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            version_id=review_page.review_display_version_id,
            aoi_id=(review_page.selected_aoi_id() if hasattr(review_page, "selected_aoi_id") else review_page.review_operation_panel.selected_aoi_id),
            object_id=normalized_object_id,
        )

    def _create_page7_rebuild_draft(self) -> None:
        """Create a versioned REBUILD draft from the accepted Review reference."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        aoi_id = (review_page.selected_aoi_id() if hasattr(review_page, "selected_aoi_id") else review_page.review_operation_panel.selected_aoi_id)
        reference = review_page.review_reference
        frozen_context = review_page.review_fixation_context
        object_id = str(
            getattr(frozen_context, "selected_object_id", "") or ""
        ).strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not aoi_id
            or reference is None
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Cannot stage AOI rebuild"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Select an AOI, pause on a valid fixation and save a review reference first."),
            )
            return
        if not object_id:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Select an object first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current fixation contains several objects or is not frozen yet. Select one object in the object picker first."),
            )
            return
        if frozen_context is None or int(getattr(frozen_context, "frame_index", -1)) != int(frame_index):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Paused context expired"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The video frame changed. Freeze the fixation again before adding the rebuild to pending."),
            )
            return
        selection_ranges = tuple(
            getattr(review_page, "selected_frame_ranges", lambda: (review_page.selected_frame_range(),))()
        )
        if not selection_ranges:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Cannot stage AOI rebuild"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Select at least one fixation or frame range."),
            )
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Staging AOI rebuild"),
            QCoreApplication.translate("AoiReviewFlowMixin", "REBUILD only records the reference, the target AOI and the selected frames; the original mapping is not overwritten."),
        )
        self.review_controller.create_rebuild_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            int(frame_index),
            aoi_id,
            str(getattr(reference, "reference_id", "") or ""),
            aoi_id=aoi_id,
            object_id=object_id,
            version_id=review_page.review_display_version_id,
            selection_ranges=selection_ranges,
            operator="reviewer",
        )

    def _prepare_page7_review_context(self, aoi_id: str) -> None:
        """Pause Page7 and resolve the source fixation before edits are enabled."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Cannot freeze the review context"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Make sure a reviewable recording is selected and the video is at a valid fixation."),
            )
            return
        self.aoi_frame_controller.pause()
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Freezing fixation"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Frame {frame_index} · checking the matching event/mapping version.").format(frame_index=frame_index),
        )
        self.review_controller.load_review_fixation_context(
            context.project_id,
            recording_id,
            mapping_run_id,
            frame_index,
            version_id=review_page.review_display_version_id,
            aoi_id=normalized_aoi_id,
            object_id=(review_page.selected_object_id() if hasattr(review_page, "selected_object_id") else review_page.review_operation_panel.selected_object_id),
        )

    def _create_page7_unassign_draft(self, aoi_id: str) -> None:
        """Create a current-fixation UNASSIGN draft through ReviewController."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        frame_index = review_page.review_frame_index
        mapping_run_id = review_page.review_mapping_run_id
        normalized_aoi_id = str(aoi_id or "").strip()
        frozen_context = review_page.review_fixation_context
        object_id = str(
            getattr(frozen_context, "selected_object_id", "") or ""
        ).strip()
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not normalized_aoi_id
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Unlink unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Pause on a valid fixation in a recording whose mapping has finished."),
            )
            return
        if not object_id:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Select an object first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current fixation contains several objects or is not frozen yet. Select one object under “Current fixation / object”."),
            )
            return
        if frozen_context is None or int(getattr(frozen_context, "frame_index", -1)) != int(frame_index):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Paused context expired"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The video frame changed. Click “Edit” to freeze the fixation again before unlinking."),
            )
            return
        if not review_page.review_is_paused:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Pause the video first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Unlinking an AOI only applies to the frozen current frame/fixation."),
            )
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Staging unlink"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Mask, semantics and fixation are kept; the current AOI assignment goes into a revocable draft."),
        )
        self.review_controller.create_unassign_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            frame_index,
            aoi_id=normalized_aoi_id,
            object_id=object_id,
            version_id=review_page.review_display_version_id,
            selection_ranges=tuple(review_page.selected_frame_ranges()),
            operator="reviewer",
        )

    def _create_page7_fixation_decision_draft(self, operation: str) -> None:
        """Queue one fixation keyed decision for the immutable Review parent."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "").strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        frame_index = review_page.review_frame_index
        normalized_operation = str(operation or "").strip().upper()
        allowed = {
            "ASSIGN_FIXATION_AOI",
            "UNASSIGN_FIXATION_AOI",
            "MARK_NON_FIXATION",
            "RESTORE_AUTO_DECISION",
        }
        if normalized_operation not in allowed:
            return
        if (
            context is None
            or not recording_id
            or frame_index is None
            or not mapping_run_id
            or not review_page.review_is_paused
            or not review_page.review_recording_available(recording_id)
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Fixation revision unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Pause on a single fixation in a reviewable recording and try again."),
            )
            return

        fixation = review_page._review_fixation_for_frame(int(frame_index))
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        if not fixation_id:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Select a fixation explicitly"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current frame has no single fixation; select one on the timeline or the fixation strip."),
            )
            return
        target_aoi_id = (review_page.selected_aoi_id() if hasattr(review_page, "selected_aoi_id") else review_page.review_operation_panel.selected_aoi_id)
        if normalized_operation == "ASSIGN_FIXATION_AOI" and not target_aoi_id:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Select an AOI first"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Select an existing AOI in the AOI library before assigning a fixation."),
            )
            return
        action_name = {
            "ASSIGN_FIXATION_AOI": QCoreApplication.translate("AoiReviewFlowMixin", "Assign current AOI"),
            "MARK_NON_FIXATION": QCoreApplication.translate("AoiReviewFlowMixin", "Mark as NON_FIXATION"),
            "RESTORE_AUTO_DECISION": QCoreApplication.translate("AoiReviewFlowMixin", "Restore automatic result"),
        }[normalized_operation]
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Staging fixation revision"),
            (
                QCoreApplication.translate("AoiReviewFlowMixin", "Staging {action_name}; the original V3 fixations and event source stay unchanged.").format(action_name=action_name)
                if normalized_operation != "MARK_NON_FIXATION"
                else QCoreApplication.translate("AoiReviewFlowMixin", "Staging removal of the AOI attribution; source fixation counts/durations, raw events and automatic results stay unchanged.")
            ),
        )
        self.review_controller.create_fixation_decision_draft(
            context.project_id,
            recording_id,
            mapping_run_id,
            fixation_id,
            normalized_operation,
            target_aoi_id if normalized_operation == "ASSIGN_FIXATION_AOI" else None,
            version_id=review_page.review_display_version_id,
            operator="reviewer",
        )

    def _page7_fixation_commit_scope(
        self,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> tuple[str, str, str, str]:
        """Identify the project/recording/run/source bound to one queued confirm."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        requested_run_id = str(
            mapping_run_id
            or review_page.review_version_history_mapping_run_id
            or review_page.review_mapping_run_id
            or ""
        ).strip()
        source_id = str(
            review_page.analysis_source_id_for_recording(recording_id)
            or "original_scene"
        ).strip()
        return (
            str(getattr(context, "project_id", "") or "").strip(),
            str(recording_id or "").strip(),
            requested_run_id,
            source_id,
        )

    def _commit_page7_fixation_review(
        self, operation: str, target_aoi_id: str, fixation_id: str
    ) -> None:
        """Run the L1 confirmation for one frozen fixation.

        The request carries the identity the operator confirmed; nothing is
        re-read from the widget later, and the commit never publishes.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        normalized_operation = str(operation or "").strip().upper()
        normalized_fixation_id = str(fixation_id or "").strip()
        normalized_target = str(target_aoi_id or "").strip() or None
        if context is None or not recording_id or not mapping_run_id:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Fixation revision unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Select a recording whose AOI mapping has finished and try again."),
            )
            return
        if normalized_operation not in FIXATION_REVIEW_OPERATIONS:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Fixation revision unavailable"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Unknown revision action. Click confirm again."),
            )
            return
        if not normalized_fixation_id:
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Select a fixation explicitly"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The current frame has no single fixation; select one on the timeline or the fixation strip, then confirm."),
            )
            return
        parent_version_id = str(
            review_page.review_display_version_id
            or review_page.review_head_version_id
            or ""
        ).strip()
        if not parent_version_id:
            # The fixation index and decoded frames routinely arrive before
            # the version lineage, so a confirm inside that window is a
            # timing race, not an operator mistake.  Queue the frozen
            # identity and replay it when the history lands.
            self._pending_page7_fixation_commit = (
                recording_id,
                normalized_operation,
                normalized_target or "",
                normalized_fixation_id,
            )
            self._pending_page7_fixation_commit_scope = (
                self._page7_fixation_commit_scope(recording_id)
            )
            review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Loading mapping versions"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The confirmation is submitted automatically once the version history has loaded; no need to reselect the AOI or fixation."),
            )
            if not review_page.review_version_context_loading:
                self._load_page7_review_version_history(recording_id)
                if self._pending_page7_fixation_commit is not None:
                    self._pending_page7_fixation_commit_scope = (
                        self._page7_fixation_commit_scope(recording_id)
                    )
            return
        request = FixationReviewCommitRequest(
            project_id=context.project_id,
            recording_id=recording_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(
                recording_id
            ),
            mapping_run_id=mapping_run_id,
            fixation_id=normalized_fixation_id,
            parent_version_id=parent_version_id,
            operation=normalized_operation,
            target_aoi_id=normalized_target,
            expected_branch_head_id=review_page.review_head_version_id,
            operator="reviewer",
        )
        # A queued confirmation releases its busy state while version history
        # loads. Restore it at dispatch so replay cannot accept a second click
        # against the same immutable head before this write completes.
        (review_page.set_fixation_saving(True) if hasattr(review_page, "set_fixation_saving") else review_page.review_operation_panel.set_fixation_saving(True))
        self.review_controller.commit_fixation_review(request)

    def _load_page7_review_session_summary(self) -> None:
        """Read the recording-level Review progress for the settlement area."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        if context is None or not recording_id or not mapping_run_id:
            review_page.set_review_session_summary(None)
            return
        self.review_controller.load_review_session_summary(
            context.project_id,
            recording_id,
            mapping_run_id,
            analysis_source_id=review_page.analysis_source_id_for_recording(
                recording_id
            ),
            version_id=review_page.review_head_version_id,
        )

    def _publish_page7_review_session(self, accept_auto_for_unreviewed: bool) -> None:
        """Publish the reviewed head as this recording's mapping record (L2)."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        mapping_run_id = str(review_page.review_mapping_run_id or "").strip()
        head_version_id = str(review_page.review_head_version_id or "").strip()
        if (
            context is None
            or not recording_id
            or not mapping_run_id
            or not head_version_id
        ):
            review_page.set_review_publish_failed(
                recording_id,
                QCoreApplication.translate("AoiReviewFlowMixin", "Load the mapping version history of this recording first and try again."),
            )
            return
        # The result carries no recording ID, and the user can switch recordings while it saves.
        self._page7_publishing_recording_id = recording_id
        review_page.set_review_publishing(True)
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Publishing review results"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Fixing the reviewed head as a new mapping record; Epoch, statistics and default loading will then use this version."),
        )
        self.review_controller.publish_review_session(
            PublishReviewSessionRequest(
                project_id=context.project_id,
                recording_id=recording_id,
                analysis_source_id=review_page.analysis_source_id_for_recording(
                    recording_id
                ),
                mapping_run_id=mapping_run_id,
                head_version_id=head_version_id,
                accept_auto_for_unreviewed=bool(accept_auto_for_unreviewed),
                operator="reviewer",
            )
        )

    def _on_page7_review_settlement_error(self, error: object) -> None:
        """Release the settlement UI state when a commit/publish fails."""
        code = str(getattr(error, "code", "") or "")
        review_page = self.analysis_workspace.aoi_review_page
        if code.startswith("REVIEW_VERSION_HISTORY"):
            review_page.mark_review_version_history_failed()
            review_page.set_review_version_history(None)
            pending = self._pending_page7_fixation_commit
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            active_recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            ).strip()
            if active_recording_id:
                self._page7_review_version_history_by_recording.pop(
                    active_recording_id, None
                )
            if pending is not None and pending[0] == active_recording_id:
                review_page.clear_fixation_review_saving()
                title = str(
                    getattr(error, "title", "") or QCoreApplication.translate("AoiReviewFlowMixin", "Cannot read the mapping version history")
                )
                detail = str(getattr(error, "message", "") or "").strip()
                review_page.set_review_revision_status(
                    title,
                    (
                        f"{detail} "
                        if detail
                        else ""
                    )
                    + QCoreApplication.translate("AoiReviewFlowMixin", "The confirmation was not submitted. Click confirm again to retry; the current AOI and fixation are kept."),
                )
            else:
                review_page.set_review_revision_status(
                    QCoreApplication.translate("AoiReviewFlowMixin", "Reading the mapping version history failed"),
                    QCoreApplication.translate("AoiReviewFlowMixin", "The version history is temporarily unavailable. Reselect the recording or retry when confirming."),
                )
            return
        if code.startswith("REVIEW_FIXATION_COMMIT"):
            review_page.clear_fixation_review_saving()
        if code.startswith("REVIEW_PUBLISH") or code.startswith(
            "REVIEW_SESSION_SUMMARY"
        ):
            review_page.set_review_publishing(False)

    def _on_page7_review_fixation_committed(self, result: object) -> None:
        """Apply one L1 confirmation to the review surfaces.

        A staged result (empty ``version_id``) leaves the version graph
        untouched: no display/head switch and no history reload.  The swim
        lane still shows the manual mark immediately because the fixation
        reload below re-reads the head with the staged decisions overlaid.
        A legacy result that already produced a child version keeps the old
        follow-the-child behaviour.
        """
        review_page = self.analysis_workspace.aoi_review_page
        review_page.apply_fixation_review_result(result)
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if not recording_id:
            return
        committed_version_id = str(getattr(result, "version_id", "") or "").strip()
        if not committed_version_id:
            # The staged decision lives in the draft store and is overlaid by
            # the head's fixation view; refreshing the lane is enough.
            self._load_page7_review_fixations(recording_id)
            self._load_page7_review_session_summary()
            return
        # The manual result only exists in the committed child version.  Follow
        # that new head before the history/fixation reloads below so the
        # timeline AOI lane shows the manual change immediately instead of
        # re-reading the still-selected parent version.
        review_page.set_review_display_version(committed_version_id)
        # The cached lineage reload below is asynchronous; advancing the
        # head now keeps the next confirmation's expected_branch_head_id
        # correct even if the operator confirms again before it lands.
        review_page.advance_review_head_version(committed_version_id)
        # The head moved to the committed child; the cached lineage would make
        # the next confirmation look like a stale-head conflict.
        self._page7_review_version_history_by_recording.pop(recording_id, None)
        self._load_page7_review_version_history(recording_id)

    def _on_page7_review_publish_failed(self, error: object) -> None:
        """Show why one recording's review was not saved, whatever the error code."""
        self.analysis_workspace.aoi_review_page.set_review_publish_failed(
            self.__dict__.pop("_page7_publishing_recording_id", ""),
            str(getattr(error, "message", "") or error),
        )

    def _on_page7_review_published(self, result: object) -> None:
        """Refresh the Review surfaces after the mapping record changed."""
        self.__dict__.get("_published_review_target_cache", {}).clear()
        review_page = self.analysis_workspace.aoi_review_page
        current_recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        recording_id = (
            self.__dict__.pop("_page7_publishing_recording_id", "") or current_recording_id
        )
        is_current = recording_id == current_recording_id
        if is_current:
            # Staged edits live only in the new version. Staying on its parent
            # would hide them and start the next edit on a second branch.
            review_page.apply_review_published(result)
        review_page.set_review_publishing(False)
        if recording_id:
            # The published pointer moved, so the cached lineage must be
            # re-read instead of serving the pre-publish graph.
            self._page7_review_version_history_by_recording.pop(recording_id, None)
            if is_current:
                self._load_page7_review_version_history(recording_id)
            for page_name in ("aoi_page", "aoi_review_page", "epoch_labeling_page", "gps_epoch_page", "epoch_review_page"):
                page = getattr(self.analysis_workspace, page_name, None)
                marker = getattr(page, "mark_recording_mapping_published", None)
                if callable(marker):
                    marker(recording_id)
        refresh_overview = getattr(self, "_refresh_overview", None)
        if callable(refresh_overview):
            refresh_overview()
        self._load_page7_review_session_summary()

    def _withdraw_page7_review_draft(self, draft_id: str) -> None:
        """Withdraw one draft without changing the effective mapping."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id or not str(draft_id or "").strip():
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Deleting pending revision"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Removing it from the pending queue; the current effective mapping does not change."),
        )
        self.review_controller.withdraw_review_draft(
            context.project_id,
            recording_id,
            str(draft_id).strip(),
        )

    def _retry_page7_review_draft(self, draft_id: str) -> None:
        """Clear a failed/cancelled draft error and leave it executable."""
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id or not str(draft_id or "").strip():
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Preparing retry"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Clearing the previous failure/cancellation diagnostics; the next run re-checks the parent head."),
        )
        self.review_controller.retry_review_draft(
            context.project_id,
            recording_id,
            str(draft_id).strip(),
        )

    def _on_page7_review_draft_created(self, draft) -> None:
        """Add a created draft to the visible Page7 pending queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        status = str(getattr(draft, "status", "") or "").lower()
        if (
            _is_page7_executable_review_draft(draft)
            and status in {"draft", "pending", "interrupted", "failed", "cancelled"}
            and draft_id not in pending
        ):
            pending.append(draft_id)
        draft_reference = getattr(draft, "reference", None)
        draft_reference_id = str(
            getattr(draft_reference, "reference_id", "") or ""
        ).strip()
        cached_reference = self._page7_review_references.get(recording_id)
        if (
            draft_reference_id
            and str(getattr(cached_reference, "reference_id", "") or "").strip()
            == draft_reference_id
        ):
            # The durable draft is now the source of truth for this reference;
            # never leave a recording-level singleton cache that can be
            # restored into a later fixation session.
            self._page7_review_references.pop(recording_id, None)
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            if not _is_page7_executable_review_draft(draft):
                # A staged fixation decision is settled by the recording-level
                # publish, so it never appears in the pending queue UI.
                review_page.set_review_revision_status(
                    QCoreApplication.translate("AoiReviewFlowMixin", "Manual confirmation recorded (staged)"),
                    QCoreApplication.translate("AoiReviewFlowMixin", "The confirmation is staged; click “Confirm review complete” to create one new version."),
                )
                return
            review_page.upsert_pending_review_draft(draft)
            current_reference = review_page.review_reference
            current_reference_id = str(
                getattr(current_reference, "reference_id", "") or ""
            ).strip()
            if draft_reference_id and current_reference_id == draft_reference_id:
                # The immutable reference is now owned by this durable draft.
                # Clear only the active UI/controller session so the same AOI
                # can immediately start another independent remapping.
                self._page7_review_references.pop(recording_id, None)
                self.aoi_controller.discard_aoi_edit()
                review_page.reset_review_reference_session()
            operation = str(getattr(draft, "operation", "") or "").strip().upper()
            if operation == "MARK_NON_FIXATION":
                hint = (
                    QCoreApplication.translate("AoiReviewFlowMixin", "Added {pending} revision(s); this one removes the AOI hit attribution while keeping source fixation counts/durations. Click “Apply revisions” to create a new mapping version.").format(pending=len(pending))
                )
            else:
                hint = (
                    QCoreApplication.translate("AoiReviewFlowMixin", "Added {pending} revision(s); click “Apply revisions” to create a new mapping version.").format(pending=len(pending))
                )
            review_page.set_review_revision_status(QCoreApplication.translate("AoiReviewFlowMixin", "Pending revision staged"), hint)

    def _on_page7_review_draft_withdrawn(self, draft) -> None:
        """Remove a withdrawn draft from the active Review queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.get(recording_id, [])
        self._page7_review_pending_draft_ids[recording_id] = [
            item for item in pending if item != draft_id
        ]
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page.remove_pending_review_drafts((draft_id,))
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Pending revision deleted"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The revision was removed from the pending queue; the original mapping and the current effective version are unchanged."),
            )

    def _on_page7_review_draft_retried(self, draft) -> None:
        """Put a retried draft back into the active Review queue."""
        recording_id = str(getattr(draft, "recording_id", "") or "")
        draft_id = str(getattr(draft, "draft_id", "") or "")
        if not recording_id or not draft_id:
            return
        self._page7_review_drafts_by_recording.setdefault(recording_id, {})[draft_id] = draft
        pending = self._page7_review_pending_draft_ids.setdefault(recording_id, [])
        if _is_page7_executable_review_draft(draft) and draft_id not in pending:
            pending.append(draft_id)
        review_page = self.analysis_workspace.aoi_review_page
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            if _is_page7_executable_review_draft(draft):
                review_page.upsert_pending_review_draft(draft)
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Revision returned to the pending queue"),
                QCoreApplication.translate("AoiReviewFlowMixin", "You can click “Run pending revisions” again; the run re-checks the current branch head."),
            )

    def _on_page7_review_drafts_loaded(self, drafts) -> None:
        """Restore pending Page7 drafts after entering a recording."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if not recording_id:
            return
        self._on_page7_review_drafts_loaded_for_recording(recording_id, drafts)

    def _on_page7_review_drafts_loaded_for_recording(
        self,
        recording_id: str,
        drafts,
    ) -> None:
        """Cache one recording's drafts without changing the active recording."""
        recording_id = str(recording_id or "").strip()
        if not recording_id:
            return
        review_page = self.analysis_workspace.aoi_review_page
        all_drafts = tuple(drafts or ())
        self._page7_review_drafts_by_recording[recording_id] = {
            str(getattr(item, "draft_id", "") or ""): item
            for item in all_drafts
            if str(getattr(item, "draft_id", "") or "")
        }
        pending = [
            str(getattr(item, "draft_id", "") or "")
            for item in all_drafts
            if _is_page7_executable_review_draft(item)
            and str(getattr(item, "status", "") or "").lower()
            in {"draft", "pending", "interrupted", "failed", "cancelled"}
            and str(getattr(item, "draft_id", "") or "")
        ]
        self._page7_review_pending_draft_ids[recording_id] = list(dict.fromkeys(pending))
        if str(getattr(review_page, "_page6_current_recording_id", "") or "") == recording_id:
            review_page.set_pending_review_drafts(
                tuple(item for item in all_drafts if _is_page7_executable_review_draft(item))
            )
            review_page.set_pending_review_draft_count(len(pending))

    def _review_page_is_visible(self) -> bool:
        """Return whether the AOI Review page is the workspace's current page."""
        workspace = getattr(self, "analysis_workspace", None)
        stack = getattr(workspace, "stack", None)
        review_page = getattr(workspace, "aoi_review_page", None)
        if stack is None or review_page is None:
            return False
        return stack.currentWidget() is review_page

    def _on_page7_review_version_history_loaded(self, history) -> None:
        """Cache version history and refresh the active immutable view."""
        recording_id = str(getattr(history, "recording_id", "") or "").strip()
        if not recording_id:
            return
        self._page7_review_version_history_by_recording[recording_id] = history
        review_page = self.analysis_workspace.aoi_review_page
        active_recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "")
            or getattr(review_page, "_review_fixation_load_recording_id", "")
            or ""
        ).strip()
        if active_recording_id != recording_id:
            return
        versions = tuple(getattr(history, "versions", ()) or ())
        head_version_id = str(
            getattr(history, "current_version_id", "") or ""
        ).strip()
        requested_run_id = str(
            getattr(history, "mapping_run_id", "") or ""
        ).strip()
        head = next(
            (
                version
                for version in versions
                if str(getattr(version, "version_id", "") or "").strip()
                == head_version_id
            ),
            None,
        )
        if (
            head is None
            or str(getattr(head, "mapping_run_id", "") or "").strip()
            != requested_run_id
        ):
            # Aggregate history may include older runs, but none of them can
            # become the parent for a confirmation against the requested run.
            # Reject before the panel's compatibility fallback sees the list.
            review_page.set_review_version_history(None)
            review_page.mark_review_version_history_failed()
            self._page7_review_version_history_by_recording.pop(recording_id, None)
            pending = self._pending_page7_fixation_commit
            if pending is not None and pending[0] == recording_id:
                self._pending_page7_fixation_commit = None
                self._pending_page7_fixation_commit_scope = None
                review_page.clear_fixation_review_saving()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "No mapping version available"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The selected mapping run has no review head to use as parent; the confirmation was not submitted. Reload the version history of this run and try again."),
            )
            return
        if not review_page.set_review_version_history(history):
            pinned_source_id = review_page.review_mapping_source_id(history)
            if pinned_source_id and not self._review_page_is_visible():
                # Selecting the pinned source switches the shared video source
                # and reloads the scene, so it must not run while Review is
                # hidden. The sub-page handler applies it on activation.
                self._pending_review_pinned_source[recording_id] = (
                    pinned_source_id,
                    history,
                )
                review_page.set_review_revision_status(
                    QCoreApplication.translate("AoiReviewFlowMixin", "Mapping version belongs to another data source"),
                    QCoreApplication.translate("AoiReviewFlowMixin", "This mapping version is based on another data source; the review page will show that version's video."),
                )
                log_event(
                    "aoi.review_mapping_source_deferred",
                    "Review deferred the mapping-pinned source until the Review page is visible",
                    level="INFO",
                    recording_id=recording_id,
                    mapping_run_id=getattr(history, "mapping_run_id", None),
                    analysis_source_id=pinned_source_id,
                )
                return
            self._apply_review_pinned_source(
                review_page,
                recording_id,
                history,
                pinned_source_id,
            )
            return
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Ready for review"),
            "",
            ready=True,
        )
        self._load_page7_review_fixations(recording_id)
        self._load_aoi_review_frame_data()
        self._flush_pending_page7_fixation_commit()

    def _apply_review_pinned_source(
        self,
        review_page,
        recording_id: str,
        history,
        pinned_source_id: str | None,
    ) -> None:
        """Select the mapping-pinned source or report that the version is queued."""
        if pinned_source_id and review_page.select_review_mapping_source(
            pinned_source_id
        ):
            log_event(
                "aoi.review_mapping_source_selected",
                "Review selected the immutable source pinned by its mapping version",
                level="INFO",
                recording_id=recording_id,
                mapping_run_id=getattr(history, "mapping_run_id", None),
                analysis_source_id=pinned_source_id,
            )
            return
        review_page.mark_review_version_history_failed()
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Mapping version does not match the current video source"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Cannot open the video source bound to this version; the confirmation was not submitted. Switch back to that source and try again."),
        )
        log_event(
            "aoi.review_version_history_queued",
            "Review version history is waiting for its matching source",
            level="INFO",
            recording_id=recording_id,
            mapping_run_id=getattr(history, "mapping_run_id", None),
            analysis_source_id=pinned_source_id,
        )

    def _on_review_pinned_source_sub_page_changed(self, index: int) -> None:
        """Apply a deferred mapping-pinned Review source once Review is shown."""
        if index != AnalysisPage.AOI_REVIEW:
            return
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        pending = self._pending_review_pinned_source.pop(recording_id, None)
        if pending is not None:
            pinned_source_id, history = pending
            self._apply_review_pinned_source(
                review_page,
                recording_id,
                history,
                pinned_source_id,
            )
            return
        # A history queued while Review was visible may still be waiting for
        # its source; retry it now that the page is the active one again.
        retry = getattr(review_page, "retry_pending_review_mapping_source", None)
        if callable(retry):
            retry()

    def _flush_pending_page7_fixation_commit(self) -> None:
        """Replay a confirm that was queued while the lineage was loading."""
        pending = self._pending_page7_fixation_commit
        if pending is None:
            return
        recording_id, operation, target_aoi_id, fixation_id = pending
        review_page = self.analysis_workspace.aoi_review_page
        active_recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if (
            active_recording_id != recording_id
            or not review_page.review_recording_available(recording_id)
        ):
            # The operator moved to another recording; the queued identity is
            # stale and dropping it is the safe outcome.
            self._pending_page7_fixation_commit = None
            self._pending_page7_fixation_commit_scope = None
            return
        pending_scope = self._pending_page7_fixation_commit_scope
        if pending_scope is not None:
            current_scope = self._page7_fixation_commit_scope(recording_id)
            selected_run_id = str(review_page.review_mapping_run_id or "").strip()
            if (
                current_scope != pending_scope
                or (
                    pending_scope[2]
                    and selected_run_id
                    and selected_run_id != pending_scope[2]
                )
            ):
                self._pending_page7_fixation_commit = None
                self._pending_page7_fixation_commit_scope = None
                review_page.set_review_revision_status(
                    QCoreApplication.translate("AoiReviewFlowMixin", "Confirmation not submitted"),
                    QCoreApplication.translate("AoiReviewFlowMixin", "The project, recording, mapping run or video source changed while waiting for the version history. Check the current fixation and submit again."),
                )
                return
        if (
            not review_page.review_head_version_id
            or not review_page.review_display_version_id
        ):
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "No mapping version available"),
                QCoreApplication.translate("AoiReviewFlowMixin", "The version history returned no usable parent version; the confirmation was not submitted. Reload the version history and try again."),
            )
            return
        self._pending_page7_fixation_commit = None
        self._pending_page7_fixation_commit_scope = None
        self._commit_page7_fixation_review(operation, target_aoi_id, fixation_id)

    def _on_page7_review_source_loaded(self, source) -> None:
        """Finish queued Review initialization after source/recording selection."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(source, "recording_id", "") or "").strip()
        if not recording_id:
            return
        if str(getattr(review_page, "_page6_current_recording_id", "") or "").strip() != recording_id:
            return
        # A source can reuse the same recording/run/version identifiers while
        # pointing at a different immutable video package.  Discard any range
        # reads from the previous source before warming this one.
        self.review_controller.invalidate_mapping_frame_prefetch()
        review_page._review_mapping_prefetch_key = None
        if not self._review_page_is_visible():
            return
        if (
            not review_page.review_version_context_loading
            and recording_id in self._page7_review_version_history_by_recording
        ):
            if not review_page.review_version_context_loaded:
                self._on_page7_review_version_history_loaded(
                    self._page7_review_version_history_by_recording[recording_id]
                )
            elif review_page.review_head_version_id:
                self._load_page7_review_fixations(recording_id)
                self._load_aoi_review_frame_data()

    def _prefetch_page7_review_current_fixation(self, _fixation=None) -> None:
        """Warm Review ranges after a snapshot or fixation transition only."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        context = self.project_context.current_context
        frame = (review_page.current_frame() if hasattr(review_page, "current_frame") else review_page.video_canvas.current_frame)
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if context is None or frame is None or not recording_id or not run_ids:
            return
        if review_page.review_recording_available(recording_id):
            self._prefetch_page7_review_mapping_frames(
                review_page,
                context.project_id,
                recording_id,
                run_ids,
                int(frame.frame_index),
            )

    def _prefetch_page7_review_first_mapped_fixation(self, review_page) -> bool:
        """Warm the first source-mapped fixation before playback starts.

        Review can receive its fixation index before the first decoded frame
        (and the shared player may initially be positioned near the preview
        seek point).  Warming only the current playhead then leaves the first
        mapped interval cold, so the video reaches it before its mask DTO is
        available.  The first fixation range is bounded by the controller's
        normal prefetch limit and remains source/version pinned.
        """
        context = self.project_context.current_context
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        run_ids = review_page.mapping_runs_for_recording(recording_id)
        if context is None or not recording_id or not run_ids:
            return False
        if not review_page.review_recording_available(recording_id):
            return False

        source_resolver = getattr(review_page, "analysis_source_id_for_recording", None)
        source_id = str(
            source_resolver(recording_id)
            if callable(source_resolver)
            else "original_scene"
        ).strip() or "original_scene"
        # Preserve the original-scene Review path.  This warm-up is needed for
        # source-pinned external mapping, where the first action frame can be
        # far from the shared video's initial decoder position.
        if source_id == "original_scene":
            return False

        fixations = tuple(getattr(review_page, "_review_fixations", ()) or ())
        normalized: list[tuple[int, int]] = []
        for fixation in fixations:
            try:
                start = int(getattr(fixation, "start_frame"))
                end = int(getattr(fixation, "end_frame"))
            except (AttributeError, TypeError, ValueError):
                continue
            start = max(0, start)
            normalized.append((start, max(start, end)))
        if not normalized:
            return False
        first_start, first_end = min(normalized, key=lambda item: (item[0], item[1]))
        max_frames = min(
            self.review_controller._MAPPING_PREFETCH_MAX_FRAMES,
            max(1, first_end - first_start + 1),
        )
        current_frame = getattr(
            getattr(review_page, "video_canvas", None), "current_frame", None
        )
        desired_frame = getattr(current_frame, "frame_index", None)
        if desired_frame is not None:
            try:
                desired_frame = int(desired_frame)
            except (TypeError, ValueError):
                desired_frame = None
        kwargs = {
            "max_frames": max_frames,
            "analysis_source_id": source_id,
        }
        if desired_frame is not None and first_start <= desired_frame <= first_end:
            kwargs["desired_frame_index"] = desired_frame
        version_id = review_page.review_display_version_id
        if version_id:
            return bool(
                self.review_controller.prefetch_mapping_frame_data_for_version_range_async(
                    context.project_id,
                    recording_id,
                    version_id,
                    first_start,
                    first_end,
                    **kwargs,
                )
            )
        return bool(
            self.review_controller.prefetch_mapping_frame_data_range_async(
                context.project_id,
                recording_id,
                run_ids,
                first_start,
                first_end,
                **kwargs,
            )
        )

    def _refresh_page7_review_overlay_after_fixations(self, _fixations) -> None:
        """Rebind the visible frame after a versioned fixation snapshot lands.

        A Review child keeps the same mapping run as its parent.  The video
        controller can therefore deliver a frame before the versioned
        fixation index finishes loading.  Re-requesting the current frame at
        this boundary prevents the old/empty payload from winning the paint
        race after a remapping batch completes.
        """
        snapshot = tuple(_fixations or ())
        previous = getattr(self, "_page7_overlay_fixations", ())
        if snapshot and len(previous) == len(snapshot) and all(a is b for a, b in zip(previous, snapshot)):
            # The same cached snapshot re-sent by an Epoch page: the frame is
            # already bound to it.
            return
        self._page7_overlay_fixations = snapshot
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ).strip()
        if recording_id and review_page.review_recording_available(recording_id):
            self._load_aoi_review_frame_data()
            self._prefetch_page7_review_first_mapped_fixation(review_page)
            self._prefetch_page7_review_current_fixation()

    def _on_page7_review_version_selected(self, version_id: str) -> None:
        """Switch the displayed version without changing the published pointer."""
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "").strip()
        history = self._page7_review_version_history_by_recording.get(recording_id)
        normalized_version_id = str(version_id or "").strip()
        valid_ids = {
            str(getattr(version, "version_id", "") or "").strip()
            for version in tuple(getattr(history, "versions", ()) or ())
        }
        if not recording_id or normalized_version_id not in valid_ids:
            return
        review_page.set_review_display_version(normalized_version_id)
        self._load_page7_review_fixations(recording_id)
        self._load_aoi_review_frame_data()
        is_current = normalized_version_id == str(
            getattr(history, "current_version_id", "") or ""
        )
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Current version") if is_current else QCoreApplication.translate("AoiReviewFlowMixin", "Revisable earlier version"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Switched the displayed version; it is an immutable parent, so new review revisions create later versions without overwriting history.")
            if not is_current
            else QCoreApplication.translate("AoiReviewFlowMixin", "Current effective branch head; you can keep creating review revisions on a paused fixation."),
        )

    def _delete_page7_review_version(self, recording_id: str, version_id: str) -> None:
        context = self.project_context.current_context if self.project_context else None
        project_id = str(getattr(context, "project_id", "") or "default")
        self.review_controller.delete_mapping_version(project_id, recording_id, version_id)

    def _on_page7_mapping_version_deleted(self, recording_id: str, version_id: str) -> None:
        self.__dict__.get("_published_review_target_cache", {}).clear()
        self._page7_review_version_history_by_recording.pop(recording_id, None)
        review_page = self.analysis_workspace.aoi_review_page
        if hasattr(review_page, "on_mapping_version_deleted"):
            review_page.on_mapping_version_deleted(recording_id, version_id)
        context = self.project_context.current_context if self.project_context else None
        project_id = str(getattr(context, "project_id", "") or "default")
        source_id = review_page.analysis_source_id_for_recording(recording_id)
        try:
            runs = self.review_controller.review_port.list_mapping_runs(project_id, recording_id, source_id)
            review_page.set_mapping_runs(recording_id, runs)
        except Exception:
            pass
        self._load_page7_review_version_history(recording_id)

    def _execute_page7_pending_reviews(self) -> None:
        """Execute pending edits in immutable parent-version/branch groups.

        A Review draft freezes the version and branch it was reviewed against.
        Combining drafts from two parents in one batch is intentionally
        rejected by V01, so the UI must preserve that boundary instead of
        treating a recording-wide pending list as one executable operation.
        """
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        recording_id = str(getattr(review_page, "_page6_current_recording_id", "") or "")
        if context is None or not recording_id:
            return
        # The pending queue is durable, while a SAM2 candidate/reference can
        # still be only page-local state.  Never let an older UNASSIGN draft
        # make the execute action silently discard the current REBUILD intent.
        # Keep this guard in Bootstrap as well as the button state so direct
        # signal calls and races with asynchronous SAM2 callbacks are safe.
        execution_block_reason = getattr(review_page, "review_execution_block_reason", None)
        if execution_block_reason:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Cannot run review revisions"),
                QCoreApplication.translate("AoiReviewFlowMixin", "{execution_block_reason} Other staged revisions stay in the queue.").format(execution_block_reason=execution_block_reason),
            )
            return
        if self._page7_review_batch_creating_group is not None or self._page7_review_batch_queue:
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Review batch running"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Pending revisions are being created or run; wait for the current batch to finish."),
            )
            return

        groups: dict[tuple[str, str, str], list[str]] = {}
        for current_recording_id, pending_ids in self._page7_review_pending_draft_ids.items():
            cached_drafts = self._page7_review_drafts_by_recording.get(
                current_recording_id, {}
            )
            for draft_id in pending_ids:
                draft = cached_drafts.get(draft_id)
                if draft is None:
                    continue
                # Older UNASSIGN/REBUILD rows can still be present in the
                # persisted cache for audit history, but Page7 must never
                # turn them into a new executable batch.
                if not _is_page7_executable_review_draft(draft):
                    continue
                parent_version_id = str(
                    getattr(draft, "parent_version_id", "") or ""
                ).strip()
                branch_id = str(getattr(draft, "branch_id", "") or "").strip()
                if not parent_version_id or not branch_id:
                    continue
                groups.setdefault(
                    (str(current_recording_id), parent_version_id, branch_id), []
                ).append(str(draft_id))
        if not groups:
            review_page.set_review_revision_status(QCoreApplication.translate("AoiReviewFlowMixin", "No pending revisions"), QCoreApplication.translate("AoiReviewFlowMixin", "Stage a review decision on a paused fixation first."))
            return

        # Start with the version currently being inspected, then proceed in a
        # deterministic order.  Each group produces one child version and can
        # therefore report its own progress rather than failing before work
        # ever reaches the worker.
        selected_version_id = str(review_page.review_display_version_id or "")
        ordered_groups = sorted(
            groups.items(),
            key=lambda item: (
                item[0][0] != recording_id,
                item[0][1] != selected_version_id,
                item[0],
                item[0][1],
                item[0][2],
            ),
        )
        self._page7_review_batch_queue = [
            {
                "recording_id": group_key[0],
                "parent_version_id": group_key[1],
                "branch_id": group_key[2],
                "draft_ids": tuple(draft_ids),
            }
            for group_key, draft_ids in ordered_groups
        ]
        self._start_next_page7_review_batch()

    def _start_next_page7_review_batch(self) -> None:
        """Create the next compatible Review batch and show immediate feedback."""
        if self._page7_review_batch_creating_group is not None:
            return
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        if context is None or not self._page7_review_batch_queue:
            return
        group = self._page7_review_batch_queue[0]
        draft_ids = tuple(group["draft_ids"])
        if not draft_ids:
            self._page7_review_batch_queue.pop(0)
            self._start_next_page7_review_batch()
            return
        self._page7_review_batch_creating_group = group
        review_page.set_review_batch_running(True)
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Creating review batch"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Freezing {draft_ids} revision(s) of {value} (parent version {value2}).").format(value=group['recording_id'], draft_ids=len(draft_ids), value2=group['parent_version_id']),
        )
        self.review_controller.create_review_batch(
            context.project_id,
            draft_ids,
            publish_for_statistics=True,
            idempotency_key=(
                "page7-review:"
                f"{group['recording_id']}:{group['parent_version_id']}:"
                f"{group['branch_id']}:{','.join(draft_ids)}"
            ),
        )

    def _on_page7_review_batch_created(self, batch) -> None:
        context = self.project_context.current_context
        review_page = self.analysis_workspace.aoi_review_page
        batch_id = str(getattr(batch, "batch_id", "") or "")
        group = self._page7_review_batch_creating_group
        if context is None or group is None or not batch_id:
            return
        if self._page7_review_batch_queue and self._page7_review_batch_queue[0] is group:
            self._page7_review_batch_queue.pop(0)
        self._page7_review_batch_creating_group = None
        recording_id = str(group["recording_id"])
        pending_recordings = {
            draft_id: recording_id for draft_id in tuple(group["draft_ids"])
        }
        self._page7_review_batch_draft_recordings[batch_id] = pending_recordings
        recording_order = tuple(dict.fromkeys(pending_recordings.values()))
        active_recording = (
            recording_id if recording_id in recording_order else recording_order[0]
        )
        self._page7_review_batch_active_recording[batch_id] = active_recording
        self._page7_review_batch_ids[active_recording] = batch_id
        review_page.set_review_batch_running(True)
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Review batch running"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Processing {active_recording}; each recording uses its own branch head as parent, the original mapping is not overwritten.").format(active_recording=active_recording),
        )
        self.review_controller.execute_review_batch(
            context.project_id,
            active_recording,
            batch_id,
            created_by="reviewer",
        )

    def _on_page7_review_batch_creation_failed(self, error: object) -> None:
        """Release the optimistic progress card when synchronous creation fails."""
        if self._page7_review_batch_creating_group is None:
            return
        self._page7_review_batch_creating_group = None
        # Keep every persisted draft in its queue.  The user can correct or
        # delete the incompatible item and explicitly retry; silently moving
        # on would hide the failed group behind later child versions.
        self._page7_review_batch_queue.clear()
        review_page = self.analysis_workspace.aoi_review_page
        message = str(
            getattr(error, "message", "")
            or getattr(error, "title", "")
            or QCoreApplication.translate("AoiReviewFlowMixin", "Check the pending revisions and try again.")
        )
        review_page.set_review_batch_running(False)
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Creating the review batch failed"),
            QCoreApplication.translate("AoiReviewFlowMixin", "{message}; pending items are kept and can be adjusted and run again.").format(message=message),
        )

    def _on_page7_review_batch_finished(self, result) -> None:
        review_page = self.analysis_workspace.aoi_review_page
        review_page.set_review_batch_running(False)
        batch = getattr(result, "batch", None)
        batch_id = str(getattr(batch, "batch_id", "") or "")
        recording_id = self._page7_review_batch_active_recording.get(batch_id) or str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        )
        status = str(getattr(batch, "status", "") or "").lower()
        draft_recordings = self._page7_review_batch_draft_recordings.get(batch_id, {})
        item_statuses = dict(getattr(batch, "item_statuses", ()) or ())
        committed = dict(getattr(batch, "committed_version_ids", ()) or ())
        for draft_id, draft_recording_id in draft_recordings.items():
            if item_statuses.get(draft_id) == "completed":
                pending = self._page7_review_pending_draft_ids.get(draft_recording_id, [])
                self._page7_review_pending_draft_ids[draft_recording_id] = [
                    item for item in pending if item != draft_id
                ]
                self._page7_review_drafts_by_recording.get(draft_recording_id, {}).pop(
                    draft_id, None
                )
                if str(
                    getattr(review_page, "_page6_current_recording_id", "") or ""
                ) == draft_recording_id:
                    review_page.remove_pending_review_drafts((draft_id,))

        remaining_recordings = tuple(
            current_recording_id
            for current_recording_id in dict.fromkeys(draft_recordings.values())
            if current_recording_id not in committed
        )
        if status == "partial" and remaining_recordings:
            next_recording = remaining_recordings[0]
            self._page7_review_batch_active_recording[batch_id] = next_recording
            self._page7_review_batch_ids[next_recording] = batch_id
            review_page.set_review_batch_running(True)
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Review batch partly completed"),
                QCoreApplication.translate("AoiReviewFlowMixin", "{recording_id} submitted; continuing with {next_recording}. Failed items can be retried separately.").format(recording_id=recording_id, next_recording=next_recording),
            )
            context = self.project_context.current_context
            if context is not None:
                self.review_controller.execute_review_batch(
                    context.project_id,
                    next_recording,
                    batch_id,
                    created_by="reviewer",
                )
            return
        if status != "completed":
            context = self.project_context.current_context
            if context is not None:
                self._load_page7_review_drafts_for_project()
            review_page.set_review_revision_status(
                QCoreApplication.translate("AoiReviewFlowMixin", "Review batch not completed"),
                QCoreApplication.translate("AoiReviewFlowMixin", "Batch status: {value}; drafts are kept. Check the log and try again.").format(value=status or 'unknown'),
            )
            return
        if recording_id:
            review_page.set_pending_review_draft_count(
                len(self._page7_review_pending_draft_ids.get(recording_id, ()))
            )
        versions = tuple(getattr(result, "versions", ()) or ())
        current_version = versions[-1] if versions else None
        page_is_active_recording = str(
            getattr(review_page, "_page6_current_recording_id", "") or ""
        ) == recording_id
        if current_version is not None and page_is_active_recording:
            review_page.set_review_display_version(current_version.version_id)
            self._load_page7_review_version_history(recording_id)
            # The child version may change assignment membership. Refresh the
            # complete fixation index before repainting the current frame so
            # the timeline cannot continue to show the parent AOI bars.
            self._load_page7_review_fixations(recording_id)
            version_label = f"{current_version.version_id} (v{current_version.version_number})"
        else:
            version_label = QCoreApplication.translate("AoiReviewFlowMixin", "new version")
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Review revisions submitted"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Created {version_label}; unlinking keeps mask/semantics/fixation, and the view refreshes to the effective result.").format(version_label=version_label),
        )
        if page_is_active_recording:
            self._load_aoi_review_frame_data()
        if self._page7_review_batch_queue:
            self._start_next_page7_review_batch()

    def _on_page7_review_batch_cancelled(self, _task_id: str) -> None:
        review_page = self.analysis_workspace.aoi_review_page
        review_page.set_review_batch_running(False)
        context = self.project_context.current_context
        if context is not None:
            self._load_page7_review_drafts_for_project()
        review_page.set_review_revision_status(
            QCoreApplication.translate("AoiReviewFlowMixin", "Review revisions cancelled"),
            QCoreApplication.translate("AoiReviewFlowMixin", "Inference stopped; no child version was submitted. Pending drafts are kept and can be retried later."),
        )

    def _refresh_aoi_review_mapping_availability(self) -> None:
        """Re-read persisted mapping runs when the AOI Review page opens.

        Mapping artifacts are written by a long-running worker and can become
        visible just after the analysis context snapshot was read.  Review is
        therefore refreshed independently of AOI Define's controller state;
        this keeps the refresh read-only and avoids the Define dirty guard,
        library reload, and video reload side effects.
        """
        context = self.project_context.current_context
        if context is None or not context.project_id:
            return
        review_port = self.review_port
        list_mapping_runs = getattr(review_port, "list_mapping_runs", None)
        if not callable(list_mapping_runs):
            return

        choices = self._analysis_recording_choices
        if not choices:
            choices = tuple(
                getattr(
                    self.analysis_workspace.aoi_review_page,
                    "_recording_choices",
                    (),
                )
            )
        recording_ids = tuple(
            str(getattr(choice, "recording_id", "") or "").strip()
            for choice in choices
        )
        recording_ids = tuple(
            recording_id for recording_id in recording_ids if recording_id
        )
        if not recording_ids or self._review_mapping_refresh_task_id is not None:
            return

        project_id = str(context.project_id)
        context_generation = self._analysis_context_generation
        review_page = self.analysis_workspace.aoi_review_page
        self.analysis_workspace.aoi_page.set_mapping_availability_state(
            MappingAvailabilityState.LOADING
        )
        review_page.set_mapping_availability_state(MappingAvailabilityState.LOADING)
        # Capture the immutable selector values on the Qt thread before the
        # read worker starts.  The worker then asks the Review port for only
        # mapping runs belonging to each selected source; it never falls back
        # to a mixed recording-level run list for an external video.
        def _get_page_source_id(rec_id: str) -> str:
            source = self._page_analysis_source_id(review_page, rec_id)
            if source == "original_scene":
                aoi_source = self._page_analysis_source_id(
                    self.analysis_workspace.aoi_page, rec_id
                )
                if aoi_source != "original_scene":
                    source = aoi_source
            return source

        source_ids_by_recording = {
            recording_id: _get_page_source_id(recording_id)
            for recording_id in recording_ids
        }
        self._review_mapping_refresh_generation += 1
        refresh_generation = self._review_mapping_refresh_generation
        task_id = f"aoi_review_mapping_refresh_{uuid4().hex}"
        self._review_mapping_refresh_task_id = task_id

        def _read_mapping_runs():
            mapping_runs_by_recording = {}
            failures = []
            for recording_id in recording_ids:
                try:
                    source_id = source_ids_by_recording.get(recording_id, "original_scene")
                    runs = ()
                    try:
                        runs = tuple(
                            list_mapping_runs(project_id, recording_id, source_id)
                        )
                    except TypeError as error:
                        if (
                            source_id != "original_scene"
                            or (
                                "analysis_source_id" not in str(error)
                                and "positional" not in str(error)
                            )
                        ):
                            raise
                        runs = tuple(
                            list_mapping_runs(project_id, recording_id)
                        )
                    if not runs:
                        try:
                            unscoped = tuple(
                                list_mapping_runs(project_id, recording_id, None)
                            )
                            if unscoped:
                                runs = unscoped
                        except Exception:
                            pass
                    mapping_runs_by_recording[recording_id] = runs
                except Exception as error:
                    failures.append((recording_id, error))
            return mapping_runs_by_recording, tuple(failures)

        def _is_current() -> bool:
            current = self.project_context.current_context
            return bool(
                refresh_generation == self._review_mapping_refresh_generation
                and context_generation == self._analysis_context_generation
                and current is not None
                and current.project_id == project_id
            )

        def _mapping_runs_loaded(_task_id: str, result) -> None:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            if not _is_current():
                return

            mapping_runs_by_recording, failures = result
            mapping_runs_by_recording = dict(mapping_runs_by_recording)
            review_page = self.analysis_workspace.aoi_review_page
            for failed_recording_id, error in failures:
                previous_runs = review_page.mapping_runs_for_recording(
                    failed_recording_id
                )
                if previous_runs:
                    mapping_runs_by_recording[failed_recording_id] = previous_runs
                log_event(
                    "analysis.mapping_runs_refresh_skipped",
                    "Mapping run refresh unavailable for recording",
                    level="WARNING",
                    project_id=project_id,
                    recording_id=failed_recording_id,
                    error=error,
                )

            # If every read failed, preserve the current Review state rather
            # than replacing it with an empty registry.
            if failures and not any(mapping_runs_by_recording.values()):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(MappingAvailabilityState.ERROR)
                return

            self.analysis_workspace.aoi_page.set_mapping_runs_by_recording(
                mapping_runs_by_recording
            )
            review_page.set_mapping_runs_by_recording(mapping_runs_by_recording)
            if failures and not any(mapping_runs_by_recording.values()):
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
            current_recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            )
            # If Review was opened while its previous availability snapshot
            # was empty, the disabled-row guard may have cleared the page's
            # selection.  The project context is still the authoritative
            # active recording, so restore it once the fresh mapping snapshot
            # proves that it is eligible.
            active_recording_id = current_recording_id or str(
                getattr(context, "recording_id", "") or ""
            )
            self._load_page7_review_drafts_for_project(
                tuple(
                    recording_id
                    for recording_id, run_ids in mapping_runs_by_recording.items()
                    if run_ids
                )
            )
            if active_recording_id and review_page.review_recording_available(
                active_recording_id
            ):
                # A mapping can finish while Review is already open.  Refresh
                # the fixation index as well as the version history so the
                # timeline and paused-frame operation card become actionable
                # without requiring a second recording click.
                self._load_aoi_review_recording(active_recording_id)
            self._load_aoi_review_frame_data()
            log_event(
                "analysis.mapping_runs_refreshed",
                "AOI Review mapping availability refreshed",
                level="INFO",
                project_id=project_id,
                recording_count=len(recording_ids),
                mapped_recording_count=sum(
                    bool(run_ids) for run_ids in mapping_runs_by_recording.values()
                ),
                failed_recording_count=len(failures),
            )

        def _mapping_runs_refresh_failed(_task_id: str, error) -> None:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            if _is_current():
                self.analysis_workspace.aoi_page.set_mapping_availability_state(
                    MappingAvailabilityState.ERROR
                )
                review_page.set_mapping_availability_state(MappingAvailabilityState.ERROR)
                log_event(
                    "analysis.mapping_runs_refresh_failed",
                    "AOI Review mapping availability refresh failed",
                    level="WARNING",
                    project_id=project_id,
                    error=error,
                )

        try:
            self.task_runner.submit(
                _read_mapping_runs,
                task_id=task_id,
                on_succeeded=_mapping_runs_loaded,
                on_failed=_mapping_runs_refresh_failed,
            )
        except Exception:
            if self._review_mapping_refresh_task_id == task_id:
                self._review_mapping_refresh_task_id = None
            raise

    def _set_aoi_review_frame_presentation(self, presentation) -> None:
        """Paint AOI Review frames only while its analysis page is visible."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_REVIEW
        ):
            review_page = self.analysis_workspace.aoi_review_page
            review_page.set_frame_presentation(presentation)
            if self._recording_load_perf.enabled:
                self._record_recording_frame_milestone(
                    "aoi_review",
                    self.aoi_frame_controller.source,
                    presentation,
                    presented=True,
                )
            # A warmed DTO is identity-checked against the active source,
            # version, recording and decoded frame and can therefore be
            # reapplied synchronously after the canvas reset in
            # ``set_frame_presentation``.  This closes the one-turn blank
            # overlay gap without retaining an older frame's mask.
            context = self.project_context.current_context
            frame = getattr(presentation, "frame", None)
            recording_id = str(
                getattr(review_page, "_page6_current_recording_id", "") or ""
            ).strip()
            frame_index = getattr(frame, "frame_index", None)
            if context is not None and recording_id and frame_index is not None:
                source_id = review_page.analysis_source_id_for_recording(recording_id)
                run_ids = review_page.mapping_runs_for_recording(recording_id)
                version_id = review_page.review_display_version_id
                if version_id:
                    cached = self.review_controller.get_cached_mapping_frame_data_for_version(
                        context.project_id,
                        recording_id,
                        int(frame_index),
                        version_id=version_id,
                        analysis_source_id=source_id,
                    )
                else:
                    cached = self.review_controller.get_cached_mapping_frame_data_for_compat(
                        context.project_id,
                        recording_id,
                        run_ids,
                        int(frame_index),
                        analysis_source_id=source_id,
                    )
                if cached is not None:
                    review_page.set_mapping_frame_data(cached)

    def _request_aoi_review_thumbnails(self, frame_indices) -> None:
        """Keep Review filmstrip work scoped to the visible Review page."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_REVIEW
        ):
            self.aoi_frame_controller.request_thumbnail_frames(frame_indices)
            return
        # Clearing the controller's remembered request prevents a later
        # Event Detection pause from unexpectedly restarting Review thumbnail
        # decoding after the user has left the Review page.
        self.aoi_frame_controller.request_thumbnail_frames(())

    def _set_aoi_review_thumbnail_frames(self, frames) -> None:
        """Do not repaint the hidden AOI Review filmstrip during playback."""
        if (
            self.router.current_route is PrimaryRoute.ANALYSIS
            and self.analysis_workspace.stack.currentIndex() == AnalysisPage.AOI_REVIEW
        ):
            self.analysis_workspace.aoi_review_page.set_review_thumbnail_frames(
                frames
            )
