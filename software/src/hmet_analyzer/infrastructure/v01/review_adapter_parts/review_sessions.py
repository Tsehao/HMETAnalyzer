"""Review session start, issue listing and manual issues, confidence intervals.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import ReviewIssueStatus, ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import ConfidenceIntervalView, ReviewIssueView, ReviewSessionView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class ReviewSessionsMixin:
    """Review session start, issue listing and manual issues, confidence intervals."""

    def start_review_session(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
        reviewer: str | None = None,
    ) -> ReviewSessionView:
        try:
            self._engine.recover_interrupted_correction_requests(
                project_id,
                recording_id,
            )
            self._engine.recover_mapping_staging(
                project_id,
                recording_id,
            )
            if self._review_revisions is not None:
                try:
                    # A Review process can exit after marking a batch running
                    # but before persisting its final item state.  Recover
                    # before loading the session so the Page7 queue never
                    # presents a stale running draft as an active job.
                    self._review_revisions.recover_interrupted_batches(project_id)
                except (ReviewRevisionValidationError, OSError, ValueError) as error:
                    raise UserError(
                        code="REVIEW_BATCH_RECOVERY_FAILED",
                        title=QCoreApplication.translate("ReviewSessionsMixin", "Restoring the review batch failed"),
                        message=str(error),
                        retryable=True,
                    ) from error
            session = self._engine.start_review_session(
                project_id,
                recording_id,
                mapping_run_id,
                version_id=version_id,
                reviewer=reviewer,
            )
            intervals = self._engine.list_review_confidence_intervals(
                project_id, recording_id, session.version_id
            )
            self._engine.ensure_review_system_issues(
                project_id, recording_id, session.review_session_id, intervals
            )
            return self._session_view(session)
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
    ) -> list[ReviewIssueView]:
        try:
            issues = self._engine.list_review_issues(
                project_id, recording_id, review_session_id
            )
            return [self._issue_view(issue) for issue in issues]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def get_confidence_intervals(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> list[ConfidenceIntervalView]:
        try:
            intervals = self._engine.list_review_confidence_intervals(
                project_id, recording_id, version_id
            )
            return [
                ConfidenceIntervalView(
                    start_frame=interval.start_frame,
                    end_frame=interval.end_frame,
                    aoi_id=interval.aoi_id,
                    level=interval.level.value,
                    min_confidence=interval.min_confidence,
                )
                for interval in intervals
            ]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def create_manual_issue(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        start_frame: int,
        end_frame: int,
        aoi_id: str | None = None,
        note: str | None = None,
    ) -> ReviewIssueView:
        try:
            issue = self._engine.create_review_issue(
                project_id,
                recording_id,
                review_session_id,
                aoi_id=aoi_id,
                start_frame=start_frame,
                end_frame=end_frame,
                anchor_frame=start_frame,
                issue_type="manual",
                severity="info",
                source="manual",
                note=note,
            )
            return self._issue_view(issue)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title=QCoreApplication.translate("ReviewSessionsMixin", "Invalid review issue"),
                message=str(e),
                retryable=False,
            ) from e

    def update_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
        status: str | None = None,
        correction_request_id: str | None = None,
    ) -> ReviewIssueView:
        try:
            issue = self._engine.update_review_issue(
                project_id,
                recording_id,
                issue_id,
                status=ReviewIssueStatus(status) if status is not None else None,
                correction_request_id=correction_request_id,
            )
            return self._issue_view(issue)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="REVIEW_INVALID",
                title=QCoreApplication.translate("ReviewSessionsMixin", "Invalid review issue state"),
                message=str(e),
                retryable=False,
            ) from e
