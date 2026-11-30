"""Review batch creation, execution, cancellation and progress.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import AoiMaskRevision, AoiTrackState, CorrectionRequest, MaskSource, ReviewEditType, ReviewRebuildResult, ReviewRevisionValidationError, TrackedFrameResult, TrackState
from hmet_analyzer.application.dto.review import ReviewBatchResultView, ReviewBatchView, ReviewBatchProgressView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class ReviewBatchesMixin:
    """Review batch creation, execution, cancellation and progress."""

    def create_review_batch(
        self,
        project_id: str,
        draft_ids: tuple[str, ...],
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> ReviewBatchView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewBatchesMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewBatchesMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            batch = self._review_revisions.create_batch(
                project_id,
                draft_ids,
                publish_for_statistics=publish_for_statistics,
                idempotency_key=idempotency_key,
            )
            return self._review_batch_view(batch)
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_BATCH_INVALID",
                title=QCoreApplication.translate("ReviewBatchesMixin", "Invalid review batch"),
                message=str(error),
                retryable=False,
            ) from error

    def _run_review_rebuild_executor(
        self,
        source,
        parent,
        drafts,
        *,
        progress=None,
        cancellation=None,
    ) -> ReviewRebuildResult:
        """Run Review rebuild drafts through the existing Cutie backend.

        This method is an artifact projector, not a second tracking pipeline:
        frame propagation is delegated to ``CutiePropagationBackend`` and the
        returned masks/states are merged into one complete child snapshot.
        Non-contiguous selections are executed one closed interval at a time.
        The accepted SAM2 reference is the anchor for the interval that
        contains it; every other interval must provide a real local anchor
        from the parent object's mask.  This prevents Cutie from silently
        propagating through an unselected fixation gap.
        """
        if self._review_revisions is None:
            raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewBatchesMixin", "Review revision service is unavailable"))
        rebuild_drafts = tuple(
            draft for draft in drafts if draft.operation is ReviewEditType.REBUILD
        )
        if not rebuild_drafts:
            raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewBatchesMixin", "Review rebuild executor received no REBUILD draft"))

        backend = self._engine.create_cutie_propagation_backend()
        # ReviewRevisionService validates these fields at its commit boundary;
        # carry the frozen source snapshot onto every newly propagated row so
        # an external child cannot be mistaken for scene-space output.
        source_provenance = {
            "analysis_source_id": str(
                getattr(source, "analysis_source_id", "original_scene")
                or "original_scene"
            ),
            "analysis_source_kind": str(
                getattr(source, "analysis_source_kind", "original_scene")
                or "original_scene"
            ),
            "source_video_sha256": getattr(source, "video_sha256", None),
            "transfer_run_id": getattr(source, "transfer_run_id", None) or None,
            "alignment_id": getattr(source, "alignment_id", None) or None,
            "event_projection_id": getattr(source, "event_projection_id", None) or None,
        }
        rebuild_video_path = None
        if str(getattr(source, "analysis_source_id", "original_scene")) != "original_scene":
            resolve_source = getattr(self._engine, "resolve_analysis_source", None)
            if not callable(resolve_source):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "external Review rebuild requires the AnalysisSource resolver")
                )
            try:
                resolved_source = resolve_source(
                    ResolveAnalysisSourceRequest(
                        project_id=source.project_id,
                        recording_id=source.recording_id,
                        source_id=source.analysis_source_id,
                    )
                )
            except Exception as error:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "the selected external Review source is unavailable")
                ) from error
            rebuild_video_path = str(getattr(resolved_source, "video_path", "") or "")
            if (
                not bool(getattr(resolved_source, "available", False))
                or str(getattr(resolved_source, "kind", "")) != "synced_external"
                or not rebuild_video_path
                or not Path(rebuild_video_path).is_file()
            ):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "the selected external Review source video is unavailable")
                )
        masks = list(
            self._review_revisions.materialize_effective_masks(
                source,
                version_id=parent.version_id,
            )
        )
        track_states = list(parent.track_states)

        total_frames = sum(draft.selection.frame_count for draft in rebuild_drafts)
        completed_frames = 0
        for draft in rebuild_drafts:
            reference = draft.reference
            target_aoi_id = str(draft.target_aoi_id or "").strip()
            if reference is None or not target_aoi_id:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "REBUILD draft '{draft_id}' has no accepted reference").format(draft_id=draft.draft_id)
                )
            if reference.target_aoi_id != target_aoi_id:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "REBUILD draft '{draft_id}' reference target does not match").format(draft_id=draft.draft_id)
                )
            if not draft.selection.ranges:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "REBUILD draft '{draft_id}' has no selected frames").format(draft_id=draft.draft_id)
                )

            reference_mask = HeadGazeEngine.decode_review_reference_mask(reference)
            object_masks = [
                item
                for item in masks
                if item.aoi_id != "__fixation__"
                and (
                    item.object_id == draft.object_id
                    or (
                        item.object_id is None
                        and draft.source_aoi_id is not None
                        and item.aoi_id == draft.source_aoi_id
                    )
                )
                and item.is_active
            ]
            for range_start, range_end in draft.selection.ranges:
                self._check_review_cancellation(cancellation)
                selected_frames = set(range(range_start, range_end + 1))
                if range_start <= reference.source_frame_index <= range_end:
                    anchor_frame = reference.source_frame_index
                    seed_mask = reference_mask
                else:
                    # A different fixation must be seeded by a mask that was
                    # actually observed inside that interval.  Reusing the
                    # reference pixels at another location would be a silent
                    # coordinate-space error, so fail with an actionable
                    # validation message when no local anchor exists.
                    local_candidates = [
                        item
                        for item in object_masks
                        if range_start <= item.frame_idx <= range_end
                    ]
                    if not local_candidates:
                        raise ReviewRevisionValidationError(
                            QCoreApplication.translate("ReviewBatchesMixin", "REBUILD selection range [{range_start}, {range_end}] has no local anchor mask; select a reference in this fixation or provide local anchor data").format(range_start=range_start, range_end=range_end)
                        )
                    local_anchor = min(
                        local_candidates,
                        key=lambda item: (
                            abs(item.frame_idx - (range_start + range_end) / 2),
                            item.frame_idx,
                        ),
                    )
                    seed_mask = HeadGazeEngine.decode_review_anchor_mask(
                        local_anchor.rle_counts,
                        frame_idx=local_anchor.frame_idx,
                    )
                    anchor_frame = int(local_anchor.frame_idx)

                HeadGazeEngine.require_review_seed_shape(
                    seed_mask,
                    expected_shape=(reference.frame_height, reference.frame_width),
                    anchor_frame=anchor_frame,
                )
                request = CorrectionRequest(
                    correction_id=f"{draft.draft_id}:{range_start}-{range_end}",
                    mapping_run_id=source.mapping_run_id,
                    branch_id=draft.branch_id,
                    base_version_id=parent.version_id,
                    aoi_id=target_aoi_id,
                    start_frame=range_start,
                    anchor_frame=anchor_frame,
                    end_frame=range_end,
                    method="REVIEW_SAM2",
                    seed_mask_reference=reference.reference_id,
                )

                def on_frame_progress(current: int, start: int, end: int) -> None:
                    if progress is None:
                        return
                    span = max(1, end - start + 1)
                    local = max(0, min(span, current - start + 1))
                    fraction = (completed_frames + local) / max(1, total_frames)
                    progress(fraction, current, start, end, draft)

                results = backend.propagate_for_recording(
                    source.project_id,
                    source.recording_id,
                    request,
                    seed_mask,
                    progress=on_frame_progress,
                    cancellation=cancellation,
                    video_path=(
                        rebuild_video_path
                        if rebuild_video_path is not None
                        else None
                    ),
                )

                masks = [
                    item
                    for item in masks
                    if not (
                        item.frame_idx in selected_frames
                        and item.aoi_id != "__fixation__"
                        and (
                            item.object_id == draft.object_id
                            or (
                                item.object_id is None
                                and draft.source_aoi_id is not None
                                and item.aoi_id == draft.source_aoi_id
                            )
                        )
                    )
                ]
                if draft.source_aoi_id:
                    track_states = [
                        item
                        for item in track_states
                        if not (
                            item.frame_idx in selected_frames
                            and item.aoi_id == draft.source_aoi_id
                        )
                    ]

                emitted_frames: set[int] = set()
                for result in results:
                    if not isinstance(result, TrackedFrameResult):
                        raise TypeError(
                            QCoreApplication.translate("ReviewBatchesMixin", "Cutie propagation backend must yield TrackedFrameResult values")
                        )
                    frame_idx = int(result.frame_idx)
                    if frame_idx not in selected_frames:
                        continue
                    emitted_frames.add(frame_idx)
                    mask = result.aoi_masks.get(target_aoi_id)
                    score = result.model_scores.get(target_aoi_id)
                    visible = HeadGazeEngine.review_mask_is_visible(mask)
                    track_states.append(
                        AoiTrackState(
                            recording_id=source.recording_id,
                            frame_idx=frame_idx,
                            aoi_id=target_aoi_id,
                            run_id=f"review_rebuild:{draft.draft_id}",
                            frame_time_us=result.frame_time_us,
                            frame_pts=result.frame_pts,
                            state=TrackState.VISIBLE if visible else TrackState.NOT_VISIBLE,
                            active_revision=0 if visible else None,
                            model_score_raw=score,
                            quality_score=score,
                            review_priority=0.0 if score is not None and score >= 0.8 else 0.8,
                            **source_provenance,
                        )
                    )
                    if not visible or mask is None:
                        continue
                    measured = HeadGazeEngine.measure_review_mask(
                        mask,
                        frame_idx=frame_idx,
                        expected_shape=(reference.frame_height, reference.frame_width),
                    )
                    masks.append(
                        AoiMaskRevision(
                            recording_id=source.recording_id,
                            frame_idx=frame_idx,
                            aoi_id=target_aoi_id,
                            object_id=draft.object_id,
                            frame_time_us=result.frame_time_us,
                            frame_pts=result.frame_pts,
                            revision=0,
                            is_active=True,
                            source=(
                                MaskSource.SAM_REFINED
                                if frame_idx == reference.source_frame_index
                                else MaskSource.RETRACKED
                            ),
                            mask_height=measured.mask_height,
                            mask_width=measured.mask_width,
                            rle_counts=measured.rle_counts,
                            bbox_x=measured.bbox_x,
                            bbox_y=measured.bbox_y,
                            bbox_w=measured.bbox_w,
                            bbox_h=measured.bbox_h,
                            centroid_x=measured.centroid_x,
                            centroid_y=measured.centroid_y,
                            area=measured.area,
                            model_score_raw=score,
                            run_id=f"review_rebuild:{draft.draft_id}",
                            **source_provenance,
                        )
                    )
                missing = selected_frames - emitted_frames
                if missing:
                    raise ReviewRevisionValidationError(
                        QCoreApplication.translate("ReviewBatchesMixin", "REBUILD propagation returned no result for selected frames: {value}").format(value=sorted(missing)[:5])
                    )
                completed_frames += len(selected_frames)

        return ReviewRebuildResult(
            masks=tuple(
                sorted(masks, key=lambda item: (item.frame_idx, item.aoi_id, item.object_id or ""))
            ),
            track_states=tuple(
                sorted(track_states, key=lambda item: (item.frame_idx, item.aoi_id))
            ),
        )

    @staticmethod
    def _check_review_cancellation(cancellation) -> None:
        """Raise before starting another local propagation interval."""
        token = getattr(cancellation, "token", cancellation)
        if token is None:
            return
        checker = getattr(token, "is_cancel_requested", None)
        if callable(checker) and checker():
            raise RuntimeError(QCoreApplication.translate("ReviewBatchesMixin", "Review batch cancelled"))
        legacy_checker = getattr(token, "is_cancelled", None)
        if callable(legacy_checker) and legacy_checker():
            raise RuntimeError(QCoreApplication.translate("ReviewBatchesMixin", "Review batch cancelled"))

    def execute_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch_id: str,
        created_by: str | None = None,
        progress=None,
        cancellation=None,
    ) -> ReviewBatchResultView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewBatchesMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewBatchesMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            batch = self._review_revisions.get_batch(project_id, recording_id, batch_id)
            parent_version_id = batch.recording_parent_versions.get(recording_id)
            if not parent_version_id:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "review batch does not contain the selected recording")
                )
            parent = self._engine.get_mapping_version(
                project_id, recording_id, parent_version_id
            )
            source = self._revision_source_for_version(project_id, recording_id, parent)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewBatchesMixin", "the batch parent has no fixation/matching source")
                )
            def rebuild_executor(received_source, received_parent, received_drafts):
                return self._run_review_rebuild_executor(
                    received_source,
                    received_parent,
                    received_drafts,
                    progress=(
                        self._review_batch_progress_callback(
                            batch,
                            recording_id,
                            progress,
                        )
                        if progress is not None
                        else None
                    ),
                    cancellation=cancellation,
                )

            result = self._review_revisions.execute_batch(
                project_id,
                batch_id,
                source=source,
                created_by=created_by,
                rebuild_executor=rebuild_executor,
                progress=(
                    self._review_batch_progress_callback(
                        batch,
                        recording_id,
                        progress,
                    )
                    if progress is not None
                    else None
                ),
                cancellation=cancellation,
            )
            return ReviewBatchResultView(
                batch=self._review_batch_view(result.batch),
                versions=tuple(self._version_view(item) for item in result.versions),
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, OSError, RuntimeError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_BATCH_EXECUTION_FAILED",
                title=QCoreApplication.translate("ReviewBatchesMixin", "Running the review batch failed"),
                message=str(error),
                retryable=True,
            ) from error

    @staticmethod
    def _review_batch_progress_callback(batch, recording_id: str, callback):
        def report(fraction: float, current: int, start: int, end: int, draft) -> None:
            callback(
                ReviewBatchProgressView(
                    batch_id=batch.batch_id,
                    recording_id=recording_id,
                    draft_id=draft.draft_id,
                    current_frame=int(current),
                    range_start=int(start),
                    range_end=int(end),
                    overall_fraction=max(0.0, min(1.0, float(fraction))),
                    status="running",
                    message=QCoreApplication.translate("ReviewBatchesMixin", "{value} · frame {current}/{end}").format(value=draft.operation.value, current=current, end=end),
                )
            )
        return report
