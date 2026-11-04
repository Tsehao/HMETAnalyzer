"""Service orchestrating AOI video tracking runs across frames."""

from __future__ import annotations

import uuid
from collections.abc import Callable
import logging
from pathlib import Path
from typing import Any, Optional, Sequence
import numpy as np

from headgaze_v01.application.aoi.frame_index_service import FrameIndexService
from headgaze_v01.application.aoi.initialization_service import AoiInitializationService
from headgaze_v01.application.aoi.library_service import AoiLibraryService
from headgaze_v01.application.aoi.models import (
    AoiMaskRevision,
    AoiTrackState,
    MaskSource,
    ReviewStatus,
    TrackState,
    TrackingRun,
)
from headgaze_v01.application.aoi.rle import decode_mask, encode_mask
from headgaze_v01.application.aoi.geometry import mask_to_bbox, mask_to_centroid, mask_area
from headgaze_v01.application.aoi.track_quality import (
    AdaptiveObjectQualityEvaluator,
    TrackQualityDecision,
    TrackQualityState,
)
from headgaze_v01.application.aoi.trackers.base import TrackedFrameResult, VideoObjectTracker
from headgaze_v01.application.aoi.trackers.cutie_adapter import CutieAdapter
from headgaze_v01.application.aoi.trackers.cutie_runtime_options import CutieRuntimeOptions
from headgaze_v01.application.aoi.tracking_result_writer import TrackingResultWriter
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest

logger = logging.getLogger(__name__)


