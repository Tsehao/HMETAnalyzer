"""Tracker capabilities/preflight, tracking runs, review view, corrections and revisions."""

from __future__ import annotations

from typing import (
    Callable,
    Mapping,
    Optional,
    Sequence,
)


from headgaze_v01.api.errors import HeadGazeError
from headgaze_v01.api.aoi import (
    CutieRuntimeOptions,
    MaskSource,
)
from hmet_analyzer.application.dto.aoi import (
    AoiMaskRevisionView,
    AoiReviewView,
    MaskSourceView,
    RecordingAoiStatusView,
    TrackingRunView,
    TrackerCapabilityView,
    TrackingPreflightView,
    TrackingReadinessView,
)
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import to_v01_cancellation_token
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class TrackingReviewMixin:
    """Tracker capabilities/preflight, tracking runs, review view, corrections and revisions."""

    def list_tracker_capabilities(self) -> list[TrackerCapabilityView]:
        return [
            TrackerCapabilityView(
                tracker_id=capability.tracker_id,
                display_name=capability.display_name,
                backend=capability.backend,
                checkpoint=capability.checkpoint,
                model_version=capability.model_version,
                device=capability.device,
                supports_backward=capability.supports_backward,
                supports_multi_object=capability.supports_multi_object,
                reason=capability.reason,
            )
            for capability in self._engine.list_aoi_tracker_capabilities()
        ]

    def get_tracking_preflight(
        self,
        project_id: str,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        tracker_id: str,
        range_mode: str,
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        analysis_source_ids_by_recording: Optional[Mapping[str, str]] = None,
    ) -> TrackingPreflightView:
        try:
            result = self._engine.inspect_aoi_tracking_preflight(
                project_id,
                recording_ids,
                aoi_ids,
                tracker_id,
                range_mode,
                start_frame,
                end_frame,
                analysis_source_ids_by_recording,
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return TrackingPreflightView(
            batch_id=result.batch_id,
            selected_recording_ids=tuple(result.selected_recording_ids),
            selected_aoi_ids=tuple(result.selected_aoi_ids),
            rows=tuple(
                TrackingReadinessView(
                    recording_id=row.recording_id,
                    aoi_id=row.aoi_id,
                    reference_type=row.reference_type,
                    reference_id=row.reference_id,
                    variant_id=row.variant_id,
                    anchor_id=row.anchor_id,
                    anchor_frame_idx=row.anchor_frame_idx,
                    anchor_frame_time_us=row.anchor_frame_time_us,
                    video_available=row.video_available,
                    frame_count=row.frame_count,
                    tracker_available=row.tracker_available,
                    tracker_reason=row.tracker_reason,
                    status=row.status,
                    blocking_reasons=tuple(row.blocking_reasons),
                    analysis_source_id=getattr(
                        row, "analysis_source_id", "original_scene"
                    ),
                    analysis_source_kind=getattr(
                        row, "analysis_source_kind", "original_scene"
                    ),
                    source_video_sha256=getattr(row, "source_video_sha256", None),
                    transfer_run_id=getattr(row, "transfer_run_id", None),
                    alignment_id=getattr(row, "alignment_id", None),
                    event_projection_id=getattr(row, "event_projection_id", None),
                )
                for row in result.rows
            ),
            can_start=result.can_start,
            blocking_reasons=tuple(result.blocking_reasons),
            analysis_source_ids_by_recording=tuple(
                (str(recording_id), str(source_id))
                for recording_id, source_id in getattr(
                    result, "analysis_source_ids_by_recording", ()
                )
            ),
        )

    def run_tracking(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        tracker_id: str = "cutie",
        progress: Optional[Callable[[int, int, int], None]] = None,
        cutie_runtime_options: Optional[CutieRuntimeOptions] = None,
        cancellation: Optional[CancellationPort] = None,
        analysis_source_id: str = "original_scene",
    ) -> TrackingRunView:
        try:
            run = self._engine.run_aoi_tracking(
                project_id=project_id,
                recording_id=recording_id,
                aoi_ids=aoi_ids,
                start_frame=start_frame,
                end_frame=end_frame,
                tracker_id=tracker_id,
                progress=progress,
                cutie_runtime_options=cutie_runtime_options,
                cancellation=to_v01_cancellation_token(cancellation),
                analysis_source_id=analysis_source_id,
            )
            return TrackingRunView(
                run_id=run.run_id,
                recording_id=run.recording_id,
                tracker=run.tracker,
                start_frame=run.start_frame,
                end_frame=run.end_frame,
                anchor_frame=run.anchor_frame,
                aoi_ids=tuple(run.aoi_ids),
                created_at_utc=run.created_at_utc,
                analysis_source_id=getattr(run, "analysis_source_id", "original_scene"),
                analysis_source_kind=getattr(run, "analysis_source_kind", "original_scene"),
                source_video_sha256=getattr(run, "source_video_sha256", None),
                transfer_run_id=getattr(run, "transfer_run_id", None),
                alignment_id=getattr(run, "alignment_id", None),
                event_projection_id=getattr(run, "event_projection_id", None),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_review(self, project_id: str, recording_id: str) -> AoiReviewView:
        try:
            r = self._engine.get_aoi_review(project_id, recording_id)
            return AoiReviewView(
                recording_id=r.recording_id,
                status=RecordingAoiStatusView(r.status.value),
                issue_review_completed=r.issue_review_completed,
                full_review_completed=r.full_review_completed,
                verified_at_utc=r.verified_at_utc,
                verified_by=r.verified_by,
                verified_data_hash=r.verified_data_hash,
                mapping_lineage_revision_id=r.mapping_lineage_revision_id,
                verification_id=r.verification_id,
                current_data_revision=r.current_data_revision,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def verify_recording(
        self,
        project_id: str,
        recording_id: str,
        verified_by: Optional[str] = "expert_reviewer",
    ) -> AoiReviewView:
        try:
            self._engine.verify_aoi_recording(
                project_id, recording_id, verified_by=verified_by
            )
            return self.get_review(project_id, recording_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def correct_single_frame(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        source: str = "MANUAL",
    ) -> AoiMaskRevisionView:
        try:
            src = MaskSource(source)
            rev = self._engine.correct_aoi_single_frame(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                frame_idx=frame_idx,
                mask_rle=mask_rle,
                source=src,
            )
            bbox = (
                (rev.bbox_x, rev.bbox_y, rev.bbox_w, rev.bbox_h)
                if rev.bbox_x is not None
                else None
            )
            centroid = (
                (rev.centroid_x, rev.centroid_y)
                if rev.centroid_x is not None
                else None
            )
            return AoiMaskRevisionView(
                recording_id=rev.recording_id,
                frame_idx=rev.frame_idx,
                aoi_id=rev.aoi_id,
                revision=rev.revision,
                is_active=rev.is_active,
                source=MaskSourceView(rev.source.value),
                mask_height=rev.mask_height,
                mask_width=rev.mask_width,
                rle_counts=rev.rle_counts,
                bbox=bbox,
                centroid=centroid,
                area=rev.area,
                model_score_raw=rev.model_score_raw,
                parent_revision=rev.parent_revision,
                run_id=rev.run_id,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def list_revisions(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
    ) -> list[AoiMaskRevisionView]:
        try:
            revs = self._engine.list_aoi_mask_revisions(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                frame_idx=frame_idx,
            )
            res = []
            for rev in revs:
                bbox = (
                    (rev.bbox_x, rev.bbox_y, rev.bbox_w, rev.bbox_h)
                    if rev.bbox_x is not None
                    else None
                )
                centroid = (
                    (rev.centroid_x, rev.centroid_y)
                    if rev.centroid_x is not None
                    else None
                )
                res.append(
                    AoiMaskRevisionView(
                        recording_id=rev.recording_id,
                        frame_idx=rev.frame_idx,
                        aoi_id=rev.aoi_id,
                        revision=rev.revision,
                        is_active=rev.is_active,
                        source=MaskSourceView(rev.source.value),
                        mask_height=rev.mask_height,
                        mask_width=rev.mask_width,
                        rle_counts=rev.rle_counts,
                        bbox=bbox,
                        centroid=centroid,
                        area=rev.area,
                        model_score_raw=rev.model_score_raw,
                        parent_revision=rev.parent_revision,
                        run_id=rev.run_id,
                    )
                )
            return res
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def activate_revision(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        revision: int,
    ) -> AoiMaskRevisionView:
        try:
            rev = self._engine.activate_aoi_mask_revision(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                frame_idx=frame_idx,
                revision=revision,
            )
            bbox = (
                (rev.bbox_x, rev.bbox_y, rev.bbox_w, rev.bbox_h)
                if rev.bbox_x is not None
                else None
            )
            centroid = (
                (rev.centroid_x, rev.centroid_y)
                if rev.centroid_x is not None
                else None
            )
            return AoiMaskRevisionView(
                recording_id=rev.recording_id,
                frame_idx=rev.frame_idx,
                aoi_id=rev.aoi_id,
                revision=rev.revision,
                is_active=rev.is_active,
                source=MaskSourceView(rev.source.value),
                mask_height=rev.mask_height,
                mask_width=rev.mask_width,
                rle_counts=rev.rle_counts,
                bbox=bbox,
                centroid=centroid,
                area=rev.area,
                model_score_raw=rev.model_score_raw,
                parent_revision=rev.parent_revision,
                run_id=rev.run_id,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
