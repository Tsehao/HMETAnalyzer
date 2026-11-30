"""Correction requests, seed mask preview/accept, and revision recompute runs.

Methods are moved verbatim from review_adapter.py and mixed into
V01ReviewAdapter. This module must not import review_adapter."""

from __future__ import annotations

from pathlib import Path
import uuid
from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.review import CorrectionStatus, EditedSeedMask, RecomputeProgress, ReviewIssueStatus, ReviewRevisionValidationError
from hmet_analyzer.application.dto.review import CorrectionRequestView, EditedSeedMaskView, RecomputeProgressView, RecomputeResultView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class CorrectionRequestsMixin:
    """Correction requests, seed mask preview/accept, and revision recompute runs."""

    def preview_mask(
        self,
        project_id: str,
        recording_id: str,
        frame_index: int,
        aoi_id: str,
        image_rgb,
        points: tuple[tuple[float, float], ...],
        point_labels: tuple[int, ...],
        source_method: str,
    ) -> EditedSeedMaskView:
        try:
            seed = self._engine.preview_mask_edit(
                image_rgb,
                frame_index=frame_index,
                aoi_id=aoi_id,
                points=points,
                point_labels=point_labels,
                source_method=source_method,
            )
            return self._seed_view(seed)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (TypeError, ValueError, RuntimeError) as e:
            raise UserError(
                code="MASK_PREVIEW_FAILED",
                title=QCoreApplication.translate("CorrectionRequestsMixin", "Mask preview failed"),
                message=str(e),
                retryable=True,
            ) from e

    def accept_mask(
        self,
        project_id: str,
        recording_id: str,
        seed: EditedSeedMaskView,
    ) -> str:
        try:
            accepted = EditedSeedMask.model_validate(seed.__dict__).model_copy(
                update={"accepted": True}
            )
            return self._engine.accept_mask_editor_seed(
                project_id, recording_id, accepted
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (TypeError, ValueError, RuntimeError) as e:
            raise UserError(
                code="MASK_ACCEPT_FAILED",
                title=QCoreApplication.translate("CorrectionRequestsMixin", "Mask acceptance failed"),
                message=str(e),
                retryable=False,
            ) from e

    def list_correction_requests(
        self,
        project_id: str,
        recording_id: str,
        branch_id: str | None = None,
    ) -> list[CorrectionRequestView]:
        try:
            requests = self._engine.list_correction_requests(
                project_id,
                recording_id,
                branch_id=branch_id,
            )
            return [self._correction_view(request) for request in requests]
        except HeadGazeError as e:
            raise map_v01_error(e) from e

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
        try:
            branch = self._engine.get_mapping_branch(
                project_id, recording_id, branch_id
            )
            if branch.name == "main":
                branch = self._engine.create_mapping_branch(
                    project_id,
                    recording_id,
                    mapping_run_id,
                    base_version_id,
                    f"review-{uuid.uuid4().hex[:8]}",
                )
                branch_id = branch.branch_id
            request = self._engine.create_correction_request(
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
            )
            if issue_id:
                self._engine.update_review_issue(
                    project_id,
                    recording_id,
                    issue_id,
                    status=ReviewIssueStatus.CORRECTION_CREATED,
                    correction_request_id=request.correction_id,
                )
            return self._correction_view(request)
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="CORRECTION_INVALID",
                title=QCoreApplication.translate("CorrectionRequestsMixin", "Invalid correction request"),
                message=str(e),
                retryable=False,
            ) from e

    def delete_correction_request(
        self,
        project_id: str,
        recording_id: str,
        correction_id: str,
    ) -> None:
        try:
            self._engine.delete_correction_request(
                project_id,
                recording_id,
                correction_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except ValueError as e:
            raise UserError(
                code="CORRECTION_INVALID",
                title=QCoreApplication.translate("CorrectionRequestsMixin", "Correction request cannot be deleted"),
                message=str(e),
                retryable=False,
            ) from e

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
        """Run pending requests off the GUI thread and commit one child version."""
        backend = self._engine.create_cutie_propagation_backend(
            runtime_options=cutie_runtime_options,
        )

        def source_video_path_resolver(
            source_project_id: str,
            source_recording_id: str,
            source_id: str,
        ) -> str | None:
            resolve_source = getattr(self._engine, "resolve_analysis_source", None)
            if not callable(resolve_source):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("CorrectionRequestsMixin", "external recompute requires the AnalysisSource resolver")
                )
            resolved_source = resolve_source(
                ResolveAnalysisSourceRequest(
                    project_id=source_project_id,
                    recording_id=source_recording_id,
                    source_id=source_id,
                )
            )
            path = str(getattr(resolved_source, "video_path", "") or "")
            if (
                not bool(getattr(resolved_source, "available", False))
                or str(getattr(resolved_source, "kind", "")) != "synced_external"
                or not path
                or not Path(path).is_file()
            ):
                raise ReviewRevisionValidationError(
                    QCoreApplication.translate("CorrectionRequestsMixin", "selected external recompute source video is unavailable")
                )
            return path

        service = self._engine.create_recompute_service(
            backend,
            seed_loader=self._engine.load_mask_editor_seed,
            source_video_path_resolver=source_video_path_resolver,
        )

        def emit_progress(item: RecomputeProgress) -> None:
            if progress is not None:
                progress(
                    RecomputeProgressView(
                        job_id=item.job_id,
                        current_correction=item.current_correction,
                        total_corrections=item.total_corrections,
                        aoi_id=item.aoi_id,
                        current_frame=item.current_frame,
                        range_start=item.range_start,
                        range_end=item.range_end,
                        overall_fraction=item.overall_fraction,
                        status=item.status,
                        message=item.message,
                    )
                )

        token = getattr(cancellation, "token", cancellation)
        try:
            result = service.run(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                correction_ids,
                progress=emit_progress,
                cancellation=token,
            )
            child = self._engine.commit_recomputed_mapping_version(
                project_id,
                recording_id,
                branch_id,
                base_version_id,
                result.staging_path,
                analysis_source_id=result.analysis_source_id,
                analysis_source_kind=result.analysis_source_kind,
                source_video_sha256=result.source_video_sha256,
                transfer_run_id=result.transfer_run_id,
                alignment_id=result.alignment_id,
                event_projection_id=result.event_projection_id,
            )
            for correction_id in result.correction_ids:
                self._engine.set_correction_request_status(
                    project_id,
                    recording_id,
                    correction_id,
                    CorrectionStatus.COMPLETED,
                    new_version_id=child.version_id,
                )
            return RecomputeResultView(
                job_id=result.job_id,
                branch_id=branch_id,
                base_version_id=base_version_id,
                correction_ids=result.correction_ids,
                child_version_id=child.version_id,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except (OSError, RuntimeError, TypeError, ValueError) as e:
            raise UserError(
                code="RECOMPUTE_FAILED",
                title=QCoreApplication.translate("CorrectionRequestsMixin", "AOI revision recompute failed"),
                message=str(e),
                retryable=True,
            ) from e
