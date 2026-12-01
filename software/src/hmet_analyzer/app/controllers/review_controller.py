"""Review Controller for Gaze/Event Overlay and Timeline Synchronization."""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from time import monotonic

from PySide6.QtCore import QTimer, QObject, Signal

from hmet_analyzer.application.dto.review import (
    EditedSeedMaskView,
    FixationReviewCommitRequest,
    MappingFrameDataView,
    MappingBranchView,
    MappingVersionView,
    PublishReviewSessionRequest,
    RecomputeResultView,
    ReviewSummaryView,
    ReviewVersionHistoryView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.dto.review import ReviewContextView
from hmet_analyzer.application.ports.review_port import ReviewPort


class ReviewController(QObject):
    """Controller orchestrating Review Workspace data loads and hover timestamp sync."""

    # A playing video can deliver more frames than can be usefully painted by
    # a Qt widget.  Keep overlay disk reads bounded to this cadence; paused and
    # explicit seek requests bypass the cadence and remain exact.
    _PLAYBACK_MAPPING_FRAME_INTERVAL_MS = 50
    _MAPPING_PREFETCH_MAX_FRAMES = 48
    # Prefetch is deliberately kept below the visible frame reader budget.
    # The Review page shares the application task runner with video/source
    # work, so submitting one task per fixation frame can otherwise delay the
    # exact frame requested by a pause or seek.
    _MAPPING_PREFETCH_MAX_INFLIGHT = 4
    _MAPPING_PREFETCH_MAX_QUEUE = 64
    _MAPPING_PREFETCH_MAX_BATCH_INFLIGHT = 2

    gaze_batch_loaded = Signal(list)    # list[GazeSampleView]
    events_loaded = Signal(list)        # list[EventItemView]
    # Same payload as ``events_loaded`` plus the load's request context
    # (project_id, recording_id, requested run id — "" when the port default
    # was requested).  ``EventItemView`` rows carry no run ownership, so
    # consumers that must reject foreign-run responses (AOI Page6 swim
    # lanes) subscribe to this variant instead of guessing from the payload.
    events_loaded_with_context = Signal(str, str, str, list)
    mapping_runs_loaded = Signal(list)  # list[str]
    review_context_loaded = Signal(object)  # ReviewContextView
    issue_updated = Signal(object)
    correction_created = Signal(object)
    correction_deleted = Signal(str)
    seed_preview_loaded = Signal(object)
    seed_accepted = Signal(str)
    version_approved = Signal(object)
    mapping_version_deleted = Signal(str, str)  # recording_id, version_id
    recompute_started = Signal(str)
    recompute_progress = Signal(object)
    recompute_finished = Signal(object)
    recompute_cancelled = Signal(str)
    mapping_masks_loaded = Signal(object)  # list[MappingMaskView]
    mapping_frame_data_loaded = Signal(object)  # MappingFrameDataView
    review_fixation_context_loaded = Signal(object)  # ReviewFixationContextView
    review_fixations_loaded = Signal(list)  # list[ReviewFixationView]
    review_version_history_loaded = Signal(object)  # ReviewVersionHistoryView
    review_drafts_loaded = Signal(list)  # list[ReviewDraftView]
    review_drafts_loaded_for_recording = Signal(str, list)  # recording_id, list[ReviewDraftView]
    review_draft_created = Signal(object)  # ReviewDraftView
    review_draft_withdrawn = Signal(object)  # ReviewDraftView
    review_draft_retried = Signal(object)  # ReviewDraftView
    review_batch_created = Signal(object)  # ReviewBatchView
    review_batch_creation_failed = Signal(object)  # UserError
    review_batch_finished = Signal(object)  # ReviewBatchResultView
    review_batch_progress = Signal(object)  # ReviewBatchProgressView
    review_batch_cancelled = Signal(str)
    review_reference_saved = Signal(object)  # ReviewReferenceView
    review_fixation_commit_finished = Signal(object)  # FixationReviewCommitResult
    review_session_summary_loaded = Signal(object)  # ReviewSessionSummaryView
    review_session_published = Signal(object)  # PublishReviewSessionResult
    review_session_publish_failed = Signal(object)  # UserError, whatever its code
    timestamp_hovered = Signal(float)   # timestamp_ms
    error_occurred = Signal(object)     # UserError

    def __init__(self, review_port: ReviewPort, task_runner=None, cancellation_factory=None) -> None:
        super().__init__()
        self.review_port = review_port
        self._current_timestamp_ms: float = 0.0
        self._task_runner = task_runner
        self._cancellation_factory = cancellation_factory
        self._recompute_handle = None
        self._recompute_task_id: str | None = None
        self._review_batch_handle = None
        self._review_batch_task_id: str | None = None
        self._mapping_mask_cache: dict[tuple[str, str, str, int], list[object]] = {}
        self._mapping_frame_data_cache: dict[tuple[str, str, tuple[str, ...], int], MappingFrameDataView] = {}
        self._mapping_frame_version_cache: dict[
            tuple[str, str, str, int], MappingFrameDataView
        ] = {}
        self._gaze_generation = 0
        self._events_generation = 0
        self._mapping_frame_generation = 0
        # Playback can emit frames faster than a persisted overlay can be
        # read.  Keep a single overlay read in flight and retain only the
        # newest requested frame; submitting one task per frame otherwise
        # makes stale PNG/CSV reads compete with the video decoder.
        self._mapping_frame_inflight_key: tuple[str, str, tuple[str, ...], int] | None = None
        self._mapping_frame_pending: tuple[
            str, str, tuple[str, ...], int
        ] | None = None
        self._mapping_frame_pending_getter = None
        self._mapping_frame_pending_playback = False
        self._mapping_frame_last_dispatch_at = 0.0
        self._mapping_frame_dispatch_timer: QTimer | None = None
        self._mapping_frame_version_generation = 0
        self._mapping_frame_version_inflight_key: tuple[str, str, str, int] | None = None
        self._mapping_frame_version_pending: tuple[str, str, str, int] | None = None
        self._mapping_frame_version_pending_getter = None
        self._mapping_frame_version_pending_playback = False
        self._mapping_frame_version_last_dispatch_at = 0.0
        self._mapping_frame_version_dispatch_timer: QTimer | None = None
        # Review fixation ranges are small enough to warm a bounded cache
        # ahead of playback.  These reads are independent from the visible
        # latest-wins request so a slow prefetch can never replace a paused
        # seek or invalidate the visible source/version generation.
        self._mapping_frame_prefetch_generation = 0
        self._mapping_frame_prefetch_scope: tuple[object, ...] | None = None
        self._mapping_frame_prefetch_inflight: set[tuple[object, ...]] = set()
        self._mapping_frame_prefetch_queue: deque[
            tuple[
                tuple[str, str, str, int]
                | tuple[str, str, tuple[str, ...], int],
                object,
                str | None,
                tuple[object, ...],
                int,
                str | None,
            ]
        ] = deque()
        self._mapping_frame_prefetch_queued: set[tuple[object, ...]] = set()
        self._mapping_frame_prefetch_dispatching = False
        self._mapping_frame_batch_inflight: set[tuple[object, ...]] = set()
        # A range warm-up is cache-only.  Keep the latest visible request so
        # a range that completes after the decoder tick may publish at most
        # that exact DTO; never emit every inactive frame in the range.
        self._mapping_frame_prefetch_desired: tuple[
            str, str, str, object, int
        ] | None = None
        self._review_context_generation = 0
        self._review_fixation_generation = 0
        self._review_fixation_request_key: tuple[object, ...] | None = None
        self._review_fixation_inflight_key: tuple[object, ...] | None = None
        self._review_fixations_cache: dict[tuple[object, ...], tuple[object, ...]] = {}
        # These writes may legitimately overlap: accepting the next SAM2
        # reference must not invalidate an already submitted REBUILD draft
        # (and vice versa).  Keep independent response generations per write
        # kind so a second remapping cannot hide the first draft callback.
        self._review_unassign_generation = 0
        self._review_reference_generation = 0
        self._review_rebuild_generation = 0
        self._review_fixation_decision_generation = 0
        self._review_drafts_generation = 0
        self._review_batch_generation = 0
        self._review_history_generation = 0
        # Two-tier confirmation (L1 per fixation, L2 recording publish).
        self._review_fixation_commit_generation = 0
        self._review_session_summary_generation = 0
        self._review_publish_generation = 0

    def update_port(self, review_port: ReviewPort) -> None:
        self.review_port = review_port
        self._mapping_mask_cache.clear()
        self._mapping_frame_data_cache.clear()
        self._mapping_frame_version_cache.clear()
        self._cancel_mapping_frame_dispatch_timer()
        self._cancel_mapping_frame_version_dispatch_timer()
        self._gaze_generation += 1
        self._events_generation += 1
        self._mapping_frame_generation += 1
        self._mapping_frame_inflight_key = None
        self._mapping_frame_pending = None
        self._mapping_frame_pending_getter = None
        self._mapping_frame_pending_playback = False
        self._mapping_frame_version_generation += 1
        self._mapping_frame_version_inflight_key = None
        self._mapping_frame_version_pending = None
        self._mapping_frame_version_pending_getter = None
        self._mapping_frame_version_pending_playback = False
        self._mapping_frame_prefetch_generation += 1
        self._mapping_frame_prefetch_scope = None
        self._mapping_frame_prefetch_inflight.clear()
        self._mapping_frame_prefetch_queue.clear()
        self._mapping_frame_prefetch_queued.clear()
        self._mapping_frame_prefetch_dispatching = False
        self._mapping_frame_batch_inflight.clear()
        self._mapping_frame_prefetch_desired = None
        self._review_context_generation += 1
        self._review_fixation_generation += 1
        self._review_fixation_request_key = None
        self._review_fixation_inflight_key = None
        self._review_fixations_cache.clear()
        self._review_unassign_generation += 1
        self._review_reference_generation += 1
        self._review_rebuild_generation += 1
        self._review_drafts_generation += 1
        self._review_batch_generation += 1
        self._review_history_generation += 1
        self._review_fixation_commit_generation += 1
        self._review_session_summary_generation += 1
        self._review_publish_generation += 1

    def invalidate_pending_review_reference(self) -> None:
        """Drop callbacks from a reference session superseded by a new one."""
        self._review_reference_generation += 1

    @property
    def current_timestamp_ms(self) -> float:
        return self._current_timestamp_ms

    def set_hover_timestamp(self, timestamp_ms: float) -> None:
        if self._current_timestamp_ms != timestamp_ms:
            self._current_timestamp_ms = timestamp_ms
            self.timestamp_hovered.emit(timestamp_ms)

    def load_gaze_batch(self, project_id: str, recording_id: str, offset: int = 0, limit: int = 100) -> None:
        self._gaze_generation += 1
        try:
            samples = self.review_port.get_gaze_batch(project_id, recording_id, offset, limit)
            self.gaze_batch_loaded.emit(samples)
        except UserError as e:
            self.error_occurred.emit(e)

    def load_gaze_batch_async(
        self,
        project_id: str,
        recording_id: str,
        offset: int = 0,
        limit: int = 100,
    ) -> None:
        """Load bounded gaze data without blocking a page-selection signal."""
        if self._task_runner is None:
            self.load_gaze_batch(project_id, recording_id, offset, limit)
            return
        self._gaze_generation += 1
        generation = self._gaze_generation
        task_id = f"review_gaze_{uuid.uuid4().hex}"

        def _succeeded(_task_id: str, samples) -> None:
            if generation == self._gaze_generation:
                self.gaze_batch_loaded.emit(samples)

        def _failed(_task_id: str, error) -> None:
            if generation != self._gaze_generation:
                return
            if not isinstance(error, UserError):
                error = UserError(
                    code="REVIEW_GAZE_LOAD_FAILED",
                    title=self.tr("Gaze data load failed"),
                    message=str(error),
                    retryable=True,
                )
            self.error_occurred.emit(error)

        self._task_runner.submit(
            lambda: self.review_port.get_gaze_batch(
                project_id, recording_id, offset, limit
            ),
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
        )

    def load_events(self, project_id: str, recording_id: str, run_id: str | None = None) -> None:
        self._events_generation += 1
        try:
            events = self.review_port.get_events(project_id, recording_id, run_id)
            self.events_loaded.emit(events)
            self.events_loaded_with_context.emit(
                str(project_id), str(recording_id), str(run_id or ""), events
            )
        except UserError as e:
            self.error_occurred.emit(e)

    def load_events_async(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None = None,
    ) -> None:
        """Load the event timeline off the Qt thread and ignore stale results."""
        if self._task_runner is None:
            self.load_events(project_id, recording_id, run_id)
            return
        self._events_generation += 1
        generation = self._events_generation
        task_id = f"review_events_{uuid.uuid4().hex}"

        def _succeeded(_task_id: str, events) -> None:
            if generation == self._events_generation:
                self.events_loaded.emit(events)
                self.events_loaded_with_context.emit(
                    str(project_id), str(recording_id), str(run_id or ""), events
                )

        def _failed(_task_id: str, error) -> None:
            if generation != self._events_generation:
                return
            if not isinstance(error, UserError):
                error = UserError(
                    code="REVIEW_EVENTS_LOAD_FAILED",
                    title=self.tr("Event timeline load failed"),
                    message=str(error),
                    retryable=True,
                )
            self.error_occurred.emit(error)

        self._task_runner.submit(
            lambda: self.review_port.get_events(project_id, recording_id, run_id),
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
        )

    def load_mapping_runs(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> None:
        try:
            try:
                runs = self.review_port.list_mapping_runs(
                    project_id,
                    recording_id,
                    analysis_source_id,
                )
            except TypeError as error:
                # Legacy test/dummy ports only understand the unpinned
                # original-scene contract.  Do not use that fallback for an
                # external request, because it could expose scene runs in an
                # external Review video.
                if analysis_source_id not in (None, "", "original_scene"):
                    raise
                if "analysis_source_id" not in str(error) and "positional" not in str(error):
                    raise
                runs = self.review_port.list_mapping_runs(project_id, recording_id)
            self.mapping_runs_loaded.emit(runs)
        except UserError as e:
            self.error_occurred.emit(e)

    @staticmethod
    def _build_review_version_history(
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        versions: list[MappingVersionView],
        branches: list[MappingBranchView],
    ) -> ReviewVersionHistoryView:
        version_by_id = {item.version_id: item for item in versions}
        requested_run_versions = [
            item
            for item in versions
            if str(getattr(item, "mapping_run_id", "") or "")
            == str(mapping_run_id or "")
        ]
        head_versions = [
            version_by_id[branch.head_version_id]
            for branch in branches
            if (
                not branch.archived
                and branch.head_version_id in version_by_id
                and str(getattr(branch, "mapping_run_id", "") or "")
                == str(mapping_run_id or "")
                and str(
                    getattr(version_by_id[branch.head_version_id], "mapping_run_id", "")
                    or ""
                )
                == str(mapping_run_id or "")
            )
        ]
        current = max(
            head_versions or requested_run_versions,
            key=lambda item: (item.version_number, item.created_at_utc),
            default=None,
        )
        published = next(
            (item for item in versions if item.approved_for_statistics),
            None,
        )
        return ReviewVersionHistoryView(
            project_id=str(project_id),
            recording_id=str(recording_id),
            # This is the run whose history request is being fulfilled.  The
            # version list can include older runs for the selector, but
            # choosing a newer head from another run here makes the Page7
            # request/source guard reject the entire response.
            mapping_run_id=str(mapping_run_id),
            versions=tuple(versions),
            branches=tuple(branches),
            current_version_id=current.version_id if current is not None else None,
            published_version_id=published.version_id if published is not None else None,
        )

    def load_review_version_history(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        mapping_run_ids: Sequence[str] | None = None,
    ) -> None:
        """Load an immutable version/branch listing for the Page7 history UI."""
        versions_getter = getattr(self.review_port, "list_mapping_versions", None)
        branches_getter = getattr(self.review_port, "list_mapping_branches", None)
        if not callable(versions_getter) or not callable(branches_getter):
            self.review_version_history_loaded.emit(
                ReviewVersionHistoryView(
                    project_id=str(project_id),
                    recording_id=str(recording_id),
                    mapping_run_id=str(mapping_run_id),
                )
            )
            return
        self._review_history_generation += 1
        generation = self._review_history_generation

        def work() -> ReviewVersionHistoryView:
            runs_to_load = tuple(
                dict.fromkeys(
                    [r for r in (*list(mapping_run_ids or ()), mapping_run_id) if r]
                )
            )
            all_versions: list[MappingVersionView] = []
            all_branches: list[MappingBranchView] = []
            seen_version_ids: set[str] = set()
            seen_branch_ids: set[str] = set()
            read_errors: list[Exception] = []
            requested_versions_read = False
            requested_versions_error: Exception | None = None
            for r_id in runs_to_load:
                try:
                    for v in versions_getter(project_id, recording_id, r_id):
                        if v.version_id not in seen_version_ids:
                            seen_version_ids.add(v.version_id)
                            all_versions.append(v)
                except Exception as error:
                    read_errors.append(error)
                    if r_id == mapping_run_id:
                        requested_versions_error = error
                else:
                    if r_id == mapping_run_id:
                        requested_versions_read = True
                try:
                    for b in branches_getter(project_id, recording_id, r_id):
                        if b.branch_id not in seen_branch_ids:
                            seen_branch_ids.add(b.branch_id)
                            all_branches.append(b)
                except Exception as error:
                    read_errors.append(error)
            if not requested_versions_read:
                raise RuntimeError(
                    self.tr("The selected mapping run's version history could not be read.")
                ) from requested_versions_error
            if not any(
                str(getattr(version, "mapping_run_id", "") or "")
                == str(mapping_run_id or "")
                for version in all_versions
            ):
                raise RuntimeError(
                    self.tr("The selected mapping run has no version history to review.")
                )
            if not all_versions and read_errors:
                raise RuntimeError(
                    self.tr("No mapping version history could be read for the selected recording.")
                ) from read_errors[0]
            return self._build_review_version_history(
                project_id,
                recording_id,
                mapping_run_id,
                all_versions,
                all_branches,
            )

        def succeeded(_task_id: str, history: ReviewVersionHistoryView) -> None:
            if generation == self._review_history_generation:
                self.review_version_history_loaded.emit(history)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_history_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_VERSION_HISTORY_FAILED",
                        title=self.tr("Reading the review version history failed"),
                        retryable=True,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_version_history_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def load_review_context(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
    ) -> None:
        """Resolve the selection hierarchy and load one Review version."""
        try:
            versions = self.review_port.list_mapping_versions(project_id, recording_id, mapping_run_id)
            if not versions:
                raise UserError(
                    code="REVIEW_NO_VERSION",
                    title=self.tr("No mapping version to review"),
                    message=self.tr("The current mapping run has no version available for review."),
                    retryable=False,
                )
            branches = self.review_port.list_mapping_branches(project_id, recording_id, mapping_run_id)
            selected = next((item for item in versions if item.version_id == version_id), None)
            selected = selected or next((item for item in versions if item.approved_for_statistics), None)
            selected = selected or next(
                (item for branch in branches for item in versions if item.version_id == branch.head_version_id and not branch.archived),
                None,
            )
            selected = selected or min(versions, key=lambda item: item.version_number)
            session = self.review_port.start_review_session(
                project_id,
                recording_id,
                mapping_run_id,
                version_id=selected.version_id,
            )
            intervals = self.review_port.get_confidence_intervals(
                project_id,
                recording_id,
                selected.version_id,
            )
            issues = self.review_port.list_review_issues(
                project_id,
                recording_id,
                session.review_session_id,
            )
            head_branches = [
                branch
                for branch in branches
                if branch.head_version_id == selected.version_id and not branch.archived
            ]
            selected_branch = next(
                (branch for branch in head_branches if branch.name != "main"),
                head_branches[0] if head_branches else None,
            )
            selected_branch = selected_branch or next(
                (branch for branch in branches if branch.name == selected.branch_name),
                None,
            )
            list_corrections = getattr(self.review_port, "list_correction_requests", None)
            correction_requests = (
                list_corrections(
                    project_id,
                    recording_id,
                    selected_branch.branch_id if selected_branch is not None else None,
                )
                if callable(list_corrections)
                else []
            )
            summary = self._build_review_summary(
                issues,
                correction_requests,
                selected_branch.name if selected_branch is not None else selected.branch_name,
                selected.version_number,
                session.status,
            )
            self.review_context_loaded.emit(
                ReviewContextView(
                    project_id=project_id,
                    recording_id=recording_id,
                    mapping_run_id=mapping_run_id,
                    selected_version=selected,
                    versions=tuple(versions),
                    branches=tuple(branches),
                    session=session,
                    issues=tuple(issues),
                    confidence_intervals=tuple(intervals),
                    correction_requests=tuple(correction_requests),
                    selected_branch=selected_branch,
                    summary=summary,
                )
            )
        except UserError as e:
            self.error_occurred.emit(e)

    @staticmethod
    def _build_review_summary(
        issues: list[object],
        correction_requests: list[object],
        branch_name: str,
        version_number: int,
        review_status: str,
    ) -> ReviewSummaryView:
        # Count records, not distinct status values.  Keeping this calculation
        # here makes the summary identical for adapters and lightweight ports.
        reviewed = sum(
            getattr(issue, "status", None) in {"confirmed_ok", "resolved"}
            for issue in issues
        )
        need_revision = sum(
            getattr(issue, "status", None) == "correction_created"
            for issue in issues
        )
        follow_up = sum(getattr(issue, "status", None) == "follow_up" for issue in issues)
        blocking_open = sum(
            str(getattr(issue, "severity", "")).lower() == "blocking"
            and getattr(issue, "status", None) not in {"confirmed_ok", "resolved"}
            for issue in issues
        )
        pending_corrections = sum(
            getattr(request, "status", None) in {"draft", "pending", "running"}
            for request in correction_requests
        )
        return ReviewSummaryView(
            total_issues=len(issues),
            reviewed=reviewed,
            need_revision=need_revision,
            follow_up=follow_up,
            remaining=max(0, len(issues) - reviewed),
            current_branch=branch_name,
            current_version_label=f"v{version_number}",
            review_status=str(review_status),
            blocking_open=blocking_open,
            pending_corrections=pending_corrections,
        )

    def load_mapping_frame_masks(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> None:
        """Load a bounded frame overlay from the selected immutable version."""
        key = (project_id, recording_id, version_id, int(frame_index))
        if key in self._mapping_mask_cache:
            self.mapping_masks_loaded.emit(self._mapping_mask_cache[key])
            return
        getter = getattr(self.review_port, "get_mapping_frame_masks", None)
        if not callable(getter):
            self.mapping_masks_loaded.emit([])
            return
        try:
            masks = list(getter(project_id, recording_id, version_id, int(frame_index)))
            self._mapping_mask_cache[key] = masks
            if len(self._mapping_mask_cache) > 64:
                self._mapping_mask_cache.pop(next(iter(self._mapping_mask_cache)))
            self.mapping_masks_loaded.emit(masks)
        except UserError as error:
            self.error_occurred.emit(error)

    @staticmethod
    def _normalise_mapping_run_ids(mapping_run_ids) -> tuple[str, ...]:
        if mapping_run_ids is None:
            return ()
        if isinstance(mapping_run_ids, (str, int)):
            values = (mapping_run_ids,)
        else:
            try:
                values = tuple(mapping_run_ids)
            except TypeError:
                values = (mapping_run_ids,)
        return tuple(dict.fromkeys(str(value).strip() for value in values if str(value).strip()))

    def _cancel_mapping_frame_dispatch_timer(self) -> None:
        timer = self._mapping_frame_dispatch_timer
        if timer is not None:
            timer.stop()

    def _cancel_mapping_frame_version_dispatch_timer(self) -> None:
        timer = self._mapping_frame_version_dispatch_timer
        if timer is not None:
            timer.stop()

    def _schedule_mapping_frame_request(self, request, getter, *, playback: bool) -> None:
        """Dispatch a legacy overlay read, throttling only active playback."""
        if not playback:
            self._cancel_mapping_frame_dispatch_timer()
            self._mapping_frame_last_dispatch_at = monotonic()
            self._start_mapping_frame_data_request(request, getter)
            return
        elapsed_ms = (monotonic() - self._mapping_frame_last_dispatch_at) * 1000.0
        delay_ms = max(0, round(self._PLAYBACK_MAPPING_FRAME_INTERVAL_MS - elapsed_ms))
        if delay_ms <= 0:
            self._mapping_frame_last_dispatch_at = monotonic()
            self._start_mapping_frame_data_request(request, getter)
            return
        self._mapping_frame_pending = request
        self._mapping_frame_pending_getter = getter
        self._mapping_frame_pending_playback = True
        timer = self._mapping_frame_dispatch_timer
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_mapping_frame_dispatch_timeout)
            self._mapping_frame_dispatch_timer = timer
        if not timer.isActive():
            timer.start(delay_ms)

    def _on_mapping_frame_dispatch_timeout(self) -> None:
        request = self._mapping_frame_pending
        getter = self._mapping_frame_pending_getter
        playback = self._mapping_frame_pending_playback
        self._mapping_frame_pending = None
        self._mapping_frame_pending_getter = None
        self._mapping_frame_pending_playback = False
        if request is not None and callable(getter):
            self._schedule_mapping_frame_request(request, getter, playback=playback)

    def _schedule_mapping_frame_version_request(
        self,
        request,
        getter,
        *,
        playback: bool,
    ) -> None:
        """Dispatch a version-pinned overlay read with playback throttling."""
        if not playback:
            self._cancel_mapping_frame_version_dispatch_timer()
            self._mapping_frame_version_last_dispatch_at = monotonic()
            self._start_mapping_frame_data_version_request(request, getter)
            return
        elapsed_ms = (
            monotonic() - self._mapping_frame_version_last_dispatch_at
        ) * 1000.0
        delay_ms = max(0, round(self._PLAYBACK_MAPPING_FRAME_INTERVAL_MS - elapsed_ms))
        if delay_ms <= 0:
            self._mapping_frame_version_last_dispatch_at = monotonic()
            self._start_mapping_frame_data_version_request(request, getter)
            return
        self._mapping_frame_version_pending = request
        self._mapping_frame_version_pending_getter = getter
        self._mapping_frame_version_pending_playback = True
        timer = self._mapping_frame_version_dispatch_timer
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_mapping_frame_version_dispatch_timeout)
            self._mapping_frame_version_dispatch_timer = timer
        if not timer.isActive():
            timer.start(delay_ms)

    def _on_mapping_frame_version_dispatch_timeout(self) -> None:
        request = self._mapping_frame_version_pending
        getter = self._mapping_frame_version_pending_getter
        playback = self._mapping_frame_version_pending_playback
        self._mapping_frame_version_pending = None
        self._mapping_frame_version_pending_getter = None
        self._mapping_frame_version_pending_playback = False
        if request is not None and callable(getter):
            self._schedule_mapping_frame_version_request(
                request,
                getter,
                playback=playback,
            )

    def load_mapping_frame_data(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids,
        frame_index: int,
        *,
        analysis_source_id: str | None = None,
    ) -> None:
        """Load the persisted mapping/tracking overlay for one Review frame."""
        # A versioned request supersedes the compatibility run request.  The
        # decoder can continue delivering frames, but an old overlay must not
        # repaint a newly selected child version.
        self._mapping_frame_generation += 1
        self._mapping_frame_inflight_key = None
        self._mapping_frame_pending = None
        self._mapping_frame_version_generation += 1
        self._mapping_frame_version_inflight_key = None
        self._mapping_frame_version_pending = None
        run_ids = self._normalise_mapping_run_ids(mapping_run_ids)
        self._set_mapping_frame_prefetch_scope(
            (
                "compat",
                str(project_id),
                str(recording_id),
                run_ids,
                str(analysis_source_id or "").strip() or "original_scene",
            )
        )
        key = (str(project_id), str(recording_id), run_ids, int(frame_index))
        if key in self._mapping_frame_data_cache:
            self.mapping_frame_data_loaded.emit(self._mapping_frame_data_cache[key])
            return
        getter = getattr(self.review_port, "get_mapping_frame_data", None)
        if not callable(getter):
            # No persisted reader is a loading/compatibility gap, not a
            # frame-scoped UNAVAILABLE result.  Let the versioned request (or
            # a later availability refresh) establish the payload instead of
            # emitting an empty DTO that can overwrite a valid overlay.
            return
        try:
            data = getter(
                str(project_id),
                str(recording_id),
                run_ids,
                int(frame_index),
            )
            request = (str(project_id), str(recording_id), run_ids, int(frame_index))
            if not self._mapping_frame_payload_matches_request(
                request,
                data,
                expected_source_id=analysis_source_id,
            ):
                return
            self._mapping_frame_data_cache[key] = data
            if len(self._mapping_frame_data_cache) > 128:
                self._mapping_frame_data_cache.pop(next(iter(self._mapping_frame_data_cache)))
            self.mapping_frame_data_loaded.emit(data)
        except UserError as error:
            self.error_occurred.emit(error)

    def load_mapping_frame_data_async(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids,
        frame_index: int,
        *,
        playback: bool = False,
        analysis_source_id: str | None = None,
    ) -> None:
        """Load one frame's persisted overlay without blocking video playback."""
        if self._task_runner is None:
            self.load_mapping_frame_data(
                project_id,
                recording_id,
                mapping_run_ids,
                frame_index,
                analysis_source_id=analysis_source_id,
            )
            return

        # Switch back to the legacy source only after invalidating any
        # versioned request that may still be reading its immutable snapshot.
        self._mapping_frame_version_generation += 1
        self._cancel_mapping_frame_version_dispatch_timer()
        self._mapping_frame_version_inflight_key = None
        self._mapping_frame_version_pending = None
        self._mapping_frame_version_pending_getter = None
        self._mapping_frame_version_pending_playback = False

        run_ids = self._normalise_mapping_run_ids(mapping_run_ids)
        self._set_mapping_frame_prefetch_scope(
            (
                "compat",
                str(project_id),
                str(recording_id),
                run_ids,
                str(analysis_source_id or "").strip() or "original_scene",
            )
        )
        request = (
            str(project_id),
            str(recording_id),
            run_ids,
            int(frame_index),
        )
        self._mapping_frame_prefetch_desired = (
            "compat",
            request[0],
            request[1],
            request[2],
            request[3],
        )
        key = request
        if key in self._mapping_frame_data_cache:
            self.mapping_frame_data_loaded.emit(self._mapping_frame_data_cache[key])
            return

        getter = getattr(self.review_port, "get_mapping_frame_data", None)
        if not callable(getter):
            return

        if self._mapping_frame_inflight_key is not None:
            # Latest frame wins.  The active task is allowed to finish, but
            # no additional disk/PNG task is queued for every intermediate
            # video tick.
            if request != self._mapping_frame_inflight_key:
                self._mapping_frame_pending = request
                self._mapping_frame_pending_getter = getter
                self._mapping_frame_pending_playback = bool(playback)
                if not playback:
                    self._cancel_mapping_frame_dispatch_timer()
            return

        self._schedule_mapping_frame_request(request, getter, playback=bool(playback))

    def _start_mapping_frame_data_request(self, request, getter) -> None:
        """Submit one latest-wins mapping frame read to the worker pool."""
        project_id, recording_id, run_ids, frame_index = request
        self._mapping_frame_generation += 1
        generation = self._mapping_frame_generation
        task_id = f"review_mapping_frame_{uuid.uuid4().hex}"
        self._mapping_frame_inflight_key = request

        def _succeeded(_task_id: str, data) -> None:
            if generation != self._mapping_frame_generation:
                return
            self._mapping_frame_inflight_key = None
            pending = self._mapping_frame_pending
            pending_getter = self._mapping_frame_pending_getter or getter
            pending_playback = self._mapping_frame_pending_playback
            self._mapping_frame_pending = None
            self._mapping_frame_pending_getter = None
            self._mapping_frame_pending_playback = False
            # A newer decoder tick may already be pending when this worker
            # returns.  The old latest-wins branch scheduled that pending
            # request before doing anything with ``data`` and therefore
            # discarded a valid, source/frame-identified payload.  Keep the
            # payload in the bounded cache first; the page will reapply it
            # atomically if that exact frame is displayed again.  Do not emit
            # it while a newer frame is pending, because Review deliberately
            # rejects a DTO for a non-current frame at the canvas boundary.
            payload_valid = self._mapping_frame_payload_matches_request(
                request, data
            )
            if payload_valid:
                self._mapping_frame_data_cache[request] = data
                if len(self._mapping_frame_data_cache) > 128:
                    self._mapping_frame_data_cache.pop(
                        next(iter(self._mapping_frame_data_cache))
                    )
            if pending is not None:
                self._schedule_mapping_frame_request(
                    pending,
                    pending_getter,
                    playback=pending_playback,
                )
                return
            if payload_valid:
                self.mapping_frame_data_loaded.emit(data)

        def _failed(_task_id: str, error) -> None:
            if generation != self._mapping_frame_generation:
                return
            self._mapping_frame_inflight_key = None
            pending = self._mapping_frame_pending
            pending_getter = self._mapping_frame_pending_getter or getter
            pending_playback = self._mapping_frame_pending_playback
            self._mapping_frame_pending = None
            self._mapping_frame_pending_getter = None
            self._mapping_frame_pending_playback = False
            if pending is not None:
                self._schedule_mapping_frame_request(
                    pending,
                    pending_getter,
                    playback=pending_playback,
                )
                return
            if not isinstance(error, UserError):
                error = UserError(
                    code="REVIEW_MAPPING_FRAME_LOAD_FAILED",
                    title=self.tr("Mapping overlay load failed"),
                    message=str(error),
                    retryable=True,
                )
            self.error_occurred.emit(error)

        self._task_runner.submit(
            lambda: getter(project_id, recording_id, run_ids, frame_index),
            task_id=task_id,
            on_succeeded=_succeeded,
            on_failed=_failed,
        )

    def load_mapping_frame_data_for_version_async(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
        *,
        playback: bool = False,
        analysis_source_id: str | None = None,
    ) -> None:
        """Load a frame-scoped overlay from an immutable Review version."""
        getter = getattr(self.review_port, "get_mapping_frame_data_for_version", None)
        if not callable(getter):
            self.load_mapping_frame_data_async(
                project_id,
                recording_id,
                (version_id,),
                frame_index,
                playback=playback,
                analysis_source_id=analysis_source_id,
            )
            return
        request = (
            str(project_id),
            str(recording_id),
            str(version_id),
            int(frame_index),
        )
        self._set_mapping_frame_prefetch_scope(
            (
                "version",
                request[0],
                request[1],
                request[2],
                str(analysis_source_id or "").strip() or "original_scene",
            )
        )
        self._mapping_frame_prefetch_desired = (
            "version",
            request[0],
            request[1],
            request[2],
            request[3],
        )

        # The versioned and compatibility loaders share one visible canvas.
        # Cancel the compatibility request state before changing source, then
        # keep one immutable read in flight and retain only the newest frame.
        self._mapping_frame_generation += 1
        self._cancel_mapping_frame_dispatch_timer()
        self._mapping_frame_inflight_key = None
        self._mapping_frame_pending = None
        self._mapping_frame_pending_getter = None
        self._mapping_frame_pending_playback = False
        if not playback:
            # An explicit pause/seek is authoritative.  Discard a queued
            # playback tick before dispatching the exact requested frame.
            self._cancel_mapping_frame_version_dispatch_timer()
            self._mapping_frame_version_pending = None
            self._mapping_frame_version_pending_getter = None
            self._mapping_frame_version_pending_playback = False
        if request in self._mapping_frame_version_cache:
            self._cancel_mapping_frame_version_dispatch_timer()
            self._mapping_frame_version_pending = None
            self._mapping_frame_version_pending_getter = None
            self._mapping_frame_version_pending_playback = False
            self._mapping_frame_version_generation += 1
            self._mapping_frame_version_inflight_key = None
            self.mapping_frame_data_loaded.emit(
                self._mapping_frame_version_cache[request]
            )
            return
        if self._mapping_frame_version_inflight_key is not None:
            if request != self._mapping_frame_version_inflight_key:
                self._mapping_frame_version_pending = request
                self._mapping_frame_version_pending_getter = getter
                self._mapping_frame_version_pending_playback = bool(playback)
                if not playback:
                    self._cancel_mapping_frame_version_dispatch_timer()
            return
        self._schedule_mapping_frame_version_request(
            request,
            getter,
            playback=bool(playback),
        )

    def _set_mapping_frame_prefetch_scope(self, scope: tuple[object, ...]) -> int:
        """Invalidate queued prefetch callbacks when source identity changes."""
        if scope != self._mapping_frame_prefetch_scope:
            self.invalidate_mapping_frame_prefetch()
            # Cache keys intentionally remain backwards-compatible with the
            # existing ports.  Clear them at the source/version boundary so a
            # same recording/frame cannot reuse a payload from another pixel
            # space or immutable version.
            self._mapping_frame_data_cache.clear()
            self._mapping_frame_version_cache.clear()
            self._mapping_frame_prefetch_scope = scope
        return self._mapping_frame_prefetch_generation

    def invalidate_mapping_frame_prefetch(self) -> None:
        """Drop range reads from a previous recording/source/version scope."""
        self._mapping_frame_prefetch_generation += 1
        self._mapping_frame_prefetch_scope = None
        self._mapping_frame_prefetch_inflight.clear()
        self._mapping_frame_prefetch_queue.clear()
        self._mapping_frame_prefetch_queued.clear()
        self._mapping_frame_batch_inflight.clear()
        self._mapping_frame_prefetch_desired = None

    def _drain_mapping_frame_prefetch_queue(self) -> None:
        """Submit at most four background reads for the active prefetch scope.

        The visible frame reader has its own latest-wins slot.  Keeping this
        queue separate and small prevents a range warm-up from turning every
        decoded frame into another worker task, while still allowing completed
        reads to advance progressively through a fixation window.
        """
        if self._task_runner is None or self._mapping_frame_prefetch_dispatching:
            return
        self._mapping_frame_prefetch_dispatching = True
        try:
            while (
                self._mapping_frame_prefetch_queue
                and len(self._mapping_frame_prefetch_inflight)
                < self._MAPPING_PREFETCH_MAX_INFLIGHT
            ):
                request, getter, version_id, inflight_key, generation, expected_source_id = (
                    self._mapping_frame_prefetch_queue.popleft()
                )
                self._mapping_frame_prefetch_queued.discard(inflight_key)
                if generation != self._mapping_frame_prefetch_generation:
                    continue
                if version_id is not None:
                    if request in self._mapping_frame_version_cache:
                        continue
                    if request in {
                        self._mapping_frame_version_inflight_key,
                        self._mapping_frame_version_pending,
                    }:
                        continue
                elif request in self._mapping_frame_data_cache:
                    continue
                elif request in {
                    self._mapping_frame_inflight_key,
                    self._mapping_frame_pending,
                }:
                    continue
                self._mapping_frame_prefetch_inflight.add(inflight_key)

                def succeeded(
                    _task_id: str,
                    data,
                    *,
                    request=request,
                    version_id=version_id,
                    inflight_key=inflight_key,
                    generation=generation,
                    expected_source_id=expected_source_id,
                ) -> None:
                    self._mapping_frame_prefetch_inflight.discard(inflight_key)
                    if generation != self._mapping_frame_prefetch_generation:
                        return
                    self._store_prefetched_mapping_frame(
                        request,
                        data,
                        version_id=version_id,
                        expected_source_id=expected_source_id,
                    )
                    self._drain_mapping_frame_prefetch_queue()

                def failed(
                    _task_id: str,
                    _error,
                    *,
                    inflight_key=inflight_key,
                    generation=generation,
                ) -> None:
                    self._mapping_frame_prefetch_inflight.discard(inflight_key)
                    if generation == self._mapping_frame_prefetch_generation:
                        self._drain_mapping_frame_prefetch_queue()

                self._task_runner.submit(
                    lambda request=request, getter=getter: getter(*request),
                    task_id=f"review_mapping_prefetch_{uuid.uuid4().hex}",
                    on_succeeded=succeeded,
                    on_failed=failed,
                )
        finally:
            self._mapping_frame_prefetch_dispatching = False

    def _store_prefetched_mapping_frame(
        self,
        request: tuple[str, str, str, int] | tuple[str, str, tuple[str, ...], int],
        data: object,
        *,
        version_id: str | None = None,
        expected_source_id: str | None = None,
    ) -> None:
        """Store one identity-checked prefetch result in the existing cache."""
        if not self._mapping_frame_payload_matches_request(
            request,
            data,
            version_id=version_id,
            expected_source_id=expected_source_id,
        ):
            return
        project_id, recording_id, request_identity, frame_index = request
        if version_id is not None:
            data_version_id = str(getattr(data, "version_id", "") or "").strip()
            if not data_version_id:
                data = replace(data, version_id=version_id)
            self._mapping_frame_version_cache[request] = data
            if len(self._mapping_frame_version_cache) > 128:
                self._mapping_frame_version_cache.pop(
                    next(iter(self._mapping_frame_version_cache))
                )
            return
        if not isinstance(request_identity, tuple):
            return
        self._mapping_frame_data_cache[request] = data
        if len(self._mapping_frame_data_cache) > 128:
            self._mapping_frame_data_cache.pop(next(iter(self._mapping_frame_data_cache)))

    @staticmethod
    def _mapping_frame_payload_matches_request(
        request: tuple[str, str, object, int],
        data: object,
        *,
        version_id: str | None = None,
        expected_source_id: str | None = None,
    ) -> bool:
        """Reject a late DTO unless its complete frame identity is intact."""
        if not isinstance(data, MappingFrameDataView):
            return False
        project_id, recording_id, request_identity, frame_index = request
        if (
            str(getattr(data, "project_id", "")) != str(project_id)
            or str(getattr(data, "recording_id", "")) != str(recording_id)
            or int(getattr(data, "frame_index", -1)) != int(frame_index)
        ):
            return False
        if version_id is not None:
            data_version_id = str(getattr(data, "version_id", "") or "").strip()
            if data_version_id and data_version_id != str(version_id):
                return False
        else:
            run_ids = tuple(request_identity or ())
            data_run_id = str(getattr(data, "mapping_run_id", "") or "").strip()
            if data_run_id and run_ids and data_run_id not in run_ids:
                return False
            # An empty mapping id is valid only for the empty compatibility
            # DTO used to represent a frame with no persisted result.
            if run_ids and not data_run_id and (
                tuple(getattr(data, "masks", ()) or ())
                or tuple(getattr(data, "frame_states", ()) or ())
                or tuple(getattr(data, "annotations", ()) or ())
                or tuple(getattr(data, "aoi_summaries", ()) or ())
            ):
                return False
        expected_source_id = str(expected_source_id or "").strip()
        if expected_source_id:
            data_source_id = str(
                getattr(data, "analysis_source_id", "original_scene")
                or "original_scene"
            ).strip() or "original_scene"
            if data_source_id != expected_source_id:
                return False
        return True

    def get_cached_mapping_frame_data_for_version(
        self,
        project_id: str,
        recording_id: str,
        frame_index: int,
        *,
        version_id: str,
        analysis_source_id: str | None = None,
    ) -> MappingFrameDataView | None:
        """Return a cached version payload only when its full identity matches."""
        request = (
            str(project_id),
            str(recording_id),
            str(version_id),
            int(frame_index),
        )
        data = self._mapping_frame_version_cache.get(request)
        return data if self._mapping_frame_payload_matches_request(
            request,
            data,
            version_id=request[2],
            expected_source_id=analysis_source_id,
        ) else None

    def get_cached_mapping_frame_data_for_compat(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids,
        frame_index: int,
        *,
        analysis_source_id: str | None = None,
    ) -> MappingFrameDataView | None:
        """Return a cached compatibility payload only when its identity matches."""
        run_ids = self._normalise_mapping_run_ids(mapping_run_ids)
        request = (str(project_id), str(recording_id), run_ids, int(frame_index))
        data = self._mapping_frame_data_cache.get(request)
        return data if self._mapping_frame_payload_matches_request(
            request,
            data,
            expected_source_id=analysis_source_id,
        ) else None

    # Explicit alias for integrations that use the source-oriented wording.
    get_cached_mapping_frame_data_for_compatibility = (
        get_cached_mapping_frame_data_for_compat
    )

    def get_cached_mapping_frame_data(
        self,
        project_id: str,
        recording_id: str,
        frame_index: int,
        *,
        mapping_run_ids=(),
        version_id: str | None = None,
        analysis_source_id: str | None = None,
    ) -> MappingFrameDataView | None:
        """Return a cached payload only when its full Review identity matches.

        The video callback may arrive after a frame-local canvas reset.  This
        lookup lets Bootstrap synchronously reapply a warmed payload in the
        same Qt turn, but never treats a same-number frame from another
        recording/source/version as reusable.
        """
        normalized_version_id = str(version_id or "").strip() or None
        if normalized_version_id:
            return self.get_cached_mapping_frame_data_for_version(
                project_id,
                recording_id,
                frame_index,
                version_id=normalized_version_id,
                analysis_source_id=analysis_source_id,
            )
        return self.get_cached_mapping_frame_data_for_compat(
            project_id,
            recording_id,
            mapping_run_ids,
            frame_index,
            analysis_source_id=analysis_source_id,
        )

    # Keep the verb-style alias convenient for page/bootstrap integrations.
    cached_mapping_frame_data = get_cached_mapping_frame_data

    def _prefetch_mapping_frame_range_batch_async(
        self,
        *,
        kind: str,
        project_id: str,
        recording_id: str,
        identity: object,
        frame_start: int,
        frame_end: int,
        max_frames: int,
        expected_source_id: str,
        desired_frame_index: int | None = None,
    ) -> bool:
        """Warm a bounded fixation range through one Review-port task.

        The single-frame API remains the compatibility fallback below.  When
        a port exposes a range reader, this method keeps the worker boundary
        atomic: one result contains all frame DTOs, each of which is still
        checked against the immutable source/version/frame identity before it
        enters the normal cache.
        """
        if self._task_runner is None:
            return False
        try:
            start = max(0, int(frame_start))
            end = max(start, int(frame_end))
            limit = max(0, min(int(max_frames), self._MAPPING_PREFETCH_MAX_FRAMES))
        except (TypeError, ValueError):
            return False
        end = min(end, start + max(0, limit - 1))
        if limit <= 0 or end < start:
            return False

        # Keep only the latest exact frame that the decoder is presenting.
        # The range itself remains cache-only; this token is the sole escape
        # hatch for publishing one DTO after the worker completes.  Do not
        # clear a token for non-active (look-ahead) ranges: the active range
        # may finish after the look-ahead submission.
        if desired_frame_index is not None:
            try:
                desired_frame = int(desired_frame_index)
            except (TypeError, ValueError):
                desired_frame = None
            if desired_frame is not None and start <= desired_frame <= end:
                desired_identity = (
                    str(identity) if kind == "version" else tuple(identity or ())
                )
                self._mapping_frame_prefetch_desired = (
                    str(kind),
                    str(project_id),
                    str(recording_id),
                    desired_identity,
                    desired_frame,
                )

        request = (
            str(project_id),
            str(recording_id),
            identity,
            int(start),
            int(end),
        )
        batch_key = (str(kind), *request)
        if batch_key in self._mapping_frame_batch_inflight:
            return True

        def cached(frame_index: int):
            if kind == "version":
                return self._mapping_frame_version_cache.get(
                    (str(project_id), str(recording_id), str(identity), int(frame_index))
                )
            return self._mapping_frame_data_cache.get(
                (str(project_id), str(recording_id), tuple(identity or ()), int(frame_index))
            )

        def emit_desired_cached_frame() -> None:
            """Publish only the exact visible frame when it is already warm."""
            desired = self._mapping_frame_prefetch_desired
            desired_identity = (
                str(identity) if kind == "version" else tuple(identity or ())
            )
            if (
                desired is None
                or desired[0] != str(kind)
                or desired[1] != str(project_id)
                or desired[2] != str(recording_id)
                or desired[3] != desired_identity
            ):
                return
            desired_frame = int(desired[4])
            if not start <= desired_frame <= end:
                return
            data = cached(desired_frame)
            data_request = (
                str(project_id),
                str(recording_id),
                desired_identity,
                desired_frame,
            )
            if data is not None and self._mapping_frame_payload_matches_request(
                data_request,
                data,
                version_id=str(identity) if kind == "version" else None,
                expected_source_id=expected_source_id,
            ):
                self.mapping_frame_data_loaded.emit(data)

        if all(cached(frame_index) is not None for frame_index in range(start, end + 1)):
            emit_desired_cached_frame()
            return True
        if len(self._mapping_frame_batch_inflight) >= self._MAPPING_PREFETCH_MAX_BATCH_INFLIGHT:
            return False

        if kind == "version":
            getter = getattr(
                self.review_port,
                "get_mapping_frame_data_for_version_range",
                None,
            )
            version_id = str(identity)
        else:
            getter = getattr(self.review_port, "get_mapping_frame_data_range", None)
            version_id = None
        if not callable(getter):
            return False

        generation = self._mapping_frame_prefetch_generation
        self._mapping_frame_batch_inflight.add(batch_key)

        def succeeded(_task_id: str, payload) -> None:
            self._mapping_frame_batch_inflight.discard(batch_key)
            if generation != self._mapping_frame_prefetch_generation:
                return
            for data in tuple(payload or ()):
                try:
                    frame_index = int(getattr(data, "frame_index"))
                except (TypeError, ValueError, AttributeError):
                    continue
                if frame_index < start or frame_index > end:
                    continue
                data_request = (
                    str(project_id),
                    str(recording_id),
                    str(identity) if kind == "version" else tuple(identity or ()),
                    frame_index,
                )
                self._store_prefetched_mapping_frame(
                    data_request,
                    data,
                    version_id=version_id,
                    expected_source_id=expected_source_id,
                )
            # Range warm-up is intentionally cache-silent.  A decoder tick
            # may have advanced several frames while this worker was reading;
            # emitting every cached DTO would serialize RLE payloads through
            # Qt and make the page reject a burst of stale frames.  Publish
            # only the latest exact visible request, if it is still in this
            # immutable range and its full identity remains valid.
            emit_desired_cached_frame()

        def failed(_task_id: str, _error) -> None:
            self._mapping_frame_batch_inflight.discard(batch_key)

        self._task_runner.submit(
            lambda: getter(
                str(project_id),
                str(recording_id),
                str(identity) if kind == "version" else tuple(identity or ()),
                int(start),
                int(end),
            ),
            task_id=f"review_mapping_range_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )
        return True

    def prefetch_mapping_frame_data_range_async(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids,
        frame_start: int,
        frame_end: int,
        *,
        max_frames: int = _MAPPING_PREFETCH_MAX_FRAMES,
        analysis_source_id: str | None = None,
        desired_frame_index: int | None = None,
    ) -> bool:
        """Warm the compatibility mapping cache for one bounded fixation range."""
        getter = getattr(self.review_port, "get_mapping_frame_data", None)
        batch_getter = getattr(self.review_port, "get_mapping_frame_data_range", None)
        if self._task_runner is None or (
            not callable(getter) and not callable(batch_getter)
        ):
            return False
        run_ids = self._normalise_mapping_run_ids(mapping_run_ids)
        try:
            start = max(0, int(frame_start))
            end = max(start, int(frame_end))
            limit = max(0, min(int(max_frames), self._MAPPING_PREFETCH_MAX_FRAMES))
        except (TypeError, ValueError):
            return False
        scope = ("compat", str(project_id), str(recording_id), run_ids)
        expected_source_id = str(analysis_source_id or "").strip() or "original_scene"
        scope = (*scope, expected_source_id)
        generation = self._set_mapping_frame_prefetch_scope(scope)
        if callable(batch_getter):
            return self._prefetch_mapping_frame_range_batch_async(
                kind="compat",
                project_id=project_id,
                recording_id=recording_id,
                identity=run_ids,
                frame_start=start,
                frame_end=end,
                max_frames=limit,
                expected_source_id=expected_source_id,
                desired_frame_index=desired_frame_index,
            )
        for frame_index in range(start, min(end, start + limit - 1) + 1):
            request = (str(project_id), str(recording_id), run_ids, frame_index)
            inflight_key = ("compat", *request)
            if request in self._mapping_frame_data_cache:
                continue
            if inflight_key in self._mapping_frame_prefetch_inflight:
                continue
            if inflight_key in self._mapping_frame_prefetch_queued:
                continue
            if (
                len(self._mapping_frame_prefetch_inflight)
                + len(self._mapping_frame_prefetch_queue)
                >= self._MAPPING_PREFETCH_MAX_QUEUE
            ):
                break
            self._mapping_frame_prefetch_queued.add(inflight_key)
            self._mapping_frame_prefetch_queue.append(
                (
                    request,
                    getter,
                    None,
                    inflight_key,
                    generation,
                    expected_source_id,
                )
            )
        self._drain_mapping_frame_prefetch_queue()
        # The legacy fallback still uses one queued reader per frame; keep
        # the visible latest-wins request active for ports without the range
        # API.  Only the batch path above can safely suppress it.
        return False

    def prefetch_mapping_frame_data_for_version_range_async(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_start: int,
        frame_end: int,
        *,
        max_frames: int = _MAPPING_PREFETCH_MAX_FRAMES,
        analysis_source_id: str | None = None,
        desired_frame_index: int | None = None,
    ) -> bool:
        """Warm an immutable Review-version cache for one bounded fixation range."""
        getter = getattr(self.review_port, "get_mapping_frame_data_for_version", None)
        batch_getter = getattr(
            self.review_port,
            "get_mapping_frame_data_for_version_range",
            None,
        )
        if self._task_runner is None or (
            not callable(getter) and not callable(batch_getter)
        ):
            return False
        try:
            start = max(0, int(frame_start))
            end = max(start, int(frame_end))
            limit = max(0, min(int(max_frames), self._MAPPING_PREFETCH_MAX_FRAMES))
        except (TypeError, ValueError):
            return False
        project_id = str(project_id)
        recording_id = str(recording_id)
        version_id = str(version_id)
        scope = ("version", project_id, recording_id, version_id)
        expected_source_id = str(analysis_source_id or "").strip() or "original_scene"
        scope = (*scope, expected_source_id)
        generation = self._set_mapping_frame_prefetch_scope(scope)
        if callable(
            batch_getter
        ):
            return self._prefetch_mapping_frame_range_batch_async(
                kind="version",
                project_id=project_id,
                recording_id=recording_id,
                identity=version_id,
                frame_start=start,
                frame_end=end,
                max_frames=limit,
                expected_source_id=expected_source_id,
                desired_frame_index=desired_frame_index,
            )
        for frame_index in range(start, min(end, start + limit - 1) + 1):
            request = (project_id, recording_id, version_id, frame_index)
            inflight_key = ("version", *request)
            if request in self._mapping_frame_version_cache:
                continue
            if inflight_key in self._mapping_frame_prefetch_inflight:
                continue
            if inflight_key in self._mapping_frame_prefetch_queued:
                continue
            if (
                len(self._mapping_frame_prefetch_inflight)
                + len(self._mapping_frame_prefetch_queue)
                >= self._MAPPING_PREFETCH_MAX_QUEUE
            ):
                break
            self._mapping_frame_prefetch_queued.add(inflight_key)
            self._mapping_frame_prefetch_queue.append(
                (
                    request,
                    getter,
                    version_id,
                    inflight_key,
                    generation,
                    expected_source_id,
                )
            )
        self._drain_mapping_frame_prefetch_queue()
        return False

    def _start_mapping_frame_data_version_request(self, request, getter) -> None:
        """Submit one latest-wins read for a versioned Review frame."""
        project_id, recording_id, version_id, frame_index = request
        self._mapping_frame_version_generation += 1
        generation = self._mapping_frame_version_generation
        self._mapping_frame_version_inflight_key = request

        def succeeded(_task_id: str, data) -> None:
            if (
                generation != self._mapping_frame_version_generation
                or self._mapping_frame_version_inflight_key != request
            ):
                return
            self._mapping_frame_version_inflight_key = None
            pending = self._mapping_frame_version_pending
            pending_getter = self._mapping_frame_version_pending_getter or getter
            pending_playback = self._mapping_frame_version_pending_playback
            self._mapping_frame_version_pending = None
            self._mapping_frame_version_pending_getter = None
            self._mapping_frame_version_pending_playback = False
            payload_valid = self._mapping_frame_payload_matches_request(
                request,
                data,
                version_id=version_id,
            )
            if payload_valid:
                if not data.version_id:
                    data = replace(data, version_id=version_id)
                elif data.version_id != version_id:
                    payload_valid = False
                if payload_valid:
                    self._mapping_frame_version_cache[request] = data
                    if len(self._mapping_frame_version_cache) > 128:
                        self._mapping_frame_version_cache.pop(
                            next(iter(self._mapping_frame_version_cache))
                        )
            # Preserve a valid late response before advancing to the pending
            # frame, while keeping the Qt signal latest-frame-only.
            if pending is not None:
                self._schedule_mapping_frame_version_request(
                    pending,
                    pending_getter,
                    playback=pending_playback,
                )
                return
            if payload_valid:
                self.mapping_frame_data_loaded.emit(data)

        def failed(_task_id: str, error) -> None:
            if (
                generation != self._mapping_frame_version_generation
                or self._mapping_frame_version_inflight_key != request
            ):
                return
            self._mapping_frame_version_inflight_key = None
            pending = self._mapping_frame_version_pending
            pending_getter = self._mapping_frame_version_pending_getter or getter
            pending_playback = self._mapping_frame_version_pending_playback
            self._mapping_frame_version_pending = None
            self._mapping_frame_version_pending_getter = None
            self._mapping_frame_version_pending_playback = False
            if pending is not None:
                self._schedule_mapping_frame_version_request(
                    pending,
                    pending_getter,
                    playback=pending_playback,
                )
                return
            self.error_occurred.emit(
                self._as_review_error(
                    error,
                    code="REVIEW_VERSIONED_FRAME_LOAD_FAILED",
                    title=self.tr("Versioned mapping overlay unavailable"),
                    retryable=True,
                )
            )

        def work():
            return getter(*request)

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_versioned_frame_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    @staticmethod
    def _as_review_error(error: object, *, code: str, title: str, retryable: bool) -> UserError:
        if isinstance(error, UserError):
            return error
        return UserError(
            code=code,
            title=title,
            message=str(error),
            retryable=retryable,
        )

    def load_review_fixation_context(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        *,
        version_id: str | None = None,
        aoi_id: str | None = None,
        object_id: str | None = None,
    ) -> None:
        """Resolve and freeze the source context for the paused Page7 frame."""
        getter = getattr(self.review_port, "get_review_fixation_context", None)
        if not callable(getter):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_CONTEXT_UNAVAILABLE",
                    title=self.tr("Review paused context unavailable"),
                    message=self.tr("The current review data source provides no fixation context interface."),
                    retryable=False,
                )
            )
            return
        self._review_context_generation += 1
        generation = self._review_context_generation
        def work():
            return getter(
                project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                version_id,
                aoi_id,
                object_id,
            )
        if self._task_runner is None:
            try:
                self.review_fixation_context_loaded.emit(work())
            except Exception as error:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_FIXATION_CONTEXT_FAILED",
                        title=self.tr("The paused frame cannot be matched to a fixation"),
                        retryable=True,
                    )
                )
            return

        task_id = f"review_fixation_context_{uuid.uuid4().hex}"

        def succeeded(_task_id: str, context) -> None:
            if generation == self._review_context_generation:
                self.review_fixation_context_loaded.emit(context)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_context_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_FIXATION_CONTEXT_FAILED",
                        title=self.tr("The paused frame cannot be matched to a fixation"),
                        retryable=True,
                    )
                )

        self._task_runner.submit(work, task_id=task_id, on_succeeded=succeeded, on_failed=failed)

    def load_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        version_id: str | None = None,
        analysis_source_id: str | None = None,
    ) -> None:
        """Load the full fixation index without blocking Page7 playback."""
        getter = getattr(self.review_port, "get_review_fixations", None)
        if not callable(getter):
            self.review_fixations_loaded.emit([])
            return
        request_key = (
            str(project_id),
            str(recording_id),
            str(mapping_run_id),
            str(version_id or "").strip() or None,
            str(analysis_source_id or "").strip() or None,
        )
        # Recording refreshes can be triggered by both the source callback and
        # the Review version callback.  Reuse an in-flight or completed
        # snapshot instead of starting another full artifact read.  A changed
        # version/source naturally gets a new identity and is still loaded.
        if request_key == self._review_fixation_inflight_key:
            return
        cached = self._review_fixations_cache.get(request_key)
        if cached is not None:
            self._review_fixation_request_key = request_key
            self.review_fixations_loaded.emit(list(cached))
            return
        self._review_fixation_generation += 1
        generation = self._review_fixation_generation
        self._review_fixation_inflight_key = request_key
        self._review_fixation_request_key = request_key

        def work():
            return getter(project_id, recording_id, mapping_run_id, version_id)

        def succeeded(_task_id: str, fixations) -> None:
            if generation == self._review_fixation_generation:
                values = tuple(fixations or ())
                self._review_fixations_cache[request_key] = values
                self._review_fixation_inflight_key = None
                self.review_fixations_loaded.emit(list(values))

        def failed(_task_id: str, error) -> None:
            if generation == self._review_fixation_generation:
                self._review_fixation_inflight_key = None
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_FIXATIONS_LOAD_FAILED",
                        title=self.tr("Reading review fixations failed"),
                        retryable=True,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_fixations_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def create_unassign_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        *,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        """Persist one Page7 UNASSIGN draft without changing the displayed head."""
        creator = getattr(self.review_port, "create_unassign_draft", None)
        if not callable(creator):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_UNASSIGN_UNAVAILABLE",
                    title=self.tr("AOI unlink unavailable"),
                    message=self.tr("The current review data source provides no versioned revision interface."),
                    retryable=False,
                )
            )
            return
        self._review_unassign_generation += 1
        generation = self._review_unassign_generation
        def work():
            return creator(
                project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                aoi_id,
                object_id,
                version_id,
                tuple(selection_ranges),
                reason,
                operator,
                idempotency_key,
            )
        if self._task_runner is None:
            try:
                draft = work()
                # A project-wide draft read may already be in flight.  Its
                # result must not overwrite this just-persisted draft in the
                # Bootstrap/UI cache.
                self._review_drafts_generation += 1
                self.review_draft_created.emit(draft)
            except Exception as error:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_UNASSIGN_FAILED",
                        title=self.tr("Cannot stage the AOI unlink"),
                        retryable=False,
                    )
                )
            return

        task_id = f"review_unassign_draft_{uuid.uuid4().hex}"

        def succeeded(_task_id: str, draft) -> None:
            if generation == self._review_unassign_generation:
                # Invalidate an older project-wide draft-list read before
                # publishing the mutation result.  Otherwise an old empty
                # list can arrive after this callback and hide UNASSIGN when
                # a later REBUILD draft is added.
                self._review_drafts_generation += 1
                self.review_draft_created.emit(draft)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_unassign_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_UNASSIGN_FAILED",
                        title=self.tr("Cannot stage the AOI unlink"),
                        retryable=False,
                    )
                )

        self._task_runner.submit(work, task_id=task_id, on_succeeded=succeeded, on_failed=failed)

    def accept_review_reference(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        candidate: object,
        *,
        version_id: str | None = None,
        scope_recording_ids: tuple[str, ...] = (),
    ) -> None:
        """Persist an accepted SAM2 candidate without touching AOI Library."""
        accepter = getattr(self.review_port, "accept_review_reference", None)
        if not callable(accepter):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_REFERENCE_UNAVAILABLE",
                    title=self.tr("Review reference unavailable"),
                    message=self.tr("The current review data source provides no reference interface."),
                    retryable=False,
                )
            )
            return
        self._review_reference_generation += 1
        generation = self._review_reference_generation

        def work():
            return accepter(
                project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                target_aoi_id,
                candidate,
                version_id,
                tuple(scope_recording_ids),
            )

        def succeeded(_task_id: str, reference) -> None:
            if generation == self._review_reference_generation:
                self.review_reference_saved.emit(reference)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_reference_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_REFERENCE_ACCEPT_FAILED",
                        title=self.tr("Cannot save the review reference"),
                        retryable=False,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_reference_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def create_rebuild_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        reference_id: str,
        *,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        """Persist a Review REBUILD draft for a saved reference."""
        creator = getattr(self.review_port, "create_rebuild_draft", None)
        if not callable(creator):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_REBUILD_UNAVAILABLE",
                    title=self.tr("AOI rebuild unavailable"),
                    message=self.tr("The current review data source provides no rebuild draft interface."),
                    retryable=False,
                )
            )
            return
        self._review_rebuild_generation += 1
        generation = self._review_rebuild_generation

        def work():
            return creator(
                project_id,
                recording_id,
                mapping_run_id,
                int(frame_index),
                target_aoi_id,
                reference_id,
                aoi_id,
                object_id,
                version_id,
                tuple(selection_ranges),
                reason,
                operator,
                idempotency_key,
            )

        def succeeded(_task_id: str, draft) -> None:
            if generation == self._review_rebuild_generation:
                # UNASSIGN and REBUILD are independent durable intents and
                # must remain together in the same pending queue.
                self._review_drafts_generation += 1
                self.review_draft_created.emit(draft)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_rebuild_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_REBUILD_FAILED",
                        title=self.tr("Cannot stage AOI rebuild"),
                        retryable=False,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_rebuild_draft_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def create_fixation_decision_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        fixation_id: str,
        operation: str,
        target_aoi_id: str | None = None,
        *,
        version_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        """Persist one Page7 fixation decision as a durable draft."""
        creator = getattr(self.review_port, "create_fixation_decision_draft", None)
        if not callable(creator):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_FIXATION_DECISION_UNAVAILABLE",
                    title=self.tr("Fixation revision unavailable"),
                    message=self.tr("The current review data source provides no fixation revision interface."),
                    retryable=False,
                )
            )
            return
        self._review_fixation_decision_generation += 1
        generation = self._review_fixation_decision_generation

        def work():
            return creator(
                project_id,
                recording_id,
                mapping_run_id,
                fixation_id,
                operation,
                target_aoi_id,
                version_id,
                reason,
                operator,
                idempotency_key,
            )

        def succeeded(_task_id: str, draft) -> None:
            if generation == self._review_fixation_decision_generation:
                self._review_drafts_generation += 1
                self.review_draft_created.emit(draft)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_fixation_decision_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_FIXATION_DECISION_FAILED",
                        title=self.tr("Cannot stage the fixation revision"),
                        retryable=False,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_fixation_decision_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def load_review_drafts_for_recordings(
        self,
        project_id: str,
        recording_ids,
        statuses: tuple[str, ...] = (),
    ) -> None:
        """Restore Review drafts for every mapped recording in the project.

        Page7 is recording-scoped for playback, but its pending queue is a
        project-wide batch.  Loading only the active recording loses drafts
        for other recordings after a restart and makes a later batch appear
        incomplete.  Each result carries its recording id so the bootstrap
        can update the correct cache without changing the active page.
        """
        getter = getattr(self.review_port, "list_review_drafts", None)
        normalized_ids = tuple(
            dict.fromkeys(
                str(recording_id).strip()
                for recording_id in (recording_ids or ())
                if str(recording_id).strip()
            )
        )
        if not normalized_ids:
            return
        if not callable(getter):
            for recording_id in normalized_ids:
                self.review_drafts_loaded_for_recording.emit(recording_id, [])
            return

        self._review_drafts_generation += 1
        generation = self._review_drafts_generation

        def work():
            loaded: list[tuple[str, list[object]]] = []
            failures: list[tuple[str, Exception]] = []
            for recording_id in normalized_ids:
                try:
                    loaded.append(
                        (
                            recording_id,
                            list(getter(project_id, recording_id, tuple(statuses))),
                        )
                    )
                except Exception as error:  # keep one bad recording from hiding the rest
                    failures.append((recording_id, error))
            return tuple(loaded), tuple(failures)

        def emit_loaded(result) -> None:
            if generation != self._review_drafts_generation:
                return
            loaded, failures = result
            for recording_id, drafts in loaded:
                self.review_drafts_loaded_for_recording.emit(recording_id, drafts)
            for recording_id, error in failures:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_DRAFTS_LOAD_FAILED",
                        title=self.tr("Reading pending review items failed"),
                        retryable=True,
                    )
                )

        def emit_failed(error) -> None:
            if generation != self._review_drafts_generation:
                return
            self.error_occurred.emit(
                self._as_review_error(
                    error,
                    code="REVIEW_DRAFTS_LOAD_FAILED",
                    title=self.tr("Reading pending review items failed"),
                    retryable=True,
                )
            )

        if self._task_runner is None:
            try:
                emit_loaded(work())
            except Exception as error:
                emit_failed(error)
            return

        self._task_runner.submit(
            work,
            task_id=f"review_drafts_project_{uuid.uuid4().hex}",
            on_succeeded=lambda _task_id, result: emit_loaded(result),
            on_failed=lambda _task_id, error: emit_failed(error),
        )

    def withdraw_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> None:
        withdrawer = getattr(self.review_port, "withdraw_review_draft", None)
        if not callable(withdrawer):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_DRAFT_WITHDRAW_UNAVAILABLE",
                    title=self.tr("Withdrawing pending items unavailable"),
                    message=self.tr("The current review data source provides no draft withdrawal interface."),
                    retryable=False,
                )
            )
            return
        try:
            draft = withdrawer(project_id, recording_id, draft_id)
            self._review_drafts_generation += 1
            self.review_draft_withdrawn.emit(draft)
        except Exception as error:
            self.error_occurred.emit(
                self._as_review_error(
                    error,
                    code="REVIEW_DRAFT_WITHDRAW_FAILED",
                    title=self.tr("Withdrawing the pending review item failed"),
                    retryable=False,
                )
            )

    def retry_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> None:
        """Return one failed/cancelled Review draft to the pending queue."""
        retrier = getattr(self.review_port, "retry_review_draft", None)
        if not callable(retrier):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_DRAFT_RETRY_UNAVAILABLE",
                    title=self.tr("Retrying pending items unavailable"),
                    message=self.tr("The current review data source provides no draft retry interface."),
                    retryable=False,
                )
            )
            return
        try:
            draft = retrier(project_id, recording_id, draft_id)
            self._review_drafts_generation += 1
            self.review_draft_retried.emit(draft)
        except Exception as error:
            self.error_occurred.emit(
                self._as_review_error(
                    error,
                    code="REVIEW_DRAFT_RETRY_FAILED",
                    title=self.tr("Retrying the pending review item failed"),
                    retryable=False,
                )
            )

    def create_review_batch(
        self,
        project_id: str,
        draft_ids: tuple[str, ...],
        *,
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> None:
        creator = getattr(self.review_port, "create_review_batch", None)
        if not callable(creator):
            error = UserError(
                code="REVIEW_BATCH_UNAVAILABLE",
                title=self.tr("Review batch unavailable"),
                message=self.tr("The current review data source provides no batch interface."),
                retryable=False,
            )
            self.error_occurred.emit(error)
            self.review_batch_creation_failed.emit(error)
            return
        try:
            batch = creator(
                project_id,
                tuple(draft_ids),
                publish_for_statistics,
                idempotency_key,
            )
            self.review_batch_created.emit(batch)
        except Exception as error:
            user_error = self._as_review_error(
                error,
                code="REVIEW_BATCH_INVALID",
                title=self.tr("Creating the review batch failed"),
                retryable=False,
            )
            self.error_occurred.emit(user_error)
            self.review_batch_creation_failed.emit(user_error)

    def execute_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch_id: str,
        *,
        created_by: str | None = None,
    ) -> None:
        executor = getattr(self.review_port, "execute_review_batch", None)
        if not callable(executor):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_BATCH_EXECUTION_UNAVAILABLE",
                    title=self.tr("Running review batches unavailable"),
                    message=self.tr("The current review data source provides no batch run interface."),
                    retryable=False,
                )
            )
            return
        self._review_batch_generation += 1
        generation = self._review_batch_generation
        progress = self.review_batch_progress.emit
        def work():
            return executor(
                project_id,
                recording_id,
                batch_id,
                created_by,
                progress,
                getattr(self._review_batch_handle, "_cancellation", None),
            )
        if self._task_runner is None:
            try:
                self.review_batch_finished.emit(work())
            except Exception as error:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_BATCH_EXECUTION_FAILED",
                        title=self.tr("Running the review batch failed"),
                        retryable=True,
                    )
                )
            return
        task_id = f"review_batch_{uuid.uuid4().hex}"
        cancellation = self._cancellation_factory() if self._cancellation_factory else None

        def background_work():
            return executor(
                project_id,
                recording_id,
                batch_id,
                created_by,
                progress,
                cancellation,
            )

        self._review_batch_task_id = task_id
        self._review_batch_handle = self._task_runner.submit(
            background_work,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=lambda _task_id, result: (
                self._on_review_batch_succeeded(result)
                if generation == self._review_batch_generation
                else None
            ),
            on_failed=lambda _task_id, error: (
                self._on_review_batch_failed(error)
                if generation == self._review_batch_generation
                else None
            ),
            on_cancelled=lambda _task_id: (
                self._on_review_batch_cancelled(task_id)
                if generation == self._review_batch_generation
                else None
            ),
        )

    def cancel_review_batch(self) -> None:
        """Cancel inference before the child artifact is committed."""
        if self._review_batch_handle is not None:
            self._review_batch_handle.cancel()

    def _on_review_batch_succeeded(self, result) -> None:
        self._review_batch_handle = None
        self._review_batch_task_id = None
        self.review_batch_finished.emit(result)

    def _on_review_batch_failed(self, error: object) -> None:
        self._review_batch_handle = None
        self._review_batch_task_id = None
        self.error_occurred.emit(
            self._as_review_error(
                error,
                code="REVIEW_BATCH_EXECUTION_FAILED",
                title=self.tr("Running the review batch failed"),
                retryable=True,
            )
        )

    def _on_review_batch_cancelled(self, task_id: str) -> None:
        self._review_batch_handle = None
        self._review_batch_task_id = None
        self.review_batch_cancelled.emit(task_id)

    def create_manual_issue(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        start_frame: int,
        end_frame: int,
        aoi_id: str | None = None,
        note: str | None = None,
    ) -> None:
        try:
            issue = self.review_port.create_manual_issue(
                project_id,
                recording_id,
                review_session_id,
                start_frame,
                end_frame,
                aoi_id,
                note,
            )
            self.issue_updated.emit(issue)
        except UserError as e:
            self.error_occurred.emit(e)

    def update_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
        status: str,
        correction_request_id: str | None = None,
    ) -> None:
        try:
            issue = self.review_port.update_review_issue(
                project_id,
                recording_id,
                issue_id,
                status,
                correction_request_id,
            )
            self.issue_updated.emit(issue)
        except UserError as e:
            self.error_occurred.emit(e)

    def approve_version(self, project_id: str, recording_id: str, version_id: str) -> None:
        try:
            self.version_approved.emit(
                self.review_port.approve_mapping_version(project_id, recording_id, version_id)
            )
        except UserError as e:
            self.error_occurred.emit(e)

    def delete_mapping_version(self, project_id: str, recording_id: str, version_id: str) -> None:
        try:
            self.review_port.delete_mapping_version(project_id, recording_id, version_id)
            self.mapping_version_deleted.emit(recording_id, version_id)
        except UserError as e:
            self.error_occurred.emit(e)
        except Exception as e:
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_VERSION_DELETE_FAILED",
                    title=self.tr("Cannot delete the mapping version"),
                    message=str(e),
                )
            )

    def create_correction_request(self, project_id: str, recording_id: str, draft: dict) -> None:
        try:
            request = self.review_port.create_correction_request(
                project_id,
                recording_id,
                draft["mapping_run_id"],
                draft["branch_id"],
                draft["base_version_id"],
                draft["aoi_id"],
                int(draft["start_frame"]),
                int(draft["anchor_frame"]),
                int(draft["end_frame"]),
                draft["method"],
                draft["seed_mask_reference"],
                draft.get("issue_id"),
            )
            self.correction_created.emit(request)
        except (KeyError, TypeError, ValueError, UserError) as error:
            if not isinstance(error, UserError):
                error = UserError(
                    code="CORRECTION_INVALID",
                    title=self.tr("Invalid correction request"),
                    message=str(error),
                    retryable=False,
                )
            self.error_occurred.emit(error)

    def preview_mask(self, project_id: str, recording_id: str, request: dict) -> None:
        try:
            seed = self.review_port.preview_mask(
                project_id,
                recording_id,
                int(request["frame_index"]),
                request["aoi_id"],
                request["image_rgb"],
                tuple(request["points"]),
                tuple(request["point_labels"]),
                request.get("source_method", "sam_point"),
            )
            self.seed_preview_loaded.emit(seed)
        except (KeyError, TypeError, ValueError, UserError) as error:
            if not isinstance(error, UserError):
                error = UserError(
                    code="MASK_PREVIEW_FAILED",
                    title=self.tr("Mask preview failed"),
                    message=str(error),
                    retryable=True,
                )
            self.error_occurred.emit(error)

    def delete_correction_request(
        self, project_id: str, recording_id: str, correction_id: str
    ) -> None:
        try:
            self.review_port.delete_correction_request(
                project_id, recording_id, correction_id
            )
            self.correction_deleted.emit(correction_id)
        except UserError as error:
            self.error_occurred.emit(error)

    def accept_mask(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMaskView,
    ) -> None:
        try:
            self.seed_accepted.emit(
                self.review_port.accept_mask(project_id, recording_id, seed)
            )
        except UserError as error:
            self.error_occurred.emit(error)

    def run_revisions(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        base_version_id: str,
        correction_ids: list[str],
        cutie_runtime_options=None,
    ) -> None:
        if not correction_ids:
            self.error_occurred.emit(UserError(
                code="REVIEW_NO_REVISIONS",
                title=self.tr("No pending corrections"),
                message=self.tr("Add at least one pending correction first."),
                retryable=False,
            ))
            return
        task_id = f"review_recompute_{uuid.uuid4().hex[:12]}"
        self._recompute_task_id = task_id
        self.recompute_started.emit(task_id)

        def work():
            return self.review_port.run_revisions(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                list(correction_ids),
                progress=self.recompute_progress.emit,
                cancellation=(
                    getattr(self._recompute_handle, "_cancellation", None)
                    if self._recompute_handle is not None
                    else None
                ),
                cutie_runtime_options=cutie_runtime_options,
            )

        if self._task_runner is None:
            try:
                result = work()
                self.recompute_finished.emit(result)
            except UserError as error:
                self.error_occurred.emit(error)
            return

        cancellation = self._cancellation_factory() if self._cancellation_factory else None

        # The closure must capture the cancellation object directly; the
        # handle is assigned only after submit returns.
        def background_work():
            return self.review_port.run_revisions(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                list(correction_ids),
                progress=self.recompute_progress.emit,
                cancellation=cancellation,
                cutie_runtime_options=cutie_runtime_options,
            )

        self._recompute_handle = self._task_runner.submit(
            background_work,
            task_id=task_id,
            cancellation=cancellation,
            on_succeeded=lambda _task_id, result: self._on_recompute_succeeded(result),
            on_failed=lambda _task_id, error: self._on_recompute_failed(error),
            on_cancelled=lambda _task_id: self._on_recompute_cancelled(task_id),
        )

    def _on_recompute_succeeded(self, result: RecomputeResultView) -> None:
        self._recompute_handle = None
        self._recompute_task_id = None
        self.recompute_finished.emit(result)

    def _on_recompute_failed(self, error: object) -> None:
        self._recompute_handle = None
        self._recompute_task_id = None
        self.error_occurred.emit(error)

    def _on_recompute_cancelled(self, task_id: str) -> None:
        self._recompute_handle = None
        self._recompute_task_id = None
        self.recompute_cancelled.emit(task_id)

    # ------------------------------------------------------------------
    # Two-tier confirmation: L1 single fixation, L2 recording publish
    # ------------------------------------------------------------------

    def commit_fixation_review(
        self,
        request: "FixationReviewCommitRequest",
    ) -> None:
        """Stage one manual fixation confirmation without a version (L1).

        The port records the decision as a PENDING draft; only the
        recording-level publish (L2) later turns staged confirmations into
        exactly one immutable child version.
        """
        committer = getattr(self.review_port, "commit_fixation_review", None)
        if not callable(committer):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_FIXATION_COMMIT_UNAVAILABLE",
                    title=self.tr("Fixation submission unavailable"),
                    message=self.tr("The current review data source provides no single-fixation submission interface."),
                    retryable=False,
                )
            )
            return
        self._review_fixation_commit_generation += 1
        generation = self._review_fixation_commit_generation

        def work():
            return committer(request)

        def succeeded(_task_id: str, result) -> None:
            if generation == self._review_fixation_commit_generation:
                # A staged decision changes the recording's Review progress and
                # the staged overlay, so those reads are invalidated.
                self._review_drafts_generation += 1
                self._review_history_generation += 1
                self._review_session_summary_generation += 1
                self._review_fixations_cache.clear()
                self.review_fixation_commit_finished.emit(result)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_fixation_commit_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_FIXATION_COMMIT_FAILED",
                        title=self.tr("Cannot save the fixation revision"),
                        retryable=False,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_fixation_commit_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def load_review_session_summary(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        analysis_source_id: str = "original_scene",
        version_id: str | None = None,
    ) -> None:
        """Read Review progress for the operation settlement area."""
        loader = getattr(self.review_port, "get_review_session_summary", None)
        if not callable(loader):
            self.error_occurred.emit(
                UserError(
                    code="REVIEW_SESSION_SUMMARY_UNAVAILABLE",
                    title=self.tr("Review progress unavailable"),
                    message=self.tr("The current review data source provides no review progress interface."),
                    retryable=False,
                )
            )
            return
        request_key = (
            str(project_id),
            str(recording_id),
            str(mapping_run_id),
            str(analysis_source_id or "original_scene"),
            str(version_id or "").strip() or None,
        )
        # Several Review refresh paths ask for the same summary within one
        # page entry. While an identical read is in flight and nothing has
        # invalidated it (any invalidation bumps the generation), its result
        # will be delivered anyway; a second full read only competes with the
        # GUI thread.
        inflight = getattr(self, "_review_session_summary_inflight", None)
        if inflight == (request_key, self._review_session_summary_generation):
            return
        self._review_session_summary_generation += 1
        generation = self._review_session_summary_generation
        self._review_session_summary_inflight = (request_key, generation)

        def _clear_inflight() -> None:
            if getattr(self, "_review_session_summary_inflight", None) == (request_key, generation):
                self._review_session_summary_inflight = None

        def work():
            return loader(
                project_id,
                recording_id,
                mapping_run_id,
                analysis_source_id,
                version_id,
            )

        def succeeded(_task_id: str, summary) -> None:
            _clear_inflight()
            if generation == self._review_session_summary_generation:
                self.review_session_summary_loaded.emit(summary)

        def failed(_task_id: str, error) -> None:
            _clear_inflight()
            if generation == self._review_session_summary_generation:
                self.error_occurred.emit(
                    self._as_review_error(
                        error,
                        code="REVIEW_SESSION_SUMMARY_FAILED",
                        title=self.tr("Cannot read review progress"),
                        retryable=True,
                    )
                )

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_session_summary_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )

    def publish_review_session(
        self,
        request: "PublishReviewSessionRequest",
    ) -> None:
        """Publish the reviewed head as the recording's mapping record (L2)."""
        publisher = getattr(self.review_port, "publish_review_session", None)
        if not callable(publisher):
            unavailable = UserError(
                code="REVIEW_PUBLISH_UNAVAILABLE",
                title=self.tr("Publishing unavailable"),
                message=self.tr("The current review data source provides no publishing interface."),
                retryable=False,
            )
            self.review_session_publish_failed.emit(unavailable)
            self.error_occurred.emit(unavailable)
            return
        self._review_publish_generation += 1
        generation = self._review_publish_generation

        def work():
            return publisher(request)

        def succeeded(_task_id: str, result) -> None:
            if generation == self._review_publish_generation:
                # Publishing moves the recording-level pointer, so every
                # version-derived view and the progress summary must reload.
                self._review_history_generation += 1
                self._review_session_summary_generation += 1
                self._review_fixations_cache.clear()
                self.review_session_published.emit(result)

        def failed(_task_id: str, error) -> None:
            if generation == self._review_publish_generation:
                review_error = self._as_review_error(
                    error,
                    code="REVIEW_PUBLISH_FAILED",
                    title=self.tr("Cannot publish review results"),
                    retryable=False,
                )
                self.review_session_publish_failed.emit(review_error)
                self.error_occurred.emit(review_error)

        if self._task_runner is None:
            try:
                succeeded("sync", work())
            except Exception as error:
                failed("sync", error)
            return
        self._task_runner.submit(
            work,
            task_id=f"review_publish_{uuid.uuid4().hex}",
            on_succeeded=succeeded,
            on_failed=failed,
        )
