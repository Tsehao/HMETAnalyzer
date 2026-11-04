"""Review Port — Protocol for retrieving read-only gaze batches and event lists."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.review import (
    ConfidenceIntervalView,
    CorrectionRequestView,
    FixationReviewCommitRequest,
    FixationReviewCommitResult,
    MappingFrameDataView,
    MappingOverlayExportView,
    EditedSeedMaskView,
    EventItemView,
    GazeSampleView,
    MappingBranchView,
    MappingMaskView,
    MappingVersionView,
    PublishedMappingView,
    PublishReviewSessionRequest,
    PublishReviewSessionResult,
    RecomputeResultView,
    ReviewBatchResultView,
    ReviewBatchView,
    ReviewDraftView,
    ReviewFixationContextView,
    ReviewFixationView,
    ReviewIssueView,
    ReviewReferenceView,
    ReviewSessionSummaryView,
    ReviewSessionView,
)


class ReviewPort(Protocol):
    """Protocol decoupling Review workspace controllers from V01 data and event stores."""

    def get_gaze_batch(
        self,
        project_id: str,
        recording_id: str,
        offset: int = 0,
        limit: int = 100,
    ) -> list[GazeSampleView]:
        """Fetch a paginated batch of read-only gaze samples."""
        ...

    def get_gaze_window(
        self,
        project_id: str,
        recording_id: str,
        start_us: int,
        end_us: int,
    ) -> list[GazeSampleView]:
        """Fetch every read-only gaze sample in an inclusive session-time window."""
        ...

    def get_events(
        self,
        project_id: str,
        recording_id: str,
        run_id: str | None = None,
    ) -> list[EventItemView]:
        """Fetch detected event items for visualization."""
        ...

    def list_mapping_runs(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str | None = None,
    ) -> list[str]:
        """List completed mapping identities, optionally pinned to one source."""
        ...

    def list_mapping_versions(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingVersionView]:
        ...

    def list_mapping_branches(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
    ) -> list[MappingBranchView]:
        ...

    def start_review_session(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
        reviewer: str | None = None,
    ) -> ReviewSessionView:
        ...

    def list_review_issues(
        self,
        project_id: str,
        recording_id: str,
        review_session_id: str,
    ) -> list[ReviewIssueView]:
        ...

    def get_confidence_intervals(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> list[ConfidenceIntervalView]:
        ...

    def get_mapping_frame_masks(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> list[MappingMaskView]:
        """Load only the immutable mask rows needed for one review frame."""
        ...

    def get_mapping_frame_data(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_index: int,
    ) -> MappingFrameDataView:
        """Load persisted masks and fixation annotations for one Review frame."""
        ...

    def get_mapping_frame_data_for_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_index: int,
    ) -> MappingFrameDataView:
        """Load one frame from the selected immutable effective version."""
        ...

    def get_mapping_frame_data_range(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Load one bounded compatibility-source frame range in one read task."""
        ...

    def get_mapping_frame_data_for_version_range(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
        frame_start: int,
        frame_end: int,
    ) -> tuple[MappingFrameDataView, ...]:
        """Load one bounded immutable-version frame range in one read task."""
        ...

    def export_mapping_overlay_video(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_ids: tuple[str, ...],
        output_path: str,
        mask_enabled: bool = True,
    ) -> MappingOverlayExportView:
        """Export an optional derived overlay without mutating source video."""
        ...

    def get_review_fixation_context(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        frame_index: int,
        version_id: str | None = None,
        aoi_id: str | None = None,
        object_id: str | None = None,
    ) -> ReviewFixationContextView:
        """Resolve the complete source/version context for a paused frame."""
        ...

    def get_review_fixations(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        version_id: str | None = None,
    ) -> list[ReviewFixationView]:
        """Load the complete fixation membership for Review selection."""
        ...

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
        """Persist an UNASSIGN intent without mutating the effective result."""
        ...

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
        """Persist an accepted SAM2 mask as a Review-only reference."""
        ...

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
        """Persist a REBUILD intent; execution is owned by the mapping worker."""
        ...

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
        """Persist one fixation-keyed AOI/non-fixation/restore decision."""
        ...

    def list_review_drafts(
        self,
        project_id: str,
        recording_id: str,
        statuses: tuple[str, ...] = (),
    ) -> list[ReviewDraftView]:
        ...

    def withdraw_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        ...

    def retry_review_draft(
        self,
        project_id: str,
        recording_id: str,
        draft_id: str,
    ) -> ReviewDraftView:
        """Return a failed/cancelled Review draft to the pending queue."""
        ...

    def create_review_batch(
        self,
        project_id: str,
        draft_ids: tuple[str, ...],
        publish_for_statistics: bool = True,
        idempotency_key: str | None = None,
    ) -> ReviewBatchView:
        ...

    def execute_review_batch(
        self,
        project_id: str,
        recording_id: str,
        batch_id: str,
        created_by: str | None = None,
        progress=None,
        cancellation=None,
    ) -> ReviewBatchResultView:
        ...

    def commit_fixation_review(
        self,
        request: "FixationReviewCommitRequest",
        progress=None,
        cancellation=None,
    ) -> "FixationReviewCommitResult":
        """Commit exactly one fixation revision as an immutable unpublished child.

        Reuses the existing draft -> internal batch -> child commit chain but
        never publishes: consumers keep reading the previously published
        version until ``publish_review_session`` runs.
        """
        ...

    def publish_review_session(
        self,
        request: "PublishReviewSessionRequest",
    ) -> "PublishReviewSessionResult":
        """Publish the Review head as the recording's mapping record.

        Validates that no Review draft is pending/failed, that every fixation
        is reviewed or explicitly accepted, then approves the head version and
        atomically writes the recording-level ``published_mapping.json``.
        """
        ...

    def get_review_session_summary(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        analysis_source_id: str = "original_scene",
        version_id: str | None = None,
    ) -> "ReviewSessionSummaryView":
        """Return Review progress for the settlement area of the operation panel."""
        ...

    def get_published_mapping(
        self,
        project_id: str,
        recording_id: str,
    ) -> "PublishedMappingView | None":
        """Resolve the recording-level published mapping record, if any.

        Epoch, statistics and the default mapping load use this record so a
        published Review result becomes the default source without rewriting
        history.
        """
        ...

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
        ...

    def update_review_issue(
        self,
        project_id: str,
        recording_id: str,
        issue_id: str,
        status: str | None = None,
        correction_request_id: str | None = None,
    ) -> ReviewIssueView:
        ...

    def approve_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> MappingVersionView:
        ...

    def delete_mapping_version(
        self,
        project_id: str,
        recording_id: str,
        version_id: str,
    ) -> None:
        """Delete one mapping version and its persisted artifacts."""
        ...

    def preview_mask(
        self,
        project_id: str,
        recording_id: str,
        frame_index: int,
        aoi_id: str,
        image_rgb: object,
        points: tuple[tuple[float, float], ...],
        point_labels: tuple[int, ...],
        source_method: str,
    ) -> EditedSeedMaskView:
        ...

    def accept_mask(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMaskView,
    ) -> str:
        ...

    def list_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str | None = None,
    ) -> list[CorrectionRequestView]:
        ...

    def create_correction_request(
        self,
        project_id: str,
        recording_id: str,
        mapping_run_id: str,
        branch_id: str,
        base_version_id: str,
        aoi_id: str,
        start_frame: int,
        anchor_frame: int,
        end_frame: int,
        method: str,
        seed_mask_reference: str,
        issue_id: str | None = None,
    ) -> CorrectionRequestView:
        ...

    def delete_correction_request(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
    ) -> None:
        ...

    def run_revisions(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str,
        base_version_id: str,
        correction_ids: list[str],
        progress=None,
        cancellation=None,
        cutie_runtime_options=None,
    ) -> RecomputeResultView:
        ...
