"""Review workflow, mask editor, frame index and correction request accessors for ``HeadGazeEngine``."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional

import numpy as np

from headgaze_v01.application.aoi.models import CorrectionStatus

if TYPE_CHECKING:
    from typing import Sequence

    from headgaze_v01.application.aoi.models import (
        ConfidenceInterval,
        CorrectionRequest,
        EditedSeedMask,
        MappingVersion,
        ReviewIssue,
        ReviewIssueStatus,
        ReviewSession,
    )


class ReviewWorkflowFacade:
    """Mixin for ``HeadGazeEngine``: Review workflow, mask editor, frame index and correction request delegates. Methods delegate to the engine's ``aoi_*`` services without changing their semantics."""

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
        return self.aoi_review_service.start_review_session(
            project_id,
            recording_id,
            mapping_run_id,
            version_id=version_id,
            reviewer=reviewer,
        )

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str | None = None,
    ) -> list[ReviewIssue]:
        """List review issues for a recording, optionally filtered by session."""
        return self.aoi_review_service.list_review_issues(project_id, recording_id, review_session_id)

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
        """Create one review issue inside a review session."""
        return self.aoi_review_service.create_review_issue(
            project_id,
            recording_id,
            review_session_id,
            aoi_id=aoi_id,
            start_frame=start_frame,
            end_frame=end_frame,
            issue_type=issue_type,
            severity=severity,
            source=source,
            anchor_frame=anchor_frame,
            confidence_min=confidence_min,
            note=note,
        )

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
        """Update the status, note or linked correction of one review issue."""
        return self.aoi_review_service.update_review_issue(
            project_id,
            recording_id,
            issue_id,
            status=status,
            note=note,
            correction_request_id=correction_request_id,
        )

    def list_review_confidence_intervals(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> list[ConfidenceInterval]:
        """Return compact confidence intervals for one mapping version."""
        return self.aoi_review_service.list_confidence_intervals(project_id, recording_id, version_id)

    def ensure_review_system_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
        intervals: list[ConfidenceInterval],
    ) -> list[ReviewIssue]:
        """Persist low/missing confidence issues idempotently for a review session."""
        return self.aoi_review_service.ensure_system_issues(
            project_id, recording_id, review_session_id, intervals
        )

    def approve_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        *,
        reviewer: str | None = None,
    ) -> MappingVersion:
        """Approve a mapping version after its review session is clear."""
        return self.aoi_review_service.approve_mapping_version(
            project_id, recording_id, version_id, reviewer=reviewer
        )

    def preview_mask_edit(
        self,
        image_rgb: np.ndarray,
        *,
        frame_index: int,
        aoi_id: str,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
        source_method: str,
    ) -> EditedSeedMask:
        """Segment an edit preview mask from SAM prompts."""
        return self.aoi_mask_editor_service.preview(
            image_rgb,
            frame_index=frame_index,
            aoi_id=aoi_id,
            points=points,
            point_labels=point_labels,
            bbox=bbox,
            source_method=source_method,
        )

    def accept_mask_editor_seed(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMask,
    ) -> str:
        """Persist an accepted edit seed mask and return its reference."""
        return self.aoi_mask_editor_service.accept_seed(project_id, recording_id, seed)

    def load_mask_editor_seed(self, project_id: str, recording_id: str, reference: str) -> EditedSeedMask:
        """Load an accepted edit seed mask by its recording-relative reference."""
        return self.aoi_mask_editor_service.load_seed(project_id, recording_id, reference)

    def ensure_frame_index(self, project_id: str, recording_id: str) -> Path:
        """Return the AOI frame index Parquet path, building it on first use."""
        return self.aoi_frame_index_service.ensure_frame_index(project_id, recording_id)

    def create_correction_request(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_id: str,
        base_version_id: str,
        issue_id: str | None,
        aoi_id: str,
        start_frame: int,
        anchor_frame: int,
        end_frame: int,
        method: str,
        seed_mask_reference: str,
        *,
        status: CorrectionStatus = CorrectionStatus.PENDING,
        total_frames: int | None = None,
    ) -> CorrectionRequest:
        """Create a correction request for one mapping branch."""
        return self.aoi_correction_request_service.create_request(
            project_id,
            recording_id,
            mapping_run_id,
            branch_id,
            base_version_id,
            issue_id,
            aoi_id,
            start_frame,
            anchor_frame,
            end_frame,
            method,
            seed_mask_reference,
            status=status,
            total_frames=total_frames,
        )

    def list_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        *,
        branch_id: str | None = None,
        statuses: set[CorrectionStatus] | None = None,
    ) -> list[CorrectionRequest]:
        """List correction requests, optionally filtered by branch and status."""
        return self.aoi_correction_request_service.list_requests(
            project_id, recording_id, branch_id=branch_id, statuses=statuses
        )

    def delete_correction_request(self, project_id: str, recording_id: str, correction_id: str) -> None:
        """Delete one correction request that has not started running."""
        self.aoi_correction_request_service.delete_request(project_id, recording_id, correction_id)

    def set_correction_request_status(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
        status: CorrectionStatus,
        *,
        error_message: str | None = None,
        new_version_id: str | None = None,
    ) -> CorrectionRequest:
        """Move one correction request to a new status."""
        return self.aoi_correction_request_service.set_status(
            project_id,
            recording_id,
            correction_id,
            status,
            error_message=error_message,
            new_version_id=new_version_id,
        )

    def recover_interrupted_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        *,
        error_message: str = "Recompute was interrupted before the application closed.",
    ) -> list[CorrectionRequest]:
        """Make persisted RUNNING correction requests safe and retryable after a restart."""
        return self.aoi_correction_request_service.recover_interrupted(
            project_id, recording_id, error_message=error_message
        )
