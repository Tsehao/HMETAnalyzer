"""Application boundary for experiment markers and Epoch segmentation."""

from __future__ import annotations

from typing import Any, Optional, Protocol

from hmet_analyzer.application.dto.marker import (
    MarkerCandidateView,
    MarkerRevisionView,
    MarkerRuleSetView,
    SegmentationPreviewView,
    SegmentationReceiptView,
)


class MarkerPort(Protocol):
    """Marker revisions, candidate discovery, rules and segmentation.

    All reads are side-effect free: a recording without marker artifacts
    reports a virtual ABSENT revision.  Writes create immutable child
    revisions; raw source directories are never modified.
    """

    def get_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> MarkerRevisionView: ...

    def list_marker_candidates(
        self,
        project_id: str,
        recording_id: str,
    ) -> tuple[MarkerCandidateView, ...]: ...

    def import_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        file_path: str,
        profile: dict[str, Any] | None = None,
    ) -> MarkerRevisionView: ...

    def initialize_markers(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
    ) -> MarkerRevisionView: ...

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
    ) -> MarkerRevisionView: ...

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
    ) -> MarkerRevisionView: ...

    def delete_manual_marker(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
        video_sha256: str,
        *,
        marker_id: str,
        based_on_revision_id: Optional[str] = None,
    ) -> MarkerRevisionView: ...

    def get_rule_set(
        self,
        project_id: str,
        design_revision_id: str,
    ) -> MarkerRuleSetView | None: ...

    def save_rule_set(
        self,
        project_id: str,
        design_revision_id: str,
        rules: tuple[dict[str, Any], ...],
        ignore_codes: tuple[str, ...] = (),
        based_on_rule_revision_id: Optional[str] = None,
    ) -> MarkerRuleSetView: ...

    def preview_epoch_segmentation(
        self,
        request: Any,
    ) -> SegmentationPreviewView: ...

    def commit_epoch_segmentation(
        self,
        request: Any,
    ) -> SegmentationReceiptView: ...
