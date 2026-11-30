"""Static DTO conversion helpers for review and mapping views.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from hmet_analyzer.application.dto.review import CorrectionRequestView, EditedSeedMaskView, MappingBranchView, MappingVersionView, ReviewBatchView, ReviewReferenceView, ReviewIssueView, ReviewSessionView


class DtoViewMixin:
    """Static DTO conversion helpers for review and mapping views."""

    @staticmethod
    def _version_view(
        version,
        *,
        mapping_run_created_at_utc: str | None = None,
        mapping_run_node_id: str | None = None,
    ) -> MappingVersionView:
        return MappingVersionView(
            version_id=version.version_id,
            mapping_run_id=version.mapping_run_id,
            parent_version_id=version.parent_version_id,
            branch_name=version.branch_name,
            version_number=version.version_number,
            status=version.status.value,
            created_at_utc=version.created_at_utc,
            created_by=version.created_by,
            source=version.source,
            approved_for_statistics=version.approved_for_statistics,
            artifact_ref=version.artifact_ref,
            analysis_source_id=getattr(version, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(version, "analysis_source_kind", "original_scene"),
            source_video_sha256=getattr(version, "source_video_sha256", None),
            transfer_run_id=getattr(version, "transfer_run_id", None),
            alignment_id=getattr(version, "alignment_id", None),
            event_projection_id=getattr(version, "event_projection_id", None),
            mapping_run_created_at_utc=mapping_run_created_at_utc,
            mapping_run_node_id=mapping_run_node_id,
        )

    @staticmethod
    def _branch_view(branch) -> MappingBranchView:
        return MappingBranchView(
            branch_id=branch.branch_id,
            mapping_run_id=branch.mapping_run_id,
            name=branch.name,
            base_version_id=branch.base_version_id,
            head_version_id=branch.head_version_id,
            created_at_utc=branch.created_at_utc,
            created_by=branch.created_by,
            archived=branch.archived,
        )

    @staticmethod
    def _session_view(session) -> ReviewSessionView:
        return ReviewSessionView(
            review_session_id=session.review_session_id,
            mapping_run_id=session.mapping_run_id,
            version_id=session.version_id,
            reviewer=session.reviewer,
            status=session.status.value,
            started_at_utc=session.started_at_utc,
            completed_at_utc=session.completed_at_utc,
        )

    @staticmethod
    def _issue_view(issue) -> ReviewIssueView:
        return ReviewIssueView(
            issue_id=issue.issue_id,
            review_session_id=issue.review_session_id,
            aoi_id=issue.aoi_id,
            start_frame=issue.start_frame,
            end_frame=issue.end_frame,
            anchor_frame=issue.anchor_frame,
            issue_type=issue.issue_type,
            severity=issue.severity,
            source=issue.source,
            confidence_min=issue.confidence_min,
            status=issue.status.value,
            note=issue.note,
            correction_request_id=issue.correction_request_id,
        )

    @staticmethod
    def _fixation_annotation_status(fixation, assignment) -> str | None:
        if fixation.effective_decision != "AUTO":
            return fixation.effective_decision
        if assignment is not None and assignment.source in {"AUTO_V3", "AUTO_COMPOSITE"}:
            return fixation.automatic_status
        if assignment is not None:
            return assignment.assignment_status.value
        return fixation.automatic_status

    @staticmethod
    def _review_reference_view(reference) -> ReviewReferenceView:
        return ReviewReferenceView(
            reference_id=reference.reference_id,
            target_aoi_id=reference.target_aoi_id,
            source_project_id=reference.source_project_id,
            source_recording_id=reference.source_recording_id,
            source_frame_index=reference.source_frame_index,
            source_video_sha256=reference.source_video_sha256,
            frame_width=reference.frame_width,
            frame_height=reference.frame_height,
            mask_rle=reference.mask_rle,
            mask_sha256=reference.mask_sha256,
            source_method=reference.source_method,
            model_name=reference.model_name,
            model_version=reference.model_version,
            checkpoint=reference.checkpoint,
            prompt_points=tuple(reference.prompt_points),
            point_labels=tuple(reference.point_labels),
            scope_recording_ids=tuple(reference.scope_recording_ids),
        )

    @staticmethod
    def _review_batch_view(batch) -> ReviewBatchView:
        return ReviewBatchView(
            batch_id=batch.batch_id,
            project_id=batch.project_id,
            draft_ids=tuple(batch.draft_ids),
            recording_parent_versions=tuple(sorted(batch.recording_parent_versions.items())),
            publish_for_statistics=bool(batch.publish_for_statistics),
            status=batch.status.value,
            job_id=batch.job_id,
            idempotency_key=batch.idempotency_key,
            item_statuses=tuple(sorted(batch.item_statuses.items())),
            committed_version_ids=tuple(sorted(batch.committed_version_ids.items())),
            errors=tuple(sorted(batch.errors.items())),
        )

    @staticmethod
    def _seed_view(seed) -> EditedSeedMaskView:
        return EditedSeedMaskView(
            seed_id=seed.seed_id,
            frame_index=seed.frame_index,
            aoi_id=seed.aoi_id,
            mask_rle=seed.mask_rle,
            mask_width=seed.mask_width,
            mask_height=seed.mask_height,
            source_method=seed.source_method,
            accepted=seed.accepted,
        )

    @staticmethod
    def _correction_view(request) -> CorrectionRequestView:
        return CorrectionRequestView(
            correction_id=request.correction_id,
            mapping_run_id=request.mapping_run_id,
            branch_id=request.branch_id,
            base_version_id=request.base_version_id,
            issue_id=request.issue_id,
            aoi_id=request.aoi_id,
            start_frame=request.start_frame,
            anchor_frame=request.anchor_frame,
            end_frame=request.end_frame,
            method=request.method,
            seed_mask_reference=request.seed_mask_reference,
            status=request.status.value,
            error_message=request.error_message,
            new_version_id=request.new_version_id,
        )
