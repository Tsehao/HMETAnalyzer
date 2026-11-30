"""Review references and edit drafts (unassign, rebuild, fixation decision).

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import FrameRangeSelection, ReviewDraftStatus, ReviewEditType, ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import ReviewDraftView, ReviewReferenceView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class ReviewDraftsMixin:
    """Review references and edit drafts (unassign, rebuild, fixation decision)."""

    def accept_review_reference(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        candidate: object,
        version_id: str | None = None,
        scope_recording_ids: tuple[str, ...] = (),
    ) -> ReviewReferenceView:
        """Persist one accepted SAM2 candidate outside the AOI Library."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping version has no fixation/matching source")
                )
            if bool(getattr(candidate, "is_fallback", False)):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "fallback masks cannot be accepted as a Review reference")
                )
            candidate_frame = int(getattr(candidate, "frame_idx", -1))
            if candidate_frame != int(frame_index):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "accepted reference frame does not match the paused frame")
                )
            mask_rle = str(getattr(candidate, "mask_rle", "") or "").strip()
            if not mask_rle:
                raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewDraftsMixin", "accepted Review reference requires a non-empty mask"))
            reference = self._review_revisions.save_reference(
                source,
                target_aoi_id=str(target_aoi_id).strip(),
                source_frame_index=candidate_frame,
                mask_rle=mask_rle,
                frame_width=int(getattr(candidate, "mask_width", None) or source.video_width),
                frame_height=int(getattr(candidate, "mask_height", None) or source.video_height),
                source_method=str(getattr(candidate, "backend", None) or "SAM2"),
                model_name=str(getattr(candidate, "model_name", None) or "SAM2"),
                model_version=str(getattr(candidate, "model_version", None) or ""),
                checkpoint=str(getattr(candidate, "checkpoint", None) or ""),
                prompt_points=tuple(getattr(candidate, "points", ()) or ()),
                point_labels=tuple(getattr(candidate, "point_labels", ()) or ()),
                scope_recording_ids=tuple(scope_recording_ids),
            )
            return self._review_reference_view(reference)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_REFERENCE_ACCEPT_FAILED",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Cannot save the review reference"),
                message=str(error),
                retryable=False,
            ) from error

    def create_unassign_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Create a fixation-scoped UNASSIGN tombstone for Page7."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping run has no version graph"))
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping version has no fixation/matching source")
                )
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            frame = int(frame_index)
            assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
                and item.aoi_id is not None
                and (not aoi_id or item.aoi_id == aoi_id)
                and (not object_id or item.object_id == object_id)
            ]
            object_ids = tuple(dict.fromkeys(item.object_id for item in assignments))
            if not object_ids:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the paused frame has no active AOI assignment for the selected card")
                )
            if len(object_ids) > 1:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the paused frame has multiple mapped objects; select one object before unassigning")
                )
            selected_object_id = object_ids[0]
            selected_assignment = assignments[0]
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            matching_fixations = [
                item
                for item in fixations
                if selected_object_id in item.object_ids
                and item.start_frame <= frame <= item.end_frame
            ]
            if len(matching_fixations) != 1:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the paused frame does not resolve to exactly one fixation")
                )
            fixation = matching_fixations[0]
            ranges = tuple(selection_ranges) or (
                (fixation.start_frame, fixation.end_frame),
            )
            fixation_ids = tuple(
                dict.fromkeys(
                    item.fixation_id
                    for item in fixations
                    if any(
                        not (item.end_frame < start or item.start_frame > end)
                        for start, end in ranges
                    )
                )
            ) or (fixation.fixation_id,)
            selection = FrameRangeSelection(
                ranges=ranges,
                fixation_ids=fixation_ids,
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            )
            # A historical version is a valid immutable review base even when
            # its original branch has advanced.  Ensure a writable fork whose
            # head is exactly the selected version so the commit CAS remains
            # strict and the historical branch is never overwritten.
            branch = self._engine.ensure_mapping_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            key = str(idempotency_key or "").strip() or (
                f"review-unassign:{selected.version_id}:{selected_object_id}:"
                f"{selection.ranges}:{aoi_id or selected_assignment.aoi_id}"
            )
            draft = self._review_revisions.create_unassign_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                object_id=selected_object_id,
                selection=selection,
                source_aoi_id=aoi_id or selected_assignment.aoi_id,
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_UNASSIGN_INVALID",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Cannot stage the AOI unlink"),
                message=str(error),
                retryable=False,
            ) from error

    def create_rebuild_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        target_aoi_id: str,
        reference_id: str,
        aoi_id: str | None = None,
        object_id: str | None = None,
        version_id: str | None = None,
        selection_ranges: tuple[tuple[int, int], ...] = (),
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Persist a REBUILD draft tied to an accepted Review reference."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping run has no version graph"))
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(project_id, recording_id, selected)
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping version has no fixation/matching source")
                )
            reference = self._review_revisions.load_reference(
                project_id, recording_id, reference_id
            )
            if reference.target_aoi_id != str(target_aoi_id).strip():
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "accepted reference target AOI does not match the rebuild target")
                )
            effective = self._review_revisions.get_effective_snapshot(
                source, version_id=selected.version_id
            )
            frame = int(frame_index)
            # A REBUILD changes a fixation's AOI assignment. It must be
            # anchored to the frozen tracking object, not to a pre-existing
            # assignment for the *target* AOI: requiring the latter made the
            # correction path unusable precisely when the original mapping
            # was wrong or had already been unassigned. Effective snapshots
            # retain tombstone rows for this purpose, so an explicit frozen
            # object remains a valid anchor even with ``aoi_id=None``.
            assignments = [
                item
                for item in effective.assignments
                if item.frame_index == frame
                and (not object_id or item.object_id == object_id)
            ]
            object_ids = tuple(dict.fromkeys(item.object_id for item in assignments))
            if len(object_ids) != 1:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the paused frame must resolve to exactly one tracked object before rebuilding; freeze the fixation again and select its object")
                )
            selected_object_id = object_ids[0]
            selected_assignment = assignments[0]
            fixations = self._review_revisions.get_fixations(
                source, version_id=selected.version_id
            )
            matching_fixations = [
                item
                for item in fixations
                if selected_object_id in item.object_ids
                and item.start_frame <= frame <= item.end_frame
            ]
            if len(matching_fixations) != 1:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the paused frame does not resolve to exactly one fixation")
                )
            fixation = matching_fixations[0]
            ranges = tuple(selection_ranges) or (
                (fixation.start_frame, fixation.end_frame),
            )
            fixation_ids = tuple(
                dict.fromkeys(
                    item.fixation_id
                    for item in fixations
                    if any(
                        not (item.end_frame < start or item.start_frame > end)
                        for start, end in ranges
                    )
                )
            ) or (fixation.fixation_id,)
            selection = FrameRangeSelection(
                ranges=ranges,
                fixation_ids=fixation_ids,
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            )
            # The selected version can be historical.  Fork it at the
            # immutable parent instead of requiring the selected version's
            # original branch to still be its active head.
            branch = self._engine.ensure_mapping_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            key = str(idempotency_key or "").strip() or (
                f"review-rebuild:{selected.version_id}:{selected_object_id}:"
                f"{reference.reference_id}:{selection.ranges}:{target_aoi_id}"
            )
            draft = self._review_revisions.create_rebuild_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                object_id=selected_object_id,
                target_aoi_id=str(target_aoi_id).strip(),
                selection=selection,
                reference=reference,
                source_aoi_id=selected_assignment.aoi_id,
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_REBUILD_INVALID",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Cannot stage AOI rebuild"),
                message=str(error),
                retryable=False,
            ) from error

    def create_fixation_decision_draft(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        fixation_id: str,
        operation: str,
        target_aoi_id: str | None = None,
        version_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewDraftView:
        """Create a fixation keyed Page7 decision draft.

        This boundary deliberately does not accept object IDs or frame ranges;
        the selected immutable fixation supplies both after lineage validation.
        """
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            try:
                edit_type = ReviewEditType(str(operation).strip().upper())
            except ValueError as error:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "unsupported fixation decision operation: {operation}").format(operation=operation)
                ) from error
            versions = self._engine.list_mapping_versions(
                project_id, recording_id, mapping_run_id
            )
            if not versions:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping run has no version graph")
                )
            branches = self._engine.list_mapping_branches(
                project_id, recording_id, mapping_run_id
            )
            selected = self._select_revision_version(versions, branches, version_id)
            source = self._revision_source_for_version(
                project_id, recording_id, selected
            )
            if source is None:
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("ReviewDraftsMixin", "the selected mapping version has no fixation/matching source")
                )
            branch = self._engine.ensure_mapping_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            normalized_fixation_id = str(fixation_id or "").strip()
            if not normalized_fixation_id:
                raise ReviewRevisionValidationError(QCoreApplication.translate("ReviewDraftsMixin", "fixation_id is required"))
            key = str(idempotency_key or "").strip() or (
                f"review-fixation:{edit_type.value}:{selected.version_id}:"
                f"{normalized_fixation_id}:{str(target_aoi_id or '').strip()}"
            )
            draft = self._review_revisions.create_fixation_decision_draft(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                fixation_id=normalized_fixation_id,
                operation=edit_type,
                target_aoi_id=(
                    str(target_aoi_id).strip()
                    if target_aoi_id is not None
                    else None
                ),
                reason=reason,
                operator=operator,
                idempotency_key=key,
            )
            return self._review_draft_view(draft)
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_DECISION_INVALID",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Cannot stage the fixation revision"),
                message=str(error),
                retryable=False,
            ) from error

    def list_review_drafts(
        self,
        project_id: str,
        recording_id: str,
        statuses: tuple[str, ...] = (),
    ) -> list[ReviewDraftView]:
        if self._review_revisions is None:
            return []
        try:
            parsed = {ReviewDraftStatus(value) for value in statuses if str(value).strip()}
            drafts = self._review_revisions.list_drafts(
                project_id,
                recording_id,
                statuses=parsed or None,
            )
            return [self._review_draft_view(item) for item in drafts]
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFTS_LOAD_FAILED",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Reading pending review items failed"),
                message=str(error),
                retryable=True,
            ) from error

    def withdraw_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            return self._review_draft_view(
                self._review_revisions.withdraw_draft(project_id, recording_id, draft_id)
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFT_WITHDRAW_FAILED",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Withdrawing the pending review item failed"),
                message=str(error),
                retryable=False,
            ) from error

    def retry_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        """Return a failed/cancelled Review intent to the pending queue."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewDraftsMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            return self._review_draft_view(
                self._review_revisions.retry_draft(project_id, recording_id, draft_id)
            )
        except (ReviewRevisionValidationError, ValueError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_DRAFT_RETRY_FAILED",
                title=QCoreApplication.translate("ReviewDraftsMixin", "Retrying the pending review item failed"),
                message=str(error),
                retryable=False,
            ) from error
