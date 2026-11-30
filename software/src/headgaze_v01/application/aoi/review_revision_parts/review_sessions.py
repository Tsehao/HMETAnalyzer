"""Review session publish, summary and fixation review commit.

Methods are moved verbatim from review_revision_service.py.  Mixed into
ReviewRevisionService; this module must not import the facade.
"""

from __future__ import annotations

from headgaze_v01.application.aoi.models import (
    MappingVersion,
    PublishedMappingPointer,
    ReviewDraftStatus,
    ReviewEditType,
    ReviewSourceSnapshot,
)
from headgaze_v01.domain.ids import new_ulid
from headgaze_v01.application.aoi.review_revision_parts._types import (
    FixationReviewCommit,
    ReviewRevisionValidationError,
    ReviewSessionSummary,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText


class ReviewSessionMixin:
    """Review session publish, summary and fixation review commit."""

    # ------------------------------------------------------------------
    # Two-tier confirmation: L1 single fixation, L2 recording publish
    # ------------------------------------------------------------------

    def commit_fixation_review(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        parent_version_id: str,
        fixation_id: str,
        operation: ReviewEditType | str,
        target_aoi_id: str | None = None,
        reason: str = "",
        operator: str | None = None,
        idempotency_key: str | None = None,
        progress=None,
        cancellation=None,
    ) -> FixationReviewCommit:
        """Stage exactly one fixation decision without creating any version.

        This is the L1 half of the two-tier flow: the operator's single
        confirmation is durable immediately as a staged fixation decision
        draft, and ``get_fixations`` overlays it onto the head so the swim
        lane reflects the manual mark at once.  No batch runs, no head moves,
        and no version is written here; ``publish_review_session`` (L2) is the
        only step that executes the staged decisions into one immutable child
        version.  Confirming the same (fixation, operation, target) again
        returns the existing staged draft instead of creating a second one,
        and a new decision for the same fixation withdraws its previous
        staged decision draft.
        """

        edit_type = (
            operation
            if isinstance(operation, ReviewEditType)
            else ReviewEditType(str(operation).strip().upper())
        )
        fixation_key = str(fixation_id or "").strip()
        target_key = str(target_aoi_id or "").strip() or None

        staged = self._find_staged_fixation_draft(
            source,
            fixation_id=fixation_key,
            operation=edit_type,
            target_aoi_id=target_key,
        )
        if staged is not None:
            fixations = self.get_fixations(source, version_id=parent_version_id)
            fixation = next(
                (item for item in fixations if item.fixation_id == fixation_key),
                None,
            )
            if fixation is None:
                raise ReviewRevisionValidationError(
                    "fixation_id does not belong to the selected source/version"
                )
            return FixationReviewCommit(
                version_id="",
                parent_version_id=parent_version_id,
                fixation=fixation,
                duplicate=True,
                draft_id=staged.draft_id,
            )

        # A new decision supersedes every other pending decision draft of the
        # same fixation.  Object-level UNASSIGN/REBUILD drafts and other
        # fixations are never touched.
        self._withdraw_staged_fixation_drafts(source, fixation_id=fixation_key)

        if edit_type is ReviewEditType.RESTORE_AUTO_DECISION:
            base = self._resolve_fixations(source, version_id=parent_version_id)
            base_fixation = next(
                (item for item in base if item.fixation_id == fixation_key),
                None,
            )
            if base_fixation is None:
                raise ReviewRevisionValidationError(
                    "fixation_id does not belong to the selected source/version"
                )
            if base_fixation.decision_source != "MANUAL":
                # The resolved parent version already carries the automatic
                # result, and no pending draft kept a manual mark alive: the
                # restore is a no-op, so no RESTORE draft may be staged.
                return FixationReviewCommit(
                    version_id="",
                    parent_version_id=parent_version_id,
                    fixation=base_fixation,
                    duplicate=False,
                    draft_id=None,
                )

        draft = self.create_fixation_decision_draft(
            source,
            branch_id=branch_id,
            parent_version_id=parent_version_id,
            fixation_id=fixation_key,
            operation=edit_type,
            target_aoi_id=target_key,
            reason=reason,
            operator=operator,
            idempotency_key=str(idempotency_key or "").strip() or None,
        )
        fixations = self.get_fixations(source, version_id=parent_version_id)
        fixation = next(
            (item for item in fixations if item.fixation_id == fixation_key),
            None,
        )
        if fixation is None:
            raise ReviewRevisionValidationError(
                "staged decision does not expose the confirmed fixation"
            )
        return FixationReviewCommit(
            version_id="",
            parent_version_id=parent_version_id,
            fixation=fixation,
            draft_id=draft.draft_id,
        )

    def get_review_session_summary(
        self,
        source: ReviewSourceSnapshot,
        *,
        version_id: str,
    ) -> ReviewSessionSummary:
        """Summarize Review progress for one reviewed head version."""

        fixations = self.get_fixations(source, version_id=version_id)
        confirmed = sum(1 for item in fixations if item.decision_source == "MANUAL")
        effective = sum(1 for item in fixations if str(item.effective_aoi_id or "").strip())
        total = len(fixations)
        staged_fixation_count = sum(
            1
            for draft in self._staged_fixation_decision_drafts(source)
            if draft.mapping_run_id == source.mapping_run_id
            and draft.parent_version_id == version_id
        )
        # Staged fixation decisions are the normal in-flight state of the L1
        # review, not blockers: only legacy object-level UNASSIGN/REBUILD
        # drafts still gate the publish behind an explicit execution.
        pending = sum(
            1
            for draft in self.list_drafts(source.project_id, source.recording_id)
            if draft.status
            not in {ReviewDraftStatus.COMPLETED, ReviewDraftStatus.WITHDRAWN}
            and str(getattr(draft.operation, "value", draft.operation) or "").strip()
            .upper()
            not in self._FIXATION_DECISION_OPERATIONS
        )
        pointer = None
        try:
            pointer = self._mapping_versions.get_published_mapping(
                source.project_id, source.recording_id
            )
        except (OSError, ValueError, TypeError):
            pointer = None
        published_version_id = pointer.version_id if pointer is not None else None
        if published_version_id is None:
            approved = self._mapping_versions.get_approved_version_for_recording(
                source.project_id, source.recording_id, source.analysis_source_id
            )
            published_version_id = approved.version_id if approved is not None else None
        unpublished_head = published_version_id != version_id
        has_unpublished_work = unpublished_head or staged_fixation_count > 0
        unreviewed = max(0, total - confirmed)
        blocking_reason: str | None = None
        if pending:
            blocking_reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "{pending} review draft(s) are unfinished; process or withdraw them first"), pending=pending)
        elif not has_unpublished_work:
            blocking_reason = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The current head is already the published version and there are no fixation decisions to publish"))
        elif unreviewed:
            blocking_reason = (
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "{unreviewed} fixation(s) are not confirmed manually; confirm them one by one or check “Use automatic results for the rest” to publish"), unreviewed=unreviewed)
            )
        return ReviewSessionSummary(
            head_version_id=version_id,
            published_version_id=published_version_id,
            review_session_id=pointer.review_session_id if pointer is not None else None,
            published_at_utc=pointer.published_at_utc if pointer is not None else None,
            total_fixations=total,
            confirmed_fixations=confirmed,
            unreviewed_fixations=unreviewed,
            effective_fixations=effective,
            pending_draft_count=pending,
            staged_fixation_count=staged_fixation_count,
            can_publish=bool(
                has_unpublished_work and pending == 0 and unreviewed == 0
            ),
            blocking_reason=blocking_reason,
        )

    def publish_review_session(
        self,
        source: ReviewSourceSnapshot,
        *,
        branch_id: str,
        head_version_id: str,
        review_session_id: str | None = None,
        accept_auto_for_unreviewed: bool = False,
        operator: str | None = None,
    ) -> tuple[MappingVersion, PublishedMappingPointer, ReviewSessionSummary, bool]:
        """Publish the reviewed head as the recording's mapping record.

        This is the L2 half of the two-tier flow and the only step that turns
        staged single-fixation confirmations into versions: every staged
        fixation decision draft (draft/pending) of the recording is executed
        first, grouped by its frozen ``(parent_version_id, branch_id)`` so the
        whole review becomes exactly one immutable child version.  The
        resulting branch head is then validated and published exactly as
        before.  When no decision draft is staged the behaviour is identical
        to a direct publish of the current head.

        Returns ``(version, pointer, summary, duplicate)``.  ``duplicate`` is
        true when the head was already the published record, which makes a
        retried confirmation idempotent instead of an error.
        """

        if self._staged_fixation_decision_drafts(source):
            # Gates run before any staged decision is executed, so a blocked
            # publish mutates nothing: object-level UNASSIGN/REBUILD drafts
            # keep their hard block, and the unreviewed gate is evaluated on
            # the head view where staged decisions already count as confirmed.
            blocked_drafts = [
                draft
                for draft in self.list_drafts(source.project_id, source.recording_id)
                if draft.status
                not in {ReviewDraftStatus.COMPLETED, ReviewDraftStatus.WITHDRAWN}
                and str(
                    getattr(draft.operation, "value", draft.operation) or ""
                ).strip().upper() not in self._FIXATION_DECISION_OPERATIONS
            ]
            if blocked_drafts:
                raise ReviewRevisionValidationError(
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "{blocked_drafts} review draft(s) are unfinished; process or withdraw them first"), blocked_drafts=len(blocked_drafts))
                )
            pre_summary = self.get_review_session_summary(
                source, version_id=head_version_id
            )
            if pre_summary.unreviewed_fixations and not accept_auto_for_unreviewed:
                raise ReviewRevisionValidationError(
                    pre_summary.blocking_reason
                    or "Not every fixation has a confirmed Review decision"
                )
            head_version_id = self._execute_staged_fixation_decisions(
                source,
                branch_id=branch_id,
                head_version_id=head_version_id,
                operator=operator,
            )
        self._validate_parent(source, branch_id, head_version_id)
        summary = self.get_review_session_summary(source, version_id=head_version_id)
        if summary.published_version_id == head_version_id:
            pointer = self._mapping_versions.get_published_mapping(
                source.project_id, source.recording_id
            )
            if pointer is None:
                # Approved but never recorded: heal the explicit record so the
                # pointer and the approved version agree again.
                _, pointer = self._mapping_versions.publish_review_version(
                    source.project_id,
                    source.recording_id,
                    head_version_id,
                    review_session_id=review_session_id,
                    published_by=operator,
                    total_fixation_count=summary.total_fixations,
                    confirmed_fixation_count=summary.confirmed_fixations,
                    effective_fixation_count=summary.effective_fixations,
                )
            version = self._mapping_versions.get_version(
                source.project_id, source.recording_id, head_version_id
            )
            return version, pointer, summary, True

        if summary.pending_draft_count:
            raise ReviewRevisionValidationError(
                summary.blocking_reason or "Review drafts are still pending"
            )
        if summary.unreviewed_fixations and not accept_auto_for_unreviewed:
            raise ReviewRevisionValidationError(
                summary.blocking_reason
                or "Not every fixation has a confirmed Review decision"
            )
        session_id = str(review_session_id or "").strip() or f"RS_{new_ulid()}"
        version, pointer = self._mapping_versions.publish_review_version(
            source.project_id,
            source.recording_id,
            head_version_id,
            review_session_id=session_id,
            published_by=operator,
            total_fixation_count=summary.total_fixations,
            confirmed_fixation_count=summary.confirmed_fixations,
            effective_fixation_count=summary.effective_fixations,
        )
        published_summary = self.get_review_session_summary(
            source, version_id=version.version_id
        )
        return version, pointer, published_summary, False
