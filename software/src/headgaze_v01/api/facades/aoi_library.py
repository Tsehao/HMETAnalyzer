"""AOI library, reference, variant and override operations (delegate to ``aoi_library_service``)."""
from __future__ import annotations

from typing import Any, Optional, Sequence

from headgaze_v01.api.aoi import (
    AoiPhotoBackend,
    AoiScopeMode,
    PhotoReferenceAssetPayload,
    ReferenceSourceType,
)


class AoiLibraryFacade:
    """Mixin for ``HeadGazeEngine``: AOI library mutations and reads. Each method delegates to ``self.aoi_library_service`` without adding logic."""

    def get_aoi(self, project_id: str, aoi_id: str) -> Any:
        """Return one AOI definition from the project library."""
        return self.aoi_library_service.get_aoi(project_id, aoi_id)

    def create_aoi(
        self,
        project_id: str,
        name: str,
        description: str = "",
        color_hex: str = "#3B82F6",
        aoi_id: Optional[str] = None,
        semantic_label: Optional[str] = None,
    ) -> Any:
        """Create an AOI definition in the project library."""
        return self.aoi_library_service.create_aoi(
            project_id,
            name,
            description,
            color_hex,
            aoi_id=aoi_id,
            semantic_label=semantic_label,
        )

    def update_aoi(
        self,
        project_id: str,
        aoi_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color_hex: Optional[str] = None,
        parent_aoi_id: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Any:
        """Update the editable fields of an AOI definition."""
        return self.aoi_library_service.update_aoi(
            project_id,
            aoi_id,
            name=name,
            description=description,
            color_hex=color_hex,
            parent_aoi_id=parent_aoi_id,
            enabled=enabled,
        )

    def delete_aoi(self, project_id: str, aoi_id: str) -> None:
        """Delete an AOI definition and its library subfolder."""
        self.aoi_library_service.delete_aoi(project_id, aoi_id)

    def save_photo_aoi(
        self,
        *,
        project_id: str,
        operation_id: str,
        name: str,
        description: str,
        color_hex: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str,
        analysis_source_kind: str,
        backend: AoiPhotoBackend,
        canonical_reference_draft_id: str | None,
        photos: Sequence[PhotoReferenceAssetPayload],
    ) -> Any:
        """Persist one complete photo AOI and its reference set atomically."""
        return self.aoi_library_service.save_photo_aoi(
            project_id=project_id,
            operation_id=operation_id,
            name=name,
            description=description,
            color_hex=color_hex,
            scope_mode=scope_mode,
            recording_ids=recording_ids,
            canonical_recording_id=canonical_recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            backend=backend,
            canonical_reference_draft_id=canonical_reference_draft_id,
            photos=photos,
        )

    def add_aoi_reference(
        self,
        project_id: str,
        aoi_id: str,
        source_type: ReferenceSourceType,
        source_image_bytes: bytes,
        mask_rle: Optional[str] = None,
        metadata: Optional[dict] = None,
        asset_files: Optional[dict[str, bytes]] = None,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
        source_video_sha256: Optional[str] = None,
        transfer_run_id: Optional[str] = None,
        alignment_id: Optional[str] = None,
        event_projection_id: Optional[str] = None,
        video_identity_key: Optional[str] = None,
    ) -> Any:
        """Add a reference image (with optional companion assets) to an AOI."""
        return self.aoi_library_service.add_reference(
            project_id,
            aoi_id,
            source_type,
            source_image_bytes,
            mask_rle,
            metadata,
            asset_files,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            source_video_sha256=source_video_sha256,
            transfer_run_id=transfer_run_id,
            alignment_id=alignment_id,
            event_projection_id=event_projection_id,
            video_identity_key=video_identity_key,
        )

    def delete_aoi_reference(self, project_id: str, aoi_id: str, reference_id: str) -> None:
        """Delete one reference from an AOI."""
        self.aoi_library_service.delete_reference(project_id, aoi_id, reference_id)

    def create_aoi_variant(
        self,
        project_id: str,
        aoi_id: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str = "original_scene",
        analysis_source_kind: str = "original_scene",
    ) -> Any:
        """Create a scoped variant for an AOI."""
        return self.aoi_library_service.create_variant(
            project_id,
            aoi_id,
            scope_mode,
            recording_ids,
            canonical_recording_id,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
        )

    def update_aoi_variant_scope(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        scope_mode: AoiScopeMode,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
        analysis_source_kind: str | None = None,
        video_identity_key: str | None = None,
    ) -> Any:
        """Replace the scope of an existing AOI variant."""
        return self.aoi_library_service.update_variant_scope(
            project_id,
            aoi_id,
            variant_id,
            scope_mode,
            recording_ids,
            analysis_source_id=analysis_source_id,
            analysis_source_kind=analysis_source_kind,
            video_identity_key=video_identity_key,
        )

    def resolve_aoi_reference(
        self,
        project_id: str,
        aoi_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
        *,
        cross_source: bool = False,
        source_video_sha256: str | None = None,
        model_photo_as_none: bool = False,
    ) -> Any:
        """Resolve the reference that applies to one recording.

        ``model_photo_as_none`` is for display: a photo AOI driven by the
        trained project model has no frame reference and returns ``None``.
        """
        return self.aoi_library_service.resolve_reference(
            project_id,
            aoi_id,
            recording_id,
            analysis_source_id,
            cross_source=cross_source,
            source_video_sha256=source_video_sha256,
            model_photo_as_none=model_photo_as_none,
        )

    def set_aoi_canonical_reference(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        reference_id: str,
        analysis_source_id: str = "original_scene",
    ) -> Any:
        """Set the canonical reference of an AOI variant."""
        return self.aoi_library_service.set_canonical_reference(
            project_id,
            aoi_id,
            variant_id,
            reference_id,
            analysis_source_id=analysis_source_id,
        )

    def create_aoi_override(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        recording_id: str,
        reference_id: str,
        frame_idx: int,
        anchor_id: Optional[str] = None,
        analysis_source_id: str = "original_scene",
    ) -> Any:
        """Create a recording-level override for an AOI variant."""
        return self.aoi_library_service.create_override(
            project_id,
            aoi_id,
            variant_id,
            recording_id,
            reference_id,
            frame_idx,
            anchor_id=anchor_id,
            analysis_source_id=analysis_source_id,
        )

    def delete_aoi_override(
        self, project_id: str, aoi_id: str, variant_id: str, recording_id: str
    ) -> None:
        """Remove the recording-level override of an AOI variant."""
        self.aoi_library_service.delete_override(project_id, aoi_id, variant_id, recording_id)
