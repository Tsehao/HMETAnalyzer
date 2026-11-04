"""Service managing review status, transitions, and verification locking."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.confidence_service import ConfidenceService
from headgaze_v01.application.aoi.mapping_version_service import MappingVersionService
from headgaze_v01.application.aoi.models import (
    AoiReview,
    AoiTrackState,
    ConfidenceInterval,
    CorrectionStatus,
    RecordingAoiStatus,
    ReviewIssue,
    ReviewIssueStatus,
    ReviewSession,
    ReviewSessionStatus,
    TrackState,
)
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.mapping_version_store import MappingVersionStore
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.domain.ids import new_ulid


class AoiReviewService:
    def __init__(
        self,
        store: FilesystemStore,
        mapping_version_service: MappingVersionService | None = None,
    ) -> None:
        self._store = store
        self._mapping_versions = mapping_version_service or MappingVersionService(store)
        self._review_store = MappingVersionStore(store)

    # ------------------------------------------------------------------
    # Version-aware review sessions and issues
    # ------------------------------------------------------------------

    def start_review_session(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        *,
        version_id: str | None = None,
        reviewer: str | None = None,
    ) -> ReviewSession:
        """Open or resume a review session without changing mapping data."""

        version = (
            self._mapping_versions.get_version(project_id, recording_id, version_id)
            if version_id is not None
            else self._mapping_versions.ensure_original_version(
                project_id,
                recording_id,
                mapping_run_id,
                created_by=reviewer,
                source="legacy_mapping",
            )
        )
        if version.mapping_run_id != mapping_run_id:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Selected mapping version belongs to a different mapping run.",
            )

        sessions = self._review_store.list_review_sessions(project_id, recording_id, mapping_run_id)
        existing = next((item for item in sessions if item.version_id == version.version_id), None)
        if existing is not None:
            resumed = existing.model_copy(
                update={
                    "reviewer": reviewer if reviewer is not None else existing.reviewer,
                    "status": (
                        ReviewSessionStatus.IN_REVIEW
                        if existing.status is ReviewSessionStatus.PENDING
                        else existing.status
                    ),
                }
            )
            return self._review_store.save_review_session(project_id, recording_id, resumed)

        session = ReviewSession(
            review_session_id=f"REVIEW_{new_ulid()}",
            mapping_run_id=mapping_run_id,
            version_id=version.version_id,
            reviewer=reviewer,
            status=ReviewSessionStatus.IN_REVIEW,
        )
        return self._review_store.save_review_session(project_id, recording_id, session)

    def get_review_session(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
    ) -> ReviewSession:
        session = self._review_store.get_review_session(project_id, recording_id, review_session_id)
        if session is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Review session '{review_session_id}' was not found.",
            )
        return session

    def list_review_sessions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str | None = None,
    ) -> list[ReviewSession]:
        return self._review_store.list_review_sessions(project_id, recording_id, mapping_run_id)

    def set_review_session_status(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        status: ReviewSessionStatus,
    ) -> ReviewSession:
        session = self.get_review_session(project_id, recording_id, review_session_id)
        completed_at = (
            datetime.now(timezone.utc).isoformat()
            if status in {ReviewSessionStatus.APPROVED, ReviewSessionStatus.RECOMPUTED}
            else session.completed_at_utc
        )
        updated = session.model_copy(update={"status": status, "completed_at_utc": completed_at})
        return self._review_store.save_review_session(project_id, recording_id, updated)

    def create_review_issue(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        *,
        aoi_id: str | None,
        start_frame: int,
        end_frame: int,
        issue_type: str,
        severity: str,
        source: str,
        anchor_frame: int | None = None,
        confidence_min: float | None = None,
        note: str | None = None,
    ) -> ReviewIssue:
        self.get_review_session(project_id, recording_id, review_session_id)
        issue = ReviewIssue(
            issue_id=f"ISSUE_{new_ulid()}",
            review_session_id=review_session_id,
            aoi_id=aoi_id,
            start_frame=start_frame,
            end_frame=end_frame,
            anchor_frame=anchor_frame,
            issue_type=issue_type,
            severity=severity,
            source=source,
            confidence_min=confidence_min,
            status=ReviewIssueStatus.OPEN,
            note=note,
        )
        return self._review_store.save_review_issue(project_id, recording_id, issue)

    def get_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
    ) -> ReviewIssue:
        issue = self._review_store.get_review_issue(project_id, recording_id, issue_id)
        if issue is None:
            raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Review issue '{issue_id}' was not found.")
        return issue

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str | None = None,
    ) -> list[ReviewIssue]:
        return self._review_store.list_review_issues(project_id, recording_id, review_session_id)

    def update_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
        *,
        status: ReviewIssueStatus | None = None,
        note: str | None = None,
        correction_request_id: str | None = None,
    ) -> ReviewIssue:
        issue = self.get_review_issue(project_id, recording_id, issue_id)
        update: dict[str, object] = {"updated_at_utc": datetime.now(timezone.utc).isoformat()}
        if status is not None:
            update["status"] = status
        if note is not None:
            update["note"] = note
        if correction_request_id is not None:
            update["correction_request_id"] = correction_request_id
        return self._review_store.save_review_issue(
            project_id,
            recording_id,
            issue.model_copy(update=update),
        )

    def list_confidence_intervals(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> list[ConfidenceInterval]:
        """Load the selected version's track states and compact their scores."""

        version = self._mapping_versions.get_version(project_id, recording_id, version_id)
        path = self._track_state_path_for_version(project_id, recording_id, version)
        if not path.exists():
            return []
        table = pq.read_table(path)
        states = [AoiTrackState.model_validate(row) for row in table.to_pylist()]
        confidence = ConfidenceService()
        return confidence.to_intervals(confidence.normalize_samples(states))

    def ensure_system_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        intervals: list[ConfidenceInterval],
    ) -> list[ReviewIssue]:
        """Persist low/missing confidence issues idempotently for a session."""

        self.get_review_session(project_id, recording_id, review_session_id)
        generated = ConfidenceService().build_system_issues(review_session_id, intervals)
        persisted: list[ReviewIssue] = []
        for issue in generated:
            existing = self._review_store.get_review_issue(project_id, recording_id, issue.issue_id)
            persisted.append(
                existing
                if existing is not None
                else self._review_store.save_review_issue(project_id, recording_id, issue)
            )
        return persisted

    def approve_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        *,
        reviewer: str | None = None,
    ):
        """Approve a version only after its review session is clear.

        The low-level version service owns the single approved pointer.  This
        method owns the workflow gate so callers cannot approve a version with
        unresolved blocking issues or an active correction request.
        """

        version = self._mapping_versions.get_version(project_id, recording_id, version_id)
        sessions = self._review_store.list_review_sessions(
            project_id, recording_id, version.mapping_run_id
        )
        session = next((item for item in sessions if item.version_id == version_id), None)
        if session is None:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "A review session is required before approving a mapping version.",
            )

        issues = self._review_store.list_review_issues(
            project_id, recording_id, session.review_session_id
        )
        unresolved_blocking = [
            issue
            for issue in issues
            if issue.severity.lower() == "blocking"
            and issue.status not in {ReviewIssueStatus.CONFIRMED_OK, ReviewIssueStatus.RESOLVED}
        ]
        if unresolved_blocking:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Cannot approve mapping version while a blocking issue remains open.",
            )
        if any(issue.status is ReviewIssueStatus.CORRECTION_CREATED for issue in issues):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Cannot approve mapping version while a pending correction remains.",
            )

        branch = next(
            (
                item
                for item in self._review_store.list_branches(
                    project_id, recording_id, version.mapping_run_id
                )
                if item.name == version.branch_name
            ),
            None,
        )
        if branch is not None:
            active_requests = self._review_store.list_correction_requests(
                project_id, recording_id, branch.branch_id
            )
            pending = [
                request
                for request in active_requests
                if request.status
                in {
                    CorrectionStatus.DRAFT,
                    CorrectionStatus.PENDING,
                    CorrectionStatus.RUNNING,
                }
            ]
            if pending:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Cannot approve mapping version while a pending correction remains.",
                )

        approved = self._mapping_versions.approve_version(
            project_id, recording_id, version_id
        )
        self.set_review_session_status(
            project_id,
            recording_id,
            session.review_session_id,
            ReviewSessionStatus.APPROVED,
        )
        return approved

    def _track_state_path_for_version(self, project_id: str, recording_id: str, version) -> Path:
        return self._mapping_versions.artifact_file(
            project_id,
            recording_id,
            version.version_id,
            "track_state.parquet",
        )

    def _review_json(self, project_id: str, recording_id: str) -> Path:
        return self._store.recording_path(project_id, recording_id) / "derived" / "aoi" / "review.json"

    def get_review(self, project_id: str, recording_id: str) -> AoiReview:
        path = self._review_json(project_id, recording_id)
        if not path.exists():
            return AoiReview(recording_id=recording_id, status=RecordingAoiStatus.NOT_TRACKED)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return AoiReview.model_validate(data)
        except Exception:
            return AoiReview(recording_id=recording_id, status=RecordingAoiStatus.NOT_TRACKED)

    def _save_review(self, project_id: str, recording_id: str, review: AoiReview) -> None:
        path = self._review_json(project_id, recording_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(review.model_dump(mode="json"), f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def verify_recording(
        self,
        project_id: str,
        recording_id: str,
        verified_by: Optional[str] = "expert_reviewer",
    ) -> AoiReview:
        review = self.get_review(project_id, recording_id)
        if review.status not in {RecordingAoiStatus.TRACKED, RecordingAoiStatus.REVIEWING}:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Cannot verify recording in status '{review.status}'.",
            )

        # Check track_state for UNKNOWN states
        rec_path = self._store.recording_path(project_id, recording_id)
        ts_file = rec_path / "derived" / "aoi" / "track_state.parquet"
        if not ts_file.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "Missing track_state.parquet.",
            )

        ts_table = pq.read_table(ts_file, columns=["state"])
        states = ts_table["state"].to_pylist()
        if any(s == TrackState.UNKNOWN for s in states):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Cannot verify: Unresolved UNKNOWN track states exist in recording.",
            )


        # Hash active mask revisions
        masks_file = rec_path / "derived" / "aoi" / "masks.parquet"
        data_hash = ""
        if masks_file.exists():
            with open(masks_file, "rb") as f:
                data_hash = hashlib.sha256(f.read()).hexdigest()

        now = datetime.now(timezone.utc).isoformat()
        verified_review = review.model_copy(
            update={
                "status": RecordingAoiStatus.VERIFIED,
                "issue_review_completed": True,
                "full_review_completed": True,
                "verified_at_utc": now,
                "verified_by": verified_by,
                "verified_data_hash": data_hash,
                "mapping_lineage_revision_id": f"MAPREV_{recording_id}_{review.current_data_revision}",
                "verification_id": f"AOI_VERIFY_{uuid.uuid4().hex}",
            }
        )
        self._save_review(project_id, recording_id, verified_review)
        return verified_review

    def invalidate_verification_if_needed(self, project_id: str, recording_id: str) -> None:
        review = self.get_review(project_id, recording_id)
        if review.status == RecordingAoiStatus.VERIFIED:
            review = review.model_copy(
                update={
                    "status": RecordingAoiStatus.REVIEWING,
                    "verified_at_utc": None,
                    "verified_by": None,
                    "verified_data_hash": None,
                    "verification_id": None,
                    "mapping_lineage_revision_id": None,
                    "current_data_revision": review.current_data_revision + 1,
                }
            )
            self._save_review(project_id, recording_id, review)
