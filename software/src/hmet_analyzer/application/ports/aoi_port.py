"""AOI Subsystem Port Protocol for Application Layer."""

from __future__ import annotations

from typing import Callable, Mapping, Optional, Protocol, Sequence
import numpy as np

from hmet_analyzer.application.dto.aoi import (
    AoiAnchorView,
    AoiCandidateView,
    AoiCompositePreflightView,
    AoiCompositeRunView,
    AoiDefinitionView,
    AoiPhotoSaveRequest,
    AoiSemanticSaveRequest,
    AoiMappingReadinessView,
    AoiWeightedMappingV3PreflightView,
    AoiLocalizationBatchView,
    AoiMaskRevisionView,
    AoiResolvedReferenceView,
    AoiReferenceView,
    AoiReviewView,
    AoiSegmentedMaskView,
    AoiVariantView,
    PhotoModelPreviewView,
    PhotoModelStatusView,
    PretrainedYoloModelView,
    TrackerCapabilityView,
    TrackingPreflightView,
    TrackingRunView,
)
from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.dto.sync_preview import (
    RecordingVideoChoiceView,
    SceneVideoDescriptorView,
)


class AOIPort(Protocol):
    @property
    def capability(self) -> CapabilityState:
        ...

    # Library Management
    def list_aois(self, project_id: str) -> list[AoiDefinitionView]:
        ...

    def get_aoi(self, project_id: str, aoi_id: str) -> AoiDefinitionView:
        ...

    def create_aoi(
        self,
        project_id: str,
        name: str,
        description: str = "",
        color_hex: str = "#3B82F6",
        aoi_id: Optional[str] = None,
        semantic_label: Optional[str] = None,
    ) -> AoiDefinitionView:
        ...

    def update_aoi(
        self,
        project_id: str,
        aoi_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color_hex: Optional[str] = None,
    ) -> AoiDefinitionView:
        ...

    def delete_aoi(self, project_id: str, aoi_id: str) -> None:
        ...

    def add_reference(
        self,
        project_id: str,
        aoi_id: str,
        source_type: str,
        source_image_bytes: bytes,
        mask_rle: Optional[str] = None,
        metadata: Optional[dict] = None,
        analysis_source_id: str = "original_scene",
        source_recording_id: Optional[str] = None,
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
    ) -> AoiReferenceView:
        ...

    def save_photo_aoi(self, request: AoiPhotoSaveRequest) -> AoiDefinitionView:
        """Atomically save a complete photo AOI and its immutable references."""
        ...

    def delete_reference(self, project_id: str, aoi_id: str, reference_id: str) -> None:
        ...

    # Recording/source and group management
    def list_recording_choices(self, project_id: str) -> list[RecordingVideoChoiceView]:
        ...

    def resolve_analysis_source_identity_key(
        self, project_id: str, recording_id: str, source_id: str
    ) -> str | None:
        """Return the video identity key of an analysis source, or None when it has none."""
        ...

    def get_scene_video(self, project_id: str, recording_id: str) -> SceneVideoDescriptorView:
        ...

    def create_variant(
        self,
        project_id: str,
        aoi_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> AoiVariantView:
        ...

    def update_variant_scope(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
    ) -> AoiVariantView:
        ...

    def resolve_reference(
        self,
        project_id: str,
        aoi_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> Optional[AoiResolvedReferenceView]:
        ...

    # Segmentation & Anchors
    def segment_image(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> str:
        ...

    def segment_frame(
        self,
        image_rgb: np.ndarray,
        points: Sequence[tuple[float, float]],
        point_labels: Sequence[int],
    ) -> AoiSegmentedMaskView:
        ...

    def preload_sam_model(
        self, cancellation: Optional[CancellationPort] = None
    ) -> dict:
        """Warm the SAM2 runtime off the UI thread.

        Returns ``{"state": str, "error": str | None}`` describing the real
        runtime state after the call.  Concurrent calls are deduplicated by
        the backend adapter; cancellation is cooperative.
        """
        ...

    def save_aoi_edit(
        self,
        *,
        project_id: str,
        current_recording_id: str,
        edit_target: str,
        aoi_id: Optional[str],
        variant_id: Optional[str],
        name: str,
        description: str,
        color_hex: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        frame_idx: int,
        frame_time_us: int,
        image_rgb: np.ndarray,
        candidate: Optional[AoiCandidateView],
        semantic_label: Optional[str] = None,
        analysis_source_id: str = "original_scene",
    ) -> AoiDefinitionView:
        ...

    def delete_override(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        recording_id: str,
    ) -> None:
        ...

    def list_anchors(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: Optional[str] = None,
    ) -> list[AoiAnchorView]:
        ...

    def set_anchor(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        *,
        frame_time_us: Optional[int] = None,
        variant_id: Optional[str] = None,
        reference_id: Optional[str] = None,
        reference_role: Optional[str] = None,
        localization_method: Optional[str] = None,
        localization_score: Optional[float] = None,
        source_recording_id: Optional[str] = None,
        source_frame_idx: Optional[int] = None,
        analysis_source_id: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
    ) -> AoiAnchorView:
        ...

    def localize_aoi_recordings(
        self,
        project_id: str,
        aoi_id: str,
        recording_ids: Sequence[str],
        config: Optional[object] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
        analysis_source_id: str = "original_scene",
    ) -> AoiLocalizationBatchView:
        """Create independent local anchors before within-recording tracking."""
        ...

    def prepare_weighted_fixation_mapping_v3(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
    ) -> AoiWeightedMappingV3PreflightView:
        """Resolve V3 source/event/reference/fixation/CUDA inputs without writes."""
        ...

    def prepare_composite_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
    ) -> AoiCompositePreflightView:
        """Resolve composite source/event/binding inputs and perform preflight checks."""
        ...

    def count_mapping_fixations(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> int:
        """Return how many fixations a composite AOI mapping run would process."""
        ...

    def run_composite_mapping(
        self,
        project_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: Optional[str] = None,
        config: Optional[object] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
        event_run_id: Optional[str] = None,
        aoi_ids: Optional[Sequence[str]] = None,
        fixation_ids: Optional[Sequence[str | int]] = None,
        frame_range: Optional[tuple[int, int]] = None,
        prepared_scope: Optional[AoiCompositePreflightView] = None,
    ) -> AoiCompositeRunView:
        """Run the composite AOI mapping pipeline across enabled strategies."""
        ...

    def get_photo_model_status(
        self,
        project_id: str,
        aoi_ids: Optional[Sequence[str]] = None,
    ) -> PhotoModelStatusView:
        """Photo model readiness; ``aoi_ids`` limits the AOIs that decide the overall state."""
        ...

    def train_photo_model(
        self,
        project_id: str,
        *,
        assume_no_overlap: bool,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
    ) -> str:
        """Train a new unconfirmed revision and return its revision id."""
        ...

    def build_photo_model_preview(
        self,
        project_id: str,
        revision_id: str,
        recording_id: str,
        *,
        analysis_source_id: str = "original_scene",
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Optional[CancellationPort] = None,
    ) -> PhotoModelPreviewView:
        """Check a revision on one recording and save its preview images."""
        ...

    def confirm_photo_model(self, project_id: str, revision_id: str) -> None:
        """Make a revision the active photo model."""
        ...

    def discard_photo_model(self, project_id: str, revision_id: str) -> None:
        """Delete a revision that was never confirmed."""
        ...

    def save_semantic_aoi(
        self,
        request: AoiSemanticSaveRequest,
    ) -> AoiDefinitionView:
        """Save a semantic AOI definition in the AOI Library."""
        ...

    def list_pretrained_yolo_models(
        self,
    ) -> list[PretrainedYoloModelView]:
        """List registered pretrained YOLO models and availability."""
        ...

    def get_mapping_readiness(
        self,
        *,
        project_id: str,
        recording_id: str,
        aoi_ids: Optional[Sequence[str]] = None,
        required_reference_paths: Optional[Sequence[str]] = None,
    ) -> AoiMappingReadinessView:
        """Return the light mapping-readiness verdict for the run-button gate."""
        raise NotImplementedError

    # Tracking & Runs
    def run_tracking(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        tracker_id: str = "cutie",
        progress: Optional[Callable[[int, int, int], None]] = None,
        cutie_runtime_options: Optional[object] = None,
        cancellation: Optional[CancellationPort] = None,
        analysis_source_id: str = "original_scene",
    ) -> TrackingRunView:
        ...

    def list_tracker_capabilities(self) -> list[TrackerCapabilityView]:
        ...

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
        ...

    # Review, Revisions & Verification
    def get_review(self, project_id: str, recording_id: str) -> AoiReviewView:
        ...

    def verify_recording(
        self,
        project_id: str,
        recording_id: str,
        verified_by: Optional[str] = "expert_reviewer",
    ) -> AoiReviewView:
        ...

    def correct_single_frame(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        source: str = "MANUAL",
    ) -> AoiMaskRevisionView:
        ...

    def list_revisions(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
    ) -> list[AoiMaskRevisionView]:
        ...

    def activate_revision(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        revision: int,
    ) -> AoiMaskRevisionView:
        ...
