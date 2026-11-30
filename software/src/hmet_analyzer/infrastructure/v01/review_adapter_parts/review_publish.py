"""Revision commit context, fixation review commit, session summary and publish.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import ReviewRevisionConflict, ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import FixationReviewCommitRequest, FixationReviewCommitResult, PublishedMappingView, PublishReviewSessionRequest, PublishReviewSessionResult, ReviewSessionSummaryView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.application.core_text import translate_core
from PySide6.QtCore import QCoreApplication


class ReviewPublishMixin:
    """Revision commit context, fixation review commit, session summary and publish."""

    # ------------------------------------------------------------------
    # Two-tier confirmation: L1 single fixation, L2 recording publish
    # ------------------------------------------------------------------
    def _revision_commit_context(
        self, project_id, recording_id, mapping_run_id, version_id, operator, *, create_branch=True
    ):
        """Resolve the frozen (version, source, branch) triple for a commit.

        Both the per-fixation confirmation and the recording publish need the
        same lineage validation, so it lives here instead of being copied.
        Read-only callers pass ``create_branch=False`` so summarizing progress
        never mutates the version graph.
        """
        versions = self._engine.list_mapping_versions(
            project_id, recording_id, mapping_run_id
        )
        if not versions:
            raise ReviewRevisionValidationError(
                QCoreApplication.translate("ReviewPublishMixin", "the selected mapping run has no version graph")
            )
        branches = self._engine.list_mapping_branches(
            project_id, recording_id, mapping_run_id
        )
        selected = self._select_revision_version(versions, branches, version_id)
        source = self._revision_source_for_version(project_id, recording_id, selected)
        if source is None:
            raise ReviewRevisionValidationError(
                QCoreApplication.translate("ReviewPublishMixin", "the selected mapping version has no fixation/matching source")
            )
        branch = (
            self._engine.ensure_mapping_edit_branch(
                project_id,
                recording_id,
                mapping_run_id,
                selected.version_id,
                created_by=operator,
            )
            if create_branch
            else None
        )
        # The run's newest edit head is what a confirmation must be compared
        # against: ``ensure_edit_branch`` returns a fresh fork whose own head is
        # the parent, so it cannot detect that another session advanced the run.
        latest = self._select_revision_version(versions, branches, None)
        return selected, source, branch, latest

    def get_published_mapping(
        self,
        project_id: str,
        recording_id: str,
    ) -> PublishedMappingView | None:
        """Resolve the recording-level published mapping record, if any.

        A missing or unreadable record never fails a caller: consumers fall
        back to their own latest-run resolution instead.
        """
        reader = getattr(self._engine, "get_published_mapping", None)
        if not callable(reader):
            return None
        try:
            pointer = reader(project_id, recording_id)
        except (ValueError, OSError, TypeError):
            return None
        if pointer is None:
            return None
        return PublishedMappingView(
            mapping_run_id=str(getattr(pointer, "mapping_run_id", "") or ""),
            version_id=str(getattr(pointer, "version_id", "") or ""),
            parent_version_id=getattr(pointer, "parent_version_id", None),
            review_session_id=getattr(pointer, "review_session_id", None),
            published_at_utc=getattr(pointer, "published_at_utc", None),
            analysis_source_id=str(
                getattr(pointer, "analysis_source_id", "original_scene")
                or "original_scene"
            ),
            analysis_source_kind=str(
                getattr(pointer, "analysis_source_kind", "original_scene")
                or "original_scene"
            ),
            total_fixation_count=int(getattr(pointer, "total_fixation_count", 0) or 0),
            confirmed_fixation_count=int(
                getattr(pointer, "confirmed_fixation_count", 0) or 0
            ),
            effective_fixation_count=int(
                getattr(pointer, "effective_fixation_count", 0) or 0
            ),
        )

    def commit_fixation_review(
        self,
        request: FixationReviewCommitRequest,
        progress=None,
        cancellation=None,
    ) -> FixationReviewCommitResult:
        """Stage one fixation confirmation without generating a version (L1)."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewPublishMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewPublishMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            selected, source, branch, latest = self._revision_commit_context(
                request.project_id,
                request.recording_id,
                request.mapping_run_id,
                str(request.parent_version_id or "").strip() or None,
                request.operator,
            )
            expected_head = str(request.expected_branch_head_id or "").strip()
            if expected_head and latest.version_id != expected_head:
                raise UserError(
                    code="REVIEW_FIXATION_COMMIT_CONFLICT",
                    title=QCoreApplication.translate("ReviewPublishMixin", "Review head changed"),
                    message=(
                        QCoreApplication.translate("ReviewPublishMixin", "The current head is no longer the version that was confirmed. Refresh and confirm this fixation again.")
                    ),
                    retryable=True,
                )
            commit = self._review_revisions.commit_fixation_review(
                source,
                branch_id=branch.branch_id,
                parent_version_id=selected.version_id,
                fixation_id=request.fixation_id,
                operation=request.operation,
                target_aoi_id=(
                    str(request.target_aoi_id).strip()
                    if request.target_aoi_id is not None
                    else None
                ),
                reason=request.reason or "",
                operator=request.operator,
                idempotency_key=request.idempotency_key or None,
                progress=progress,
                cancellation=cancellation,
            )
            fixation = commit.fixation
            # L1 stages a draft and never writes a version: an empty
            # ``version_id`` keeps the page from switching to a new head.
            return FixationReviewCommitResult(
                request_id=request.idempotency_key or commit.draft_id or fixation.fixation_id,
                fixation_id=fixation.fixation_id,
                version_id=commit.version_id,
                parent_version_id=commit.parent_version_id,
                effective_aoi_id=fixation.effective_aoi_id,
                effective_decision=fixation.effective_decision,
                decision_source=fixation.decision_source,
                commit_status="DUPLICATE" if commit.duplicate else "STAGED",
                message=(
                    QCoreApplication.translate("ReviewPublishMixin", "This confirmation was already submitted; returning the existing staged result.")
                    if commit.duplicate
                    else QCoreApplication.translate("ReviewPublishMixin", "Manual confirmation recorded (no version created yet); click “Confirm review complete” to create one new version.")
                ),
            )
        except UserError:
            raise
        except ReviewRevisionConflict as error:
            raise UserError(
                code="REVIEW_FIXATION_COMMIT_CONFLICT",
                title=QCoreApplication.translate("ReviewPublishMixin", "Review head changed"),
                message=str(error) or QCoreApplication.translate("ReviewPublishMixin", "The current head changed. Refresh and confirm again."),
                retryable=True,
            ) from error
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_FIXATION_COMMIT_FAILED",
                title=QCoreApplication.translate("ReviewPublishMixin", "Cannot save the fixation revision"),
                message=str(error),
                retryable=False,
            ) from error

    def get_review_session_summary(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str = "original_scene",
        version_id: str | None = None,
    ) -> ReviewSessionSummaryView:
        """Return Review progress for the operation settlement area."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewPublishMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewPublishMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            selected, source, _branch, _latest = self._revision_commit_context(
                project_id,
                recording_id,
                mapping_run_id,
                version_id,
                None,
                create_branch=False,
            )
            summary = self._review_revisions.get_review_session_summary(
                source, version_id=selected.version_id
            )
            return ReviewSessionSummaryView(
                mapping_run_id=mapping_run_id,
                analysis_source_id=str(
                    analysis_source_id or "original_scene"
                ),
                head_version_id=summary.head_version_id,
                published_version_id=summary.published_version_id,
                review_session_id=summary.review_session_id,
                published_at_utc=summary.published_at_utc,
                total_fixations=summary.total_fixations,
                confirmed_fixations=summary.confirmed_fixations,
                unreviewed_fixations=summary.unreviewed_fixations,
                pending_draft_count=summary.pending_draft_count,
                staged_fixation_count=summary.staged_fixation_count,
                can_publish=summary.can_publish,
                blocking_reason=translate_core(summary.blocking_reason),
            )
        except UserError:
            raise
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_SESSION_SUMMARY_FAILED",
                title=QCoreApplication.translate("ReviewPublishMixin", "Cannot read review progress"),
                message=str(error),
                retryable=True,
            ) from error

    def publish_review_session(
        self,
        request: PublishReviewSessionRequest,
    ) -> PublishReviewSessionResult:
        """Publish the reviewed head as this recording's mapping record."""
        if self._review_revisions is None:
            raise UserError(
                code="REVIEW_REVISION_UNAVAILABLE",
                title=QCoreApplication.translate("ReviewPublishMixin", "Review revision unavailable"),
                message=QCoreApplication.translate("ReviewPublishMixin", "The versioned Review service is not available in this engine."),
                retryable=False,
            )
        try:
            selected, source, branch, _latest = self._revision_commit_context(
                request.project_id,
                request.recording_id,
                request.mapping_run_id,
                str(request.head_version_id or "").strip() or None,
                request.operator,
            )
            version, pointer, summary, duplicate = (
                self._review_revisions.publish_review_session(
                    source,
                    branch_id=branch.branch_id,
                    head_version_id=selected.version_id,
                    review_session_id=request.review_session_id,
                    accept_auto_for_unreviewed=request.accept_auto_for_unreviewed,
                    operator=request.operator,
                )
            )
            pointer_path = self._engine.published_mapping_path(
                request.project_id, request.recording_id
            )
            return PublishReviewSessionResult(
                request_id=request.idempotency_key or pointer.version_id,
                published_version_id=pointer.version_id,
                parent_version_id=pointer.parent_version_id,
                review_session_id=pointer.review_session_id,
                pointer_path=str(pointer_path),
                published_at_utc=pointer.published_at_utc,
                total_fixation_count=pointer.total_fixation_count,
                confirmed_fixation_count=pointer.confirmed_fixation_count,
                status="DUPLICATE" if duplicate else "PUBLISHED",
                message=(
                    QCoreApplication.translate("ReviewPublishMixin", "This version is already the published mapping record.")
                    if duplicate
                    else QCoreApplication.translate("ReviewPublishMixin", "Published as a new mapping record; Epoch, statistics and default loading will use this version.")
                ),
            )
        except UserError:
            raise
        except ReviewRevisionConflict as error:
            raise UserError(
                code="REVIEW_PUBLISH_CONFLICT",
                title=QCoreApplication.translate("ReviewPublishMixin", "Publishing conflict"),
                message=str(error) or QCoreApplication.translate("ReviewPublishMixin", "The current head changed. Refresh and publish again."),
                retryable=True,
            ) from error
        except (ReviewRevisionValidationError, ValueError, TypeError, OSError, HeadGazeError) as error:
            if isinstance(error, HeadGazeError):
                raise map_v01_error(error) from error
            raise UserError(
                code="REVIEW_PUBLISH_BLOCKED",
                title=QCoreApplication.translate("ReviewPublishMixin", "Cannot publish review results"),
                message=str(error),
                retryable=False,
            ) from error
