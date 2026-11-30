"""Review edit drafts: create, withdraw, retry, and draft queries.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

import hashlib
from headgaze_v01.application.aoi.models import (
    FrameRangeSelection,
    MappingAssignmentStatus,
    MappingVersion,
    ReviewBatch,
    ReviewDraftStatus,
    ReviewEditDraft,
    ReviewEditType,
    ReviewReference,
    ReviewSourceSnapshot,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.aoi.review_revision_parts._types import (
    ReviewRevisionConflict,
    ReviewRevisionValidationError,
)


class DraftMutationMixin:
    """Review edit drafts: create, withdraw, retry, and draft queries."""

    # ------------------------------------------------------------------
    # Draft/reference contracts
    # ------------------------------------------------------------------
    def create_unassign_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        object_id: str,
        selection: FrameRangeSelection,
        source_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        self._validate_parent(source, branch_id, parent_version_id)
        selection = self._normalize_selection(source, selection)
        effective = self.get_effective_snapshot(source, version_id=parent_version_id)
        object_assignments = [
            item for item in effective.assignments if item.object_id == object_id
        ]
        if not object_assignments:
            raise ReviewRevisionValidationError("selected object is not present in the mapping snapshot")
        if not any(selection.contains(item.frame_index) for item in object_assignments):
            raise ReviewRevisionValidationError("selected frame ranges do not contain the selected object")
        known_aoi_ids = {item.aoi_id for item in object_assignments if item.aoi_id}
        if source_aoi_id is not None and source_aoi_id not in known_aoi_ids:
            raise ReviewRevisionValidationError("source AOI does not match the selected object")
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=ReviewEditType.UNASSIGN,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                object_id=object_id,
                source_aoi_id=source_aoi_id or next(iter(known_aoi_ids), None),
                fixation_ids=selection.fixation_ids,
                selection=selection,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def create_rebuild_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        object_id: str,
        target_aoi_id: str,
        selection: FrameRangeSelection,
        reference: ReviewReference,
        source_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        self._validate_parent(source, branch_id, parent_version_id)
        selection = self._normalize_selection(source, selection)
        self._validate_reference(source, target_aoi_id, selection, reference)
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=ReviewEditType.REBUILD,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                object_id=object_id,
                source_aoi_id=source_aoi_id,
                target_aoi_id=target_aoi_id,
                fixation_ids=selection.fixation_ids,
                selection=selection,
                reference=reference,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def create_fixation_decision_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        fixation_id: str,
        operation: ReviewEditType,
        target_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
    ) -> ReviewEditDraft:
        """Persist one fixation-keyed decision without running inference.

        A draft owns exactly one stable fixation identity and its complete
        inclusive range.  The automatic V3 result is copied into the draft
        manifest so RESTORE_AUTO_DECISION remains deterministic even after a
        previous child version applied a manual decision.
        """
        if operation not in {
            ReviewEditType.ASSIGN_FIXATION_AOI,
            ReviewEditType.UNASSIGN_FIXATION_AOI,
            ReviewEditType.MARK_NON_FIXATION,
            ReviewEditType.RESTORE_AUTO_DECISION,
        }:
            raise ReviewRevisionValidationError(
                "unsupported fixation decision operation"
            )
        fixation_id = str(fixation_id or "").strip()
        if not fixation_id:
            raise ReviewRevisionValidationError("fixation_id is required")
        if operation is ReviewEditType.ASSIGN_FIXATION_AOI and not str(
            target_aoi_id or ""
        ).strip():
            raise ReviewRevisionValidationError("fixation AOI assignment requires target AOI")
        if (
            operation is ReviewEditType.UNASSIGN_FIXATION_AOI
            and str(target_aoi_id or "").strip()
        ):
            # Clearing attribution is not an assignment: accepting a target
            # here would silently turn the two operations into one.
            raise ReviewRevisionValidationError(
                "fixation AOI clear cannot carry a target AOI"
            )
        if operation is ReviewEditType.ASSIGN_FIXATION_AOI:
            self._validate_fixation_target_aoi(
                source.project_id,
                str(target_aoi_id).strip(),
            )
        self._validate_parent(source, branch_id, parent_version_id)
        fixations = self.get_fixations(source, version_id=parent_version_id)
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_id),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "fixation_id does not belong to the selected source/version"
            )
        selection = self._normalize_selection(
            source,
            FrameRangeSelection(
                ranges=((fixation.start_frame, fixation.end_frame),),
                fixation_ids=(fixation.fixation_id,),
                event_run_id=source.event_run_id,
                source_fingerprint=source.snapshot_hash,
                total_frames=source.total_frames,
            ),
        )
        automatic_aoi = fixation.automatic_aoi_id
        if automatic_aoi is None:
            automatic_aoi = next(
                (
                    str(item.aoi_id).strip()
                    for item in fixation.assignments
                    if item.assignment_status is MappingAssignmentStatus.AUTO
                    and str(item.aoi_id or "").strip()
                ),
                None,
            )
        automatic_status = fixation.automatic_status or next(
            (
                item.assignment_status.value
                for item in fixation.assignments
                if item.assignment_status is MappingAssignmentStatus.AUTO
            ),
            "AUTO",
        )
        return self._save_draft(
            ReviewEditDraft(
                draft_id=f"REVIEW_DRAFT_{new_ulid()}",
                operation=operation,
                project_id=source.project_id,
                recording_id=source.recording_id,
                mapping_run_id=source.mapping_run_id,
                branch_id=branch_id,
                parent_version_id=parent_version_id,
                fixation_id=fixation.fixation_id,
                object_id="",
                source_aoi_id=fixation.effective_aoi_id,
                target_aoi_id=(
                    str(target_aoi_id).strip()
                    if target_aoi_id is not None and str(target_aoi_id).strip()
                    else None
                ),
                automatic_aoi_id=automatic_aoi,
                automatic_status=automatic_status,
                fixation_ids=(fixation.fixation_id,),
                selection=selection,
                reason=reason,
                operator=operator,
                idempotency_key=str(idempotency_key or "").strip(),
            )
        )

    def _validate_fixation_target_aoi(self, project_id: str, target_aoi_id: str) -> None:
        """Require a fixation assignment target from the current AOI library."""
        library = self._aoi_library_service
        if library is None:
            # Older isolated callers do not have the library port.  The V01
            # adapter always injects it, so only that production boundary
            # makes the current-library check enforceable.
            return
        try:
            known_ids = {
                str(getattr(item, "aoi_id", "") or "").strip()
                for item in library.list_aois(project_id)
            }
        except Exception as error:
            raise ReviewRevisionValidationError(
                "the current AOI library is unavailable"
            ) from error
        if target_aoi_id not in known_ids:
            raise ReviewRevisionValidationError(
                f"target AOI '{target_aoi_id}' is not present in the current AOI library"
            )

    def list_drafts(
        self,
        project_id: str,
        recording_id: str,
        *,
        statuses: set[ReviewDraftStatus] | None = None,
    ) -> list[ReviewEditDraft]:
        status_values = {item.value for item in statuses} if statuses else None
        return self._version_store.list_review_drafts(
            project_id,
            recording_id,
            statuses=status_values,
        )

    def get_draft(self, project_id: str, recording_id: str, draft_id: str) -> ReviewEditDraft:
        draft = self._version_store.get_review_draft(project_id, recording_id, draft_id)
        if draft is None:
            raise ReviewRevisionValidationError(f"review draft '{draft_id}' was not found")
        return draft

    def get_batch(self, project_id: str, recording_id: str, batch_id: str) -> ReviewBatch:
        """Read one persisted Review batch without creating any directories."""
        return self._find_batch(project_id, recording_id, batch_id)

    def withdraw_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewEditDraft:
        draft = self.get_draft(project_id, recording_id, draft_id)
        if draft.status not in self._WITHDRAWABLE_DRAFT_STATUSES:
            raise ReviewRevisionConflict(
                "only draft, pending, failed, or cancelled edits can be withdrawn"
            )
        updated = draft.model_copy(
            update={"status": ReviewDraftStatus.WITHDRAWN, "updated_at_utc": self._now()}
        )
        return self._version_store.save_review_draft(project_id, recording_id, updated)

    def retry_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewEditDraft:
        """Make a failed/cancelled Review intent executable again.

        Retry only changes the draft lifecycle metadata.  It never creates a
        version, moves an artifact, or changes the batch's frozen parent; the
        next batch execution still performs the normal CAS check.
        """
        draft = self.get_draft(project_id, recording_id, draft_id)
        if draft.status not in self._RETRYABLE_DRAFT_STATUSES:
            raise ReviewRevisionConflict(
                "only draft, pending, failed, or cancelled edits can be retried"
            )
        updated = draft.model_copy(
            update={
                "status": ReviewDraftStatus.PENDING,
                "error_message": None,
                "updated_at_utc": self._now(),
            }
        )
        return self._version_store.save_review_draft(project_id, recording_id, updated)

    def _staged_fixation_decision_drafts(
        self,
        source: ReviewSourceSnapshot,
    ) -> list[ReviewEditDraft]:
        """Return this recording's staged fixation decision drafts, in order.

        A freshly staged draft persists with the store's ``draft`` status and
        becomes ``pending`` through the older explicit draft API; both mean
        "recorded, not yet executed by a publish", so both count as staged.
        """
        return [
            draft
            for draft in self.list_drafts(source.project_id, source.recording_id)
            if draft.status
            in {ReviewDraftStatus.DRAFT, ReviewDraftStatus.PENDING}
            and str(getattr(draft.operation, "value", draft.operation) or "").strip()
            .upper()
            in self._FIXATION_DECISION_OPERATIONS
        ]

    def _find_staged_fixation_draft(
        self,
        source: ReviewSourceSnapshot,
        *,
        fixation_id: str,
        operation: ReviewEditType,
        target_aoi_id: str | None,
    ) -> ReviewEditDraft | None:
        """Match an identical pending decision draft for idempotent staging."""
        fixation_key = str(fixation_id or "").strip()
        target_key = str(target_aoi_id or "").strip() or None
        return next(
            (
                draft
                for draft in self._staged_fixation_decision_drafts(source)
                if str(draft.fixation_id or "").strip() == fixation_key
                and draft.operation is operation
                and (str(draft.target_aoi_id or "").strip() or None) == target_key
            ),
            None,
        )

    def _withdraw_staged_fixation_drafts(
        self,
        source: ReviewSourceSnapshot,
        *,
        fixation_id: str,
    ) -> list[ReviewEditDraft]:
        """Withdraw every pending decision draft of one fixation."""
        fixation_key = str(fixation_id or "").strip()
        withdrawn: list[ReviewEditDraft] = []
        for draft in self._staged_fixation_decision_drafts(source):
            if str(draft.fixation_id or "").strip() != fixation_key:
                continue
            updated = draft.model_copy(
                update={
                    "status": ReviewDraftStatus.WITHDRAWN,
                    "updated_at_utc": self._now(),
                }
            )
            withdrawn.append(
                self._version_store.save_review_draft(
                    source.project_id,
                    source.recording_id,
                    updated,
                )
            )
        return withdrawn

    # ------------------------------------------------------------------
    # Internal normalization and persistence
    # ------------------------------------------------------------------
    def _save_draft(self, draft: ReviewEditDraft) -> ReviewEditDraft:
        if draft.idempotency_key:
            existing = next(
                (
                    item
                    for item in reversed(
                        self._version_store.list_review_drafts(
                            draft.project_id,
                            draft.recording_id,
                        )
                    )
                    if item.idempotency_key == draft.idempotency_key
                    and item.status in self._ACTIVE_DRAFT_STATUSES
                ),
                None,
            )
            if existing is not None:
                return existing
        return self._version_store.save_review_draft(draft.project_id, draft.recording_id, draft)

    def _validate_parent(
        self,
        source: ReviewSourceSnapshot,
        branch_id: str,
        parent_version_id: str,
    ) -> MappingVersion:
        version = self._mapping_versions.get_version(
            source.project_id,
            source.recording_id,
            parent_version_id,
        )
        if version.mapping_run_id != source.mapping_run_id:
            raise ReviewRevisionConflict("parent version belongs to a different mapping run")
        branch = self._mapping_versions.get_branch(source.project_id, source.recording_id, branch_id)
        if branch.mapping_run_id != source.mapping_run_id or branch.head_version_id != parent_version_id:
            raise ReviewRevisionConflict("selected parent is no longer the active branch head")
        if branch.archived:
            raise ReviewRevisionConflict("selected branch is archived")
        return version

    @staticmethod
    def _normalize_selection(
        source: ReviewSourceSnapshot,
        selection: FrameRangeSelection,
    ) -> FrameRangeSelection:
        if selection.event_run_id and selection.event_run_id != source.event_run_id:
            raise ReviewRevisionValidationError("selection belongs to a different event run")
        if selection.source_fingerprint and selection.source_fingerprint not in {
            source.snapshot_hash,
            source.source_bundle_hash,
        }:
            raise ReviewRevisionValidationError("selection belongs to a different source snapshot")
        if selection.total_frames is not None and selection.total_frames != source.total_frames:
            raise ReviewRevisionValidationError("selection total_frames does not match the source")
        return selection.model_copy(
            update={
                "event_run_id": source.event_run_id,
                "source_fingerprint": source.snapshot_hash or source.source_bundle_hash,
                "total_frames": source.total_frames,
                "frame_index_base": 0,
            }
        )

    @staticmethod
    def _validate_reference(
        source: ReviewSourceSnapshot,
        target_aoi_id: str,
        selection: FrameRangeSelection,
        reference: ReviewReference,
    ) -> None:
        if not target_aoi_id.strip() or reference.target_aoi_id != target_aoi_id:
            raise ReviewRevisionValidationError("reference target AOI does not match the draft target")
        if reference.source_project_id != source.project_id or reference.source_recording_id != source.recording_id:
            raise ReviewRevisionValidationError("reference source does not match the selected recording")
        if reference.source_video_sha256 != source.video_sha256:
            raise ReviewRevisionValidationError("reference video hash does not match the selected source")
        if source.video_width and reference.frame_width != source.video_width:
            raise ReviewRevisionValidationError("reference frame width does not match the source")
        if source.video_height and reference.frame_height != source.video_height:
            raise ReviewRevisionValidationError("reference frame height does not match the source")
        if source.total_frames and reference.source_frame_index >= source.total_frames:
            raise ReviewRevisionValidationError("reference frame is outside the source range")
        if not selection.contains(reference.source_frame_index):
            raise ReviewRevisionValidationError("reference frame is outside the selected rebuild ranges")
        expected_mask_hash = hashlib.sha256(reference.mask_rle.encode("utf-8")).hexdigest()
        if reference.mask_sha256 != expected_mask_hash:
            raise ReviewRevisionValidationError("reference mask hash does not match the accepted mask")
        if reference.scope_recording_ids and source.recording_id not in reference.scope_recording_ids:
            raise ReviewRevisionValidationError("reference scope excludes the selected recording")