class AoiTrackingService:
    def __init__(
        self,
        store: FilesystemStore,
        frame_index_service: FrameIndexService,
        init_service: AoiInitializationService,
        writer: Optional[TrackingResultWriter] = None,
        tracker: Optional[VideoObjectTracker] = None,
        tracker_lookup: Optional[Callable[[str], VideoObjectTracker]] = None,
        analysis_source_service: Any | None = None,
    ) -> None:
        self._store = store
        self._frame_index_service = frame_index_service
        self._init_service = init_service
        self._library_service = AoiLibraryService(store)
        self._writer = writer or TrackingResultWriter(store)
        self._tracker = tracker or CutieAdapter()
        self._tracker_lookup = tracker_lookup
        self._analysis_source_service = analysis_source_service

    def get_tracker(self, tracker_id: str) -> VideoObjectTracker:
        """Return the configured official tracker selected by the caller."""
        if self._tracker_lookup is not None:
            return self._tracker_lookup(tracker_id)
        if tracker_id != "cutie":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "XMem requires the tracking runtime registry to be configured.",
            )
        return self._tracker

    def run_tracking(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        tracker_id: str = "cutie",
        progress: Optional[Callable[[int, int, int], None]] = None,
        cutie_runtime_options: Optional[CutieRuntimeOptions] = None,
        cancellation: Optional[object] = None,
        analysis_source_id: str = "original_scene",
        visibility_validator: Optional[
            Callable[[int, str, Optional[np.ndarray]], object]
        ] = None,
    ) -> TrackingRun:
        logger.info(
            "AOI tracking started project_id=%s recording_id=%s tracker_id=%s analysis_source_id=%s aoi_count=%s start_frame=%s end_frame=%s",
            project_id,
            recording_id,
            tracker_id,
            analysis_source_id,
            len(aoi_ids),
            start_frame,
            end_frame,
        )
        self._raise_if_cancelled(cancellation)
        analysis_source_id = str(analysis_source_id or "original_scene")
        source = None
        if analysis_source_id != "original_scene":
            # Production callers must resolve the immutable catalog entry
            # before touching any video or anchor.  Object-backed test
            # harnesses without a resolver retain the historical structured
            # rejection instead of pretending external support exists.
            if self._analysis_source_service is None:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "AOI mapping is not source-aware for synced external video; "
                    "the analysis source resolver is not configured.",
                )
            source = self._analysis_source_service.resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    source_id=analysis_source_id,
                )
            )
            if not bool(getattr(source, "available", False)) or getattr(source, "kind", None) != "synced_external":
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_FOUND,
                    str(getattr(source, "unavailable_reason", None) or "The selected analysis source is not READY."),
                    recoverable=True,
                )

        # 1. Resolve the source-specific video.  External bundles deliberately
        # bypass the original frame index so a stale scene index cannot be
        # used for action-frame tracking.
        if source is None:
            self._frame_index_service.ensure_frame_index(project_id, recording_id)
            total_frames = self._frame_index_service.get_frame_count(project_id, recording_id)
        else:
            video_value = str(getattr(source, "video_path", "") or "")
            if not video_value or not Path(video_value).is_file():
                raise HeadGazeError(
                    ErrorCode.SOURCE_NOT_READABLE,
                    f"Selected external analysis video is missing: {video_value}",
                    recoverable=True,
                )
            total_frames = int(getattr(source, "total_frames", 0) or 0)
            if total_frames <= 0:
                raise HeadGazeError(
                    ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                    "Selected external analysis source has no usable frame count.",
                    recoverable=True,
                )

        s_frame = start_frame if start_frame is not None else 0
        e_frame = end_frame if end_frame is not None else total_frames - 1

        # 2. Gather anchors for selected AOIs
        anchors = self._init_service.list_anchors(
            project_id,
            recording_id,
            analysis_source_id,
        )
        existing_aoi_ids = {a.aoi_id for a in anchors}
        missing_aoi_ids = [aoi_id for aoi_id in aoi_ids if aoi_id not in existing_aoi_ids]
        if missing_aoi_ids:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Recording-local anchors are missing for AOIs "
                f"{missing_aoi_ids} in recording '{recording_id}'.",
            )
        active_anchors = [a for a in anchors if a.aoi_id in aoi_ids]

        if source is not None:
            expected_sha = str(getattr(source, "video_sha256", "") or "")
            for anchor in active_anchors:
                if str(getattr(anchor, "analysis_source_id", "original_scene")) != analysis_source_id:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"AOI anchor '{anchor.aoi_id}' is pinned to a different analysis source.",
                    )
                anchor_sha = str(getattr(anchor, "source_video_sha256", "") or "")
                if expected_sha and anchor_sha != expected_sha:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        f"AOI anchor '{anchor.aoi_id}' does not match the selected source video fingerprint.",
                        recoverable=True,
                    )
                for field, expected in (
                    ("analysis_source_kind", "synced_external"),
                    ("transfer_run_id", str(getattr(source, "transfer_run_id", "") or "")),
                    ("alignment_id", str(getattr(source, "alignment_id", "") or "")),
                    ("event_projection_id", str(getattr(source, "event_projection_id", "") or "")),
                ):
                    actual = str(getattr(anchor, field, "") or "")
                    if not expected or actual != expected:
                        raise HeadGazeError(
                            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                            f"AOI anchor '{anchor.aoi_id}' provenance field '{field}' does not match the selected source.",
                            recoverable=True,
                        )
                try:
                    resolved_ref = self._library_service.resolve_reference(
                        project_id, anchor.aoi_id, recording_id, analysis_source_id
                    )
                except AttributeError:
                    # The tracking service has no library dependency in older
                    # injected test harnesses; production is wired below.
                    resolved_ref = True
                if resolved_ref is None:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        f"AOI '{anchor.aoi_id}' has no reference for source '{analysis_source_id}'.",
                        recoverable=True,
                    )
                try:
                    aoi = self._library_service.get_aoi(project_id, anchor.aoi_id)
                    reference = next(
                        (
                            item
                            for item in tuple(getattr(aoi, "references", ()))
                            if item.reference_id == resolved_ref.reference_id
                        ),
                        None,
                    )
                except (HeadGazeError, ValueError, AttributeError) as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        f"AOI '{anchor.aoi_id}' source reference could not be loaded.",
                        recoverable=True,
                    ) from error
                if reference is None:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        f"AOI '{anchor.aoi_id}' source reference is missing.",
                        recoverable=True,
                    )
                reference_source = source
                reference_source_recording = str(
                    getattr(resolved_ref, "source_recording_id", "") or recording_id
                )
                if reference_source_recording != recording_id:
                    try:
                        reference_source = self._analysis_source_service.resolve_source(
                            ResolveAnalysisSourceRequest(
                                project_id=project_id,
                                recording_id=reference_source_recording,
                                source_id=analysis_source_id,
                            )
                        )
                    except Exception as error:
                        raise HeadGazeError(
                            ErrorCode.SOURCE_NOT_FOUND,
                            f"AOI '{anchor.aoi_id}' source reference recording is unavailable.",
                            recoverable=True,
                        ) from error
                expected_reference_fields = {
                    "analysis_source_id": analysis_source_id,
                    "analysis_source_kind": "synced_external",
                    "source_video_sha256": str(getattr(reference_source, "video_sha256", "") or ""),
                    "transfer_run_id": str(getattr(reference_source, "transfer_run_id", "") or ""),
                    "alignment_id": str(getattr(reference_source, "alignment_id", "") or ""),
                    "event_projection_id": str(getattr(reference_source, "event_projection_id", "") or ""),
                }
                for field, expected in expected_reference_fields.items():
                    actual = str(getattr(reference, field, "") or "")
                    if not expected or actual != expected:
                        raise HeadGazeError(
                            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                            f"AOI '{anchor.aoi_id}' source reference provenance field '{field}' does not match the selected source.",
                            recoverable=True,
                        )

        if not active_anchors:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"No anchors configured for requested AOIs {list(aoi_ids)}.",
            )

        # Use primary anchor frame
        primary_anchor = active_anchors[0]
        anchor_frame_idx = primary_anchor.frame_idx
        # Cutie is stateful: even when the requested output window starts
        # after the anchor (or ends before it), inference must still traverse
        # every intermediate frame to reach that window.  Those warm-up
        # frames count as work but are not published outside [s_frame,e_frame].
        backward_start = anchor_frame_idx - 1
        backward_total = max(0, anchor_frame_idx - s_frame)
        forward_start = anchor_frame_idx + 1
        forward_total = max(0, e_frame - anchor_frame_idx)
        total_work = backward_total + forward_total

        # Decode initial masks
        initial_masks: dict[str, np.ndarray] = {}
        for a in active_anchors:
            initial_masks[a.aoi_id] = decode_mask(a.mask_rle)

        visibility_options = cutie_runtime_options or CutieRuntimeOptions()
        quality_evaluators = {
            aoi_id: AdaptiveObjectQualityEvaluator(
                initial_masks[aoi_id],
                warmup_frames=visibility_options.quality_warmup_frames,
                lost_after_bad_frames=visibility_options.quality_lost_after_bad_frames,
                reacquisition_confirmation_frames=(
                    visibility_options.quality_reacquisition_confirmation_frames
                ),
            )
            for aoi_id in aoi_ids
        }
        last_accepted_masks = {
            aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()
        }
        last_output_masks = {
            aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()
        }
        # Trusted state is deliberately independent from ordinary Cutie
        # acceptance.  It starts at the user-provided anchor and changes only
        # after an externally validated reacquisition is confirmed.
        last_trusted_masks = {
            aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()
        }

        def reset_quality_history() -> None:
            for aoi_id in aoi_ids:
                quality_evaluators[aoi_id].reset_to_anchor()
            last_accepted_masks.clear()
            last_accepted_masks.update(
                {aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()}
            )
            last_output_masks.clear()
            last_output_masks.update(
                {aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()}
            )
            last_trusted_masks.clear()
            last_trusted_masks.update(
                {aoi_id: np.asarray(mask).copy() for aoi_id, mask in initial_masks.items()}
            )

        memory_discarded = False

        def discard_untrusted_tracker_memory() -> None:
            nonlocal memory_discarded
            if tracker_id != "cutie" or memory_discarded:
                return
            discard = getattr(tracker, "discard_untrusted_memory", None)
            if callable(discard):
                discard()
            memory_discarded = True

        def reanchor_tracker(frame_idx: int) -> None:
            nonlocal memory_discarded
            reanchor = getattr(tracker, "reanchor", None)
            if callable(reanchor):
                reanchor(
                    frame_idx,
                    {aoi_id: np.asarray(mask).copy() for aoi_id, mask in last_trusted_masks.items()},
                )
                memory_discarded = False
                return
            allow_memory = getattr(tracker, "set_memory_update_allowed", None)
            if callable(allow_memory):
                allow_memory(True)
            memory_discarded = False

        # 3. Locate scene video using the same package resolver as frame
        # indexing and sync preview.  Imported recordings use ``source/``;
        # legacy packages may still use ``raw/`` or the recording root.
        video_path = str(
            getattr(source, "video_path", "")
            if source is not None
            else self._frame_index_service.locate_scene_video(project_id, recording_id)
        )

        # 4. Initialize tracker and propagate
        tracker = self.get_tracker(tracker_id)
        if tracker_id == "cutie" and cutie_runtime_options is not None:
            configure_runtime = getattr(tracker, "configure_runtime", None)
            if callable(configure_runtime):
                configure_runtime(cutie_runtime_options)
        track_states: list[AoiTrackState] = []
        mask_revisions: list[AoiMaskRevision] = []
        run_id = f"RUN_{uuid.uuid4().hex[:6].upper()}"
        run = TrackingRun(
            run_id=run_id,
            recording_id=recording_id,
            tracker=tracker_id,
            start_frame=s_frame,
            end_frame=e_frame,
            anchor_frame=anchor_frame_idx,
            aoi_ids=list(aoi_ids),
            analysis_source_id=analysis_source_id,
            analysis_source_kind=(
                str(getattr(source, "kind", "synced_external"))
                if source is not None
                else "original_scene"
            ),
            source_video_sha256=(
                str(getattr(source, "video_sha256", "") or "") or None
                if source is not None
                else None
            ),
            transfer_run_id=(getattr(source, "transfer_run_id", None) if source is not None else None),
            alignment_id=(getattr(source, "alignment_id", None) if source is not None else None),
            event_projection_id=(getattr(source, "event_projection_id", None) if source is not None else None),
        )
        logger.info(
            "AOI tracking run initialized run_id=%s anchor_frame=%s frame_range=%s-%s total_work=%s",
            run_id,
            anchor_frame_idx,
            s_frame,
            e_frame,
            total_work,
        )
        begin_tracking_run = getattr(self._writer, "begin_tracking_run", None)
        batch_session = (
            begin_tracking_run(project_id, recording_id, run)
            if callable(begin_tracking_run)
            else None
        )
        pending_states: list[AoiTrackState] = []
        pending_masks: list[AoiMaskRevision] = []
        completed_work = 0

        def flush_pending() -> None:
            if batch_session is None or not (pending_states or pending_masks):
                return
            batch_session.append(pending_states, pending_masks)
            pending_states.clear()
            pending_masks.clear()

        def append_frame(
            frame_res,
            *,
            persist: bool = True,
            count_as_work: bool = True,
        ) -> None:
            nonlocal completed_work
            self._raise_if_cancelled(cancellation)
            f_idx = frame_res.frame_idx
            reacquired = False
            all_current_masks_accepted = True
            for aoi_id in aoi_ids:
                mask = frame_res.aoi_masks.get(aoi_id)
                score = frame_res.model_scores.get(aoi_id)
                if mask is not None:
                    last_output_masks[aoi_id] = np.asarray(mask).copy()
                if tracker_id == "cutie":
                    evaluator = quality_evaluators[aoi_id]
                    decision = evaluator.evaluate(mask, raw_score=score)
                    if (
                        decision.requires_external_validation
                        and visibility_validator is not None
                    ):
                        set_context = getattr(
                            visibility_validator, "set_trusted_context", None
                        )
                        if not callable(set_context):
                            # Backward-compatible callback name; the value is
                            # still the trusted mask, never the latest raw
                            # accepted Cutie mask.
                            set_context = getattr(
                                visibility_validator, "set_last_accepted_mask", None
                            )
                        if callable(set_context):
                            try:
                                set_context(
                                    f_idx,
                                    aoi_id,
                                    last_trusted_masks.get(aoi_id),
                                )
                            except Exception:
                                pass
                        try:
                            validation_result = visibility_validator(
                                f_idx, aoi_id, mask
                            )
                        except Exception:
                            validation_result = False
                        external_validated, replacement_mask = (
                            self._normalize_visibility_validation(
                                validation_result,
                                expected_shape=initial_masks[aoi_id].shape,
                            )
                        )
                        if replacement_mask is not None:
                            mask = replacement_mask
                        decision = evaluator.evaluate(
                            mask,
                            raw_score=score,
                            external_validated=external_validated,
                        )
                else:
                    has_pixels = mask is not None and np.sum(mask) > 0
                    decision = TrackQualityDecision(
                        accepted=has_pixels,
                        state=(
                            TrackQualityState.TRACKED
                            if has_pixels
                            else TrackQualityState.LOST
                        ),
                        quality_score=1.0 if has_pixels else 0.0,
                        reason="non_cutie_tracker_mask_presence",
                    )
                is_visible = decision.accepted
                if is_visible and mask is not None:
                    last_accepted_masks[aoi_id] = np.asarray(mask).copy()
                    if decision.reacquired:
                        last_trusted_masks[aoi_id] = np.asarray(mask).copy()
                elif tracker_id == "cutie":
                    discard_untrusted_tracker_memory()
                    all_current_masks_accepted = False
                reacquired = reacquired or decision.reacquired
                if not persist:
                    continue

                if is_visible:
                    state = TrackState.VISIBLE
                elif decision.state in {
                    TrackQualityState.UNCERTAIN,
                    TrackQualityState.REACQUIRING,
                }:
                    state = TrackState.UNKNOWN
                else:
                    state = TrackState.NOT_VISIBLE
                if is_visible and mask is not None:
                    h, w = mask.shape[:2]
                    rle = encode_mask(mask)
                    bx, by, bw, bh = mask_to_bbox(mask)
                    cx, cy = mask_to_centroid(mask)
                    area = mask_area(mask)

                    revision = AoiMaskRevision(
                        recording_id=recording_id,
                        frame_idx=f_idx,
                        aoi_id=aoi_id,
                        revision=0,
                        is_active=True,
                        source=MaskSource.AUTO,
                        mask_height=h,
                        mask_width=w,
                        rle_counts=rle,
                        bbox_x=bx,
                        bbox_y=by,
                        bbox_w=bw,
                        bbox_h=bh,
                        centroid_x=cx,
                        centroid_y=cy,
                        area=area,
                        model_score_raw=score,
                        run_id=run_id,
                        analysis_source_id=analysis_source_id,
                        analysis_source_kind=(
                            str(getattr(source, "kind", "synced_external"))
                            if source is not None
                            else "original_scene"
                        ),
                        source_video_sha256=(
                            str(getattr(source, "video_sha256", "") or "") or None
                            if source is not None
                            else None
                        ),
                        transfer_run_id=(getattr(source, "transfer_run_id", None) if source is not None else None),
                        alignment_id=(getattr(source, "alignment_id", None) if source is not None else None),
                        event_projection_id=(getattr(source, "event_projection_id", None) if source is not None else None),
                    )
                    if batch_session is None:
                        mask_revisions.append(revision)
                    else:
                        pending_masks.append(revision)

                track_state = AoiTrackState(
                    recording_id=recording_id,
                    frame_idx=f_idx,
                    aoi_id=aoi_id,
                    run_id=run_id,
                    state=state,
                    active_revision=0 if is_visible else None,
                    model_score_raw=score,
                    quality_score=decision.quality_score,
                    review_priority=0.0 if is_visible else 0.9,
                    review_status=ReviewStatus.UNREVIEWED,
                    analysis_source_id=analysis_source_id,
                    analysis_source_kind=(
                        str(getattr(source, "kind", "synced_external"))
                        if source is not None
                        else "original_scene"
                    ),
                    source_video_sha256=(
                        str(getattr(source, "video_sha256", "") or "") or None
                        if source is not None
                        else None
                    ),
                    transfer_run_id=(
                        getattr(source, "transfer_run_id", None)
                        if source is not None
                        else None
                    ),
                    alignment_id=(
                        getattr(source, "alignment_id", None)
                        if source is not None
                        else None
                    ),
                    event_projection_id=(
                        getattr(source, "event_projection_id", None)
                        if source is not None
                        else None
                    ),
                )
                if batch_session is None:
                    track_states.append(track_state)
                else:
                    pending_states.append(track_state)

            if reacquired and all_current_masks_accepted:
                reanchor_tracker(f_idx)

            if persist and batch_session is not None and len(pending_states) >= 256:
                flush_pending()

            if count_as_work:
                completed_work += 1
            if count_as_work and progress is not None:
                try:
                    progress(completed_work, total_work, f_idx)
                except Exception:
                    # A progress observer must never invalidate a tracking run.
                    pass

        try:
            self._raise_if_cancelled(cancellation)
            # The anchor is the model's seed frame, not a propagated frame.
            # Keep it in the persisted result whenever it falls inside the
            # requested window so downstream Review/video rendering has a
            # continuous frame domain from start_frame through end_frame.
            if s_frame <= anchor_frame_idx <= e_frame:
                append_frame(
                    TrackedFrameResult(
                        frame_idx=anchor_frame_idx,
                        aoi_masks=initial_masks,
                        model_scores={},
                    ),
                    count_as_work=False,
                )
            tracker.initialize(video_path, anchor_frame_idx, initial_masks)
            if s_frame < anchor_frame_idx:
                for frame_res in tracker.propagate(
                    backward_start,
                    s_frame,
                    direction="backward",
                    cancellation=cancellation,
                ):
                    append_frame(
                        frame_res,
                        persist=s_frame <= frame_res.frame_idx <= e_frame,
                    )
                if e_frame > anchor_frame_idx:
                    reset_quality_history()
                    reset_validator = getattr(visibility_validator, "reset", None)
                    if callable(reset_validator):
                        reset_validator()
                    memory_discarded = False
                    tracker.reset()
                    tracker.initialize(video_path, anchor_frame_idx, initial_masks)
            if e_frame > anchor_frame_idx:
                for frame_res in tracker.propagate(
                    forward_start,
                    e_frame,
                    direction="forward",
                    cancellation=cancellation,
                ):
                    append_frame(
                        frame_res,
                        persist=s_frame <= frame_res.frame_idx <= e_frame,
                    )
            self._raise_if_cancelled(cancellation)
        except Exception:
            logger.exception("AOI tracking failed run_id=%s", run_id)
            if batch_session is not None:
                batch_session.abort()
            raise
        finally:
            logger.debug("AOI tracking tracker reset run_id=%s", run_id)
            tracker.reset()

        if batch_session is None:
            self._writer.save_tracking_run(project_id, recording_id, run, track_states, mask_revisions)
        else:
            try:
                flush_pending()
                batch_session.commit()
            except Exception:
                logger.exception("AOI tracking result commit failed run_id=%s", run_id)
                batch_session.abort()
                raise
        logger.info(
            "AOI tracking completed run_id=%s recording_id=%s",
            run_id,
            recording_id,
        )
        return run

    @staticmethod
    def _raise_if_cancelled(cancellation: Optional[object]) -> None:
        """Abort before writing more output when the owning job is cancelled."""
        if cancellation is None:
            return
        checker = getattr(cancellation, "is_cancelled", None)
        if not callable(checker):
            checker = getattr(cancellation, "is_cancel_requested", None)
        if callable(checker) and checker():
            raise HeadGazeError(ErrorCode.JOB_CANCELLED, "AOI tracking cancelled")

    @staticmethod
    def _normalize_visibility_validation(
        result: object,
        *,
        expected_shape: tuple[int, int],
    ) -> tuple[bool, Optional[np.ndarray]]:
        """Normalize boolean or externally produced mask validation.

        A DINO/SAM2 reacquirer may return a binary mask instead of ``True``.
        That mask must be validated and then passed through the same quality
        evaluator; otherwise Cutie's already-drifted mask would be accepted
        and used for reanchoring.  Boolean callbacks remain supported for
        existing integrations and tests.
        """
        if isinstance(result, np.ndarray):
            candidate = np.asarray(result)
            if candidate.ndim != 2 or candidate.shape != expected_shape:
                return False, None
            candidate = (candidate > 0).astype(np.uint8)
            if not np.any(candidate):
                return False, None
            return True, candidate
        if result is None:
            return False, None
        return bool(result), None
