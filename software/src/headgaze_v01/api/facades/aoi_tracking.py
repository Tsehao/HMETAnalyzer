"""AOI initialization, anchors, localization, tracking, review and correction operations (delegate to AOI services)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

from headgaze_v01.api.aoi import (
    AoiReferenceRole,
    CutieRuntimeOptions,
    MaskSource,
)


class AoiTrackingFacade:
    """Mixin for ``HeadGazeEngine``: AOI SAM initialization, anchors, localization, tracking, review and correction. Each method delegates to the matching AOI service without adding logic."""

    # SAM initialization and anchors (aoi_initialization_service)
    def segment_aoi_image(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> str:
        """Run SAM segmentation on an RGB frame and return the mask as RLE."""
        return self.aoi_initialization_service.segment_image(
            image_rgb=image_rgb,
            points=points,
            point_labels=point_labels,
            bbox=bbox,
        )

    def aoi_sam_adapter(self) -> Any:
        """Return the SAM runtime adapter used for AOI segmentation (read-only handle)."""
        return self.aoi_initialization_service.sam_adapter

    def ensure_aoi_sam_model_loaded(self, cancellation: Any = None) -> None:
        """Load the SAM predictor once, honouring cancellation."""
        self.aoi_initialization_service.ensure_model_loaded(cancellation)

    def get_aoi_sam_model_state(self) -> dict:
        """Return the SAM load state and last error for display."""
        return self.aoi_initialization_service.sam_model_state

    def set_aoi_anchor(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        *,
        frame_time_us: Optional[int] = None,
        anchor_id: Optional[str] = None,
        variant_id: Optional[str] = None,
        reference_id: Optional[str] = None,
        reference_role: Optional[AoiReferenceRole] = None,
        localization_method: Optional[str] = None,
        localization_score: Optional[float] = None,
        source_recording_id: Optional[str] = None,
        source_frame_idx: Optional[int] = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
        video_identity_key: Optional[str] = None,
        derived_from_anchor_id: Optional[str] = None,
        reference_origin_source_id: Optional[str] = None,
        reuse_reason: Optional[str] = None,
        rebound_at_utc: Optional[str] = None,
    ) -> Any:
        """Persist an AOI anchor mask on one recording frame."""
        return self.aoi_initialization_service.set_anchor(
            project_id,
            recording_id,
            aoi_id,
            frame_idx,
            mask_rle,
            frame_time_us=frame_time_us,
            anchor_id=anchor_id,
            variant_id=variant_id,
            reference_id=reference_id,
            reference_role=reference_role,
            localization_method=localization_method,
            localization_score=localization_score,
            source_recording_id=source_recording_id,
            source_frame_idx=source_frame_idx,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
            video_identity_key=video_identity_key,
            derived_from_anchor_id=derived_from_anchor_id,
            reference_origin_source_id=reference_origin_source_id,
            reuse_reason=reuse_reason,
            rebound_at_utc=rebound_at_utc,
        )

    def list_aoi_anchors(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: Optional[str] = None,
    ) -> list[Any]:
        """List the AOI anchors stored for a recording."""
        return self.aoi_initialization_service.list_anchors(
            project_id, recording_id, analysis_source_id
        )

    def get_aoi_anchor(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        analysis_source_id: Optional[str] = None,
    ) -> Any:
        """Return the anchor of one AOI on a recording, or ``None``."""
        return self.aoi_initialization_service.get_anchor(
            project_id, recording_id, aoi_id, analysis_source_id
        )

    # Localization (aoi_localization_service)
    def localize_aoi_recording(
        self,
        *,
        project_id: str,
        aoi_id: str,
        target_recording_id: str,
        target_video_path: Path,
        target_frame_count: int,
        reference_image_rgb: np.ndarray,
        reference_mask: np.ndarray,
        source_recording_id: Optional[str],
        source_frame_idx: Optional[int],
        reference_id: Optional[str],
        variant_id: Optional[str],
        reference_role: Optional[str],
        existing_anchor: Any = None,
        config: object | None = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation: Any = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
    ) -> Any:
        """Localize one AOI in one target recording."""
        return self.aoi_localization_service.localize_recording(
            project_id=project_id,
            aoi_id=aoi_id,
            target_recording_id=target_recording_id,
            target_video_path=target_video_path,
            target_frame_count=target_frame_count,
            reference_image_rgb=reference_image_rgb,
            reference_mask=reference_mask,
            source_recording_id=source_recording_id,
            source_frame_idx=source_frame_idx,
            reference_id=reference_id,
            variant_id=variant_id,
            reference_role=reference_role,
            existing_anchor=existing_anchor,
            config=config,
            progress=progress,
            cancellation=cancellation,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
        )

    def aoi_localization_backend_name(self) -> str:
        """Return the display name of the active AOI localization backend."""
        return self.aoi_localization_service.backend_name

    # Frame index (aoi_frame_index_service)
    def locate_aoi_scene_video(self, project_id: str, recording_id: str) -> Path:
        """Return the scene video path used for AOI frame indexing."""
        return self.aoi_frame_index_service.locate_scene_video(project_id, recording_id)

    def get_aoi_frame_count(self, project_id: str, recording_id: str) -> int:
        """Return the indexed frame count of a recording's AOI frame index."""
        return self.aoi_frame_index_service.get_frame_count(project_id, recording_id)

    # Tracker registry and preflight (aoi_tracker_registry, aoi_tracking_preflight_service)
    def list_aoi_tracker_capabilities(self) -> list[Any]:
        """List the capabilities of every registered AOI tracker."""
        return self.aoi_tracker_registry.list_capabilities()

    def inspect_aoi_tracking_preflight(
        self,
        project_id: str,
        recording_ids: Sequence[str],
        aoi_ids: Sequence[str],
        tracker_id: str,
        range_mode: str,
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        analysis_source_ids_by_recording: Mapping[str, str] | None = None,
    ) -> Any:
        """Inspect readiness of an AOI tracking run without starting it."""
        return self.aoi_tracking_preflight_service.inspect(
            project_id,
            recording_ids,
            aoi_ids,
            tracker_id,
            range_mode,
            start_frame,
            end_frame,
            analysis_source_ids_by_recording,
        )

    # Tracking run (aoi_tracking_service)
    def run_aoi_tracking(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        start_frame: Optional[int] = None,
        end_frame: Optional[int] = None,
        tracker_id: str = "cutie",
        progress: Optional[Callable[[int, int, int], None]] = None,
        cutie_runtime_options: Optional[CutieRuntimeOptions] = None,
        cancellation: Optional[object] = None,
        analysis_source_id: str = "original_scene",
        visibility_validator: Optional[
            Callable[[int, str, Optional[np.ndarray]], object]
        ] = None,
    ) -> Any:
        """Run AOI mask tracking on one recording."""
        return self.aoi_tracking_service.run_tracking(
            project_id=project_id,
            recording_id=recording_id,
            aoi_ids=aoi_ids,
            start_frame=start_frame,
            end_frame=end_frame,
            tracker_id=tracker_id,
            progress=progress,
            cutie_runtime_options=cutie_runtime_options,
            cancellation=cancellation,
            analysis_source_id=analysis_source_id,
            visibility_validator=visibility_validator,
        )

    # Review (aoi_review_service)
    def verify_aoi_recording(
        self,
        project_id: str,
        recording_id: str,
        verified_by: Optional[str] = "expert_reviewer",
    ) -> Any:
        """Mark an AOI-tracked recording as verified."""
        return self.aoi_review_service.verify_recording(
            project_id, recording_id, verified_by=verified_by
        )

    # Mask correction (aoi_correction_service)
    def correct_aoi_single_frame(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        mask_rle: str,
        source: MaskSource = MaskSource.MANUAL,
    ) -> Any:
        """Store a corrected mask revision for one AOI frame."""
        return self.aoi_correction_service.correct_single_frame(
            project_id=project_id,
            recording_id=recording_id,
            aoi_id=aoi_id,
            frame_idx=frame_idx,
            mask_rle=mask_rle,
            source=source,
        )

    def list_aoi_mask_revisions(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
    ) -> list[Any]:
        """List the mask revisions stored for one AOI frame."""
        return self.aoi_correction_service.list_revisions(
            project_id=project_id,
            recording_id=recording_id,
            aoi_id=aoi_id,
            frame_idx=frame_idx,
        )

    def activate_aoi_mask_revision(
        self,
        project_id: str,
        recording_id: str,
        aoi_id: str,
        frame_idx: int,
        revision: int,
    ) -> Any:
        """Make one stored mask revision the active one for an AOI frame."""
        return self.aoi_correction_service.activate_revision(
            project_id=project_id,
            recording_id=recording_id,
            aoi_id=aoi_id,
            frame_idx=frame_idx,
            revision=revision,
        )

    # Recording resources (recording_resource_service)
    def get_recording_resource_snapshot(self, project_id: str, recording_id: str) -> Any:
        """Return the recording resource snapshot, building it when missing."""
        return self.recording_resource_service.get_or_build_snapshot(project_id, recording_id)
