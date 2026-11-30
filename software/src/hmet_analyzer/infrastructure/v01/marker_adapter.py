"""V01 adapter implementing the GUI MarkerPort."""

from __future__ import annotations

from typing import Any, Optional

from headgaze_v01.api.contracts import (
    AddManualMarkerRequest,
    DeleteManualMarkerRequest,
    GetExperimentMarkersRequest,
    GetMarkerRuleSetRequest,
    ImportExperimentMarkersRequest,
    InitializeExperimentMarkersRequest,
    ListMarkerCandidatesRequest,
    SaveMarkerRuleSetRequest,
    UpdateManualMarkerRequest,
)
from headgaze_v01.api.engine import HeadGazeEngine
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.dto.marker import (
    MarkerCandidateView,
    MarkerDiagnosticView,
    MarkerPairRuleView,
    MarkerProjectionView,
    MarkerRevisionView,
    MarkerRowView,
    MarkerRuleSetView,
    SegmentationCandidateView,
    SegmentationPreviewView,
    SegmentationReceiptView,
)
from hmet_analyzer.application.ports.marker_port import MarkerPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error


class V01MarkerAdapter(MarkerPort):
    """Map HeadGazeEngine marker DTOs to GUI-side immutable views."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL

    # ------------------------------------------------------------------
    # Marker revisions
    # ------------------------------------------------------------------
    def get_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> MarkerRevisionView:
        try:
            response = self._engine.get_experiment_markers(
                GetExperimentMarkersRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(response.revision)

    def list_marker_candidates(
        self,
        project_id: str,
        recording_id: str,
    ) -> tuple[MarkerCandidateView, ...]:
        try:
            response = self._engine.list_marker_candidates(
                ListMarkerCandidatesRequest(project_id=project_id, recording_id=recording_id)
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return tuple(
            MarkerCandidateView(
                file_name=item.file_name,
                relative_path=item.relative_path,
                size_bytes=item.size_bytes,
                sha256=item.sha256,
            )
            for item in response.candidates
        )

    def import_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        file_path: str,
        profile: dict[str, Any] | None = None,
    ) -> MarkerRevisionView:
        try:
            revision = self._engine.import_experiment_markers(
                ImportExperimentMarkersRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    video_sha256=video_sha256,
                    file_path=file_path,
                    profile=profile,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(revision)

    def initialize_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
    ) -> MarkerRevisionView:
        try:
            revision = self._engine.initialize_experiment_markers(
                InitializeExperimentMarkersRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    video_sha256=video_sha256,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(revision)

    def add_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_code: str,
        frame_idx: int,
        marker_label: str = "",
        note: str = "",
        pair_key: str = "",
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevisionView:
        try:
            revision = self._engine.add_manual_marker(
                AddManualMarkerRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    video_sha256=video_sha256,
                    marker_code=marker_code,
                    frame_idx=frame_idx,
                    marker_label=marker_label,
                    note=note,
                    pair_key=pair_key,
                    based_on_revision_id=based_on_revision_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(revision)

    def update_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_id: str,
        marker_code: Optional[str] = None,
        frame_idx: Optional[int] = None,
        note: Optional[str] = None,
        pair_key: Optional[str] = None,
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevisionView:
        try:
            revision = self._engine.update_manual_marker(
                UpdateManualMarkerRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    video_sha256=video_sha256,
                    marker_id=marker_id,
                    marker_code=marker_code,
                    frame_idx=frame_idx,
                    note=note,
                    pair_key=pair_key,
                    based_on_revision_id=based_on_revision_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(revision)

    def delete_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_id: str,
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevisionView:
        try:
            revision = self._engine.delete_manual_marker(
                DeleteManualMarkerRequest(
                    project_id=project_id,
                    recording_id=recording_id,
                    analysis_source_id=analysis_source_id,
                    video_sha256=video_sha256,
                    marker_id=marker_id,
                    based_on_revision_id=based_on_revision_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._revision_view(revision)

    # ------------------------------------------------------------------
    # Rules
    # ------------------------------------------------------------------
    def get_rule_set(
        self,
        project_id: str,
        design_revision_id: str,
    ) -> MarkerRuleSetView | None:
        try:
            response = self._engine.get_marker_rule_set(
                GetMarkerRuleSetRequest(project_id=project_id, design_revision_id=design_revision_id)
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._rule_set_view(response.rule_set) if response.rule_set else None

    def save_rule_set(
        self,
        project_id: str,
        design_revision_id: str,
        rules: tuple[dict[str, Any], ...],
        ignore_codes: tuple[str, ...] = (),
        based_on_rule_revision_id: Optional[str] = None,
    ) -> MarkerRuleSetView:
        from headgaze_v01.api.contracts import MarkerPairRuleDTO

        try:
            rule_set = self._engine.save_marker_rule_set(
                SaveMarkerRuleSetRequest(
                    project_id=project_id,
                    design_revision_id=design_revision_id,
                    rules=[MarkerPairRuleDTO.model_validate(item) for item in rules],
                    ignore_codes=list(ignore_codes),
                    based_on_rule_revision_id=based_on_rule_revision_id,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return self._rule_set_view(rule_set)

    # ------------------------------------------------------------------
    # Segmentation
    # ------------------------------------------------------------------
    def preview_epoch_segmentation(self, request: Any) -> SegmentationPreviewView:
        try:
            preview = self._engine.preview_epoch_segmentation(request)
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return SegmentationPreviewView(
            preview_id=preview.preview_id,
            project_id=preview.project_id,
            recording_id=preview.recording_id,
            analysis_source_id=preview.analysis_source_id,
            signature_sha256=preview.signature_sha256,
            projection=self._projection_view(preview.projection),
            candidates=tuple(
                SegmentationCandidateView(
                    candidate_id=item.candidate_id,
                    rule_id=item.rule_id,
                    factor_id=item.factor_id,
                    level_id=item.level_id,
                    start_marker_id=item.start_marker_id,
                    end_marker_id=item.end_marker_id,
                    start_frame_idx=item.start_frame_idx,
                    end_frame_idx=item.end_frame_idx,
                    start_time_us=item.start_time_us,
                    end_time_exclusive_us=item.end_time_exclusive_us,
                    time_quality=item.time_quality,
                    start_residual_us=item.start_residual_us,
                    end_residual_us=item.end_residual_us,
                    warnings=tuple(item.warnings),
                )
                for item in preview.candidates
            ),
            warnings=tuple(self._diag_view(item) for item in preview.warnings),
            errors=tuple(self._diag_view(item) for item in preview.errors),
            submittable=preview.submittable,
            existing_section_count=preview.existing_section_count,
            overlapping_existing_count=preview.overlapping_existing_count,
            created_at_utc=preview.created_at_utc,
        )

    def commit_epoch_segmentation(self, request: Any) -> SegmentationReceiptView:
        try:
            receipt = self._engine.commit_epoch_segmentation(request)
        except HeadGazeError as error:
            raise map_v01_error(error) from error
        return SegmentationReceiptView(
            epoch_revision_id=receipt.epoch_revision_id,
            signature_sha256=receipt.signature_sha256,
            created_revision=receipt.created_revision,
            kept_section_count=receipt.kept_section_count,
            replaced_section_count=receipt.replaced_section_count,
            added_section_count=receipt.added_section_count,
            revision=receipt.revision,
        )

    # ------------------------------------------------------------------
    # View projections
    # ------------------------------------------------------------------
    @staticmethod
    def _diag_view(item) -> MarkerDiagnosticView:
        return MarkerDiagnosticView(
            severity=item.severity,
            code=item.code,
            message=item.message,
            marker_id=item.marker_id,
            row_index=item.row_index,
        )

    @classmethod
    def _revision_view(cls, item) -> MarkerRevisionView:
        return MarkerRevisionView(
            marker_revision_id=item.marker_revision_id,
            project_id=item.project_id,
            recording_id=item.recording_id,
            parent_revision_id=item.parent_revision_id,
            reference_analysis_source_id=item.reference_analysis_source_id,
            reference_video_sha256=item.reference_video_sha256,
            availability=item.availability,
            row_count=item.row_count,
            valid_row_count=item.valid_row_count,
            markers=tuple(
                MarkerRowView(
                    marker_id=marker.marker_id,
                    marker_code=marker.marker_code,
                    marker_label=marker.marker_label,
                    origin=marker.origin,
                    frame_idx=marker.frame_idx,
                    source_relative_time_us=marker.source_relative_time_us,
                    raw_time_value=marker.raw_time_value,
                    raw_time_unit=marker.raw_time_unit,
                    raw_clock_domain=marker.raw_clock_domain,
                    pair_key=marker.pair_key,
                    note=marker.note,
                    tombstone=marker.tombstone,
                    created_at_utc=marker.created_at_utc,
                )
                for marker in item.markers
            ),
            diagnostics=tuple(cls._diag_view(diag) for diag in item.diagnostics),
            source_files=tuple(dict(source) for source in item.source_files),
            profile_snapshot=dict(item.profile_snapshot),
            created_at_utc=item.created_at_utc,
        )

    @staticmethod
    def _rule_set_view(item) -> MarkerRuleSetView:
        return MarkerRuleSetView(
            rule_revision_id=item.rule_revision_id,
            project_id=item.project_id,
            design_revision_id=item.design_revision_id,
            pairing_mode=item.pairing_mode,
            boundary_policy=item.boundary_policy,
            rules=tuple(
                MarkerPairRuleView(
                    rule_id=rule.rule_id,
                    start_code=rule.start_code,
                    end_code=rule.end_code,
                    pair_group=rule.pair_group,
                    factor_id=rule.factor_id,
                    level_id=rule.level_id,
                    ignore_codes=tuple(rule.ignore_codes),
                )
                for rule in item.rules
            ),
            ignore_codes=tuple(item.ignore_codes),
            parent_revision_id=item.parent_revision_id,
            created_at_utc=item.created_at_utc,
        )

    @staticmethod
    def _projection_view(item) -> MarkerProjectionView:
        return MarkerProjectionView(
            marker_revision_id=item.marker_revision_id,
            analysis_source_id=item.analysis_source_id,
            analysis_source_kind=item.analysis_source_kind,
            video_sha256=item.video_sha256,
            total_frames=item.total_frames,
            frame_index_base=item.frame_index_base,
            time_quality=item.time_quality,
            time_index_id=item.time_index_id,
            status=item.status,
            unresolved_reason=item.unresolved_reason,
        )
