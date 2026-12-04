"""AOI library CRUD, references, recording choices, variants and reference resolution."""

from __future__ import annotations

from typing import (
    Optional,
    Sequence,
)


from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import (
    ErrorCode,
    HeadGazeError,
)
from headgaze_v01.api.aoi import (
    AoiScopeMode,
    ReferenceSourceType,
)
from hmet_analyzer.application.dto.aoi import (
    AoiDefinitionView,
    AoiResolvedReferenceView,
    AoiReferenceView,
    AoiVariantView,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class LibraryMixin:
    """AOI library CRUD, references, recording choices, variants and reference resolution."""

    def list_aois(self, project_id: str) -> list[AoiDefinitionView]:
        try:
            items = self._engine.list_aois(project_id)
            project_dir = self._project_dir(project_id)
            return [self._aoi_view(a, project_dir) for a in items]
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_aoi(self, project_id: str, aoi_id: str) -> AoiDefinitionView:
        try:
            a = self._engine.get_aoi(project_id, aoi_id)
            return self._aoi_view(a, self._project_dir(project_id))
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def create_aoi(
        self,
        project_id: str,
        name: str,
        description: str = "",
        color_hex: str = "#3B82F6",
        aoi_id: Optional[str] = None,
        semantic_label: Optional[str] = None,
    ) -> AoiDefinitionView:
        try:
            a = self._engine.create_aoi(
                project_id=project_id,
                name=name,
                description=description,
                color_hex=color_hex,
                aoi_id=aoi_id,
                semantic_label=semantic_label,
            )
            return self.get_aoi(project_id, a.aoi_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def update_aoi(
        self,
        project_id: str,
        aoi_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        color_hex: Optional[str] = None,
    ) -> AoiDefinitionView:
        try:
            a = self._engine.update_aoi(
                project_id=project_id,
                aoi_id=aoi_id,
                name=name,
                description=description,
                color_hex=color_hex,
            )
            return self.get_aoi(project_id, a.aoi_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def delete_aoi(self, project_id: str, aoi_id: str) -> None:
        try:
            self._engine.delete_aoi(project_id, aoi_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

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
        try:
            st = ReferenceSourceType(source_type)
            source_id = str(analysis_source_id or "original_scene")
            source_recording = str(
                source_recording_id
                or (metadata or {}).get("recording_id")
                or ""
            ).strip()
            resolved_source = None
            if source_id != "original_scene":
                if not source_recording:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        QCoreApplication.translate("LibraryMixin", "An external AOI reference requires source_recording_id (or metadata.recording_id)."),
                    )
                resolved_source = self._resolve_analysis_source(
                    project_id, source_recording, source_id
                )
            provenance = self._source_provenance(resolved_source)
            for field, supplied in (
                ("source_video_sha256", source_video_sha256),
                ("transfer_run_id", transfer_run_id),
                ("alignment_id", alignment_id),
                ("event_projection_id", event_projection_id),
            ):
                if supplied is not None and str(supplied) != str(provenance[field]):
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        QCoreApplication.translate("LibraryMixin", "AOI reference provenance field '{field}' does not match the selected source.").format(field=field),
                    )
            ref = self._engine.add_aoi_reference(
                project_id=project_id,
                aoi_id=aoi_id,
                source_type=st,
                source_image_bytes=source_image_bytes,
                mask_rle=mask_rle,
                metadata=metadata,
                analysis_source_id=provenance["analysis_source_id"],
                analysis_source_kind=provenance["analysis_source_kind"],
                source_video_sha256=provenance["source_video_sha256"],
                transfer_run_id=provenance["transfer_run_id"],
                alignment_id=provenance["alignment_id"],
                event_projection_id=provenance["event_projection_id"],
            )
            return AoiReferenceView(
                reference_id=ref.reference_id,
                source_type=ref.source_type.value,
                image_rel_path=ref.image_rel_path,
                mask_rle=ref.mask_rle,
                created_at_utc=ref.created_at_utc,
                metadata=ref.metadata,
                analysis_source_id=getattr(ref, "analysis_source_id", "original_scene"),
                analysis_source_kind=getattr(ref, "analysis_source_kind", "original_scene"),
                source_video_sha256=getattr(ref, "source_video_sha256", None),
                transfer_run_id=getattr(ref, "transfer_run_id", None),
                alignment_id=getattr(ref, "alignment_id", None),
                event_projection_id=getattr(ref, "event_projection_id", None),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def delete_reference(self, project_id: str, aoi_id: str, reference_id: str) -> None:
        try:
            self._engine.delete_aoi_reference(project_id, aoi_id, reference_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def list_recording_choices(self, project_id: str):
        return self._sync_preview.list_recording_choices(project_id)

    def resolve_analysis_source_identity_key(
        self, project_id: str, recording_id: str, source_id: str
    ) -> str | None:
        """Return the analysis source's video identity key, or None.

        Resolution errors propagate; the controller owns the fallback decision.
        """
        res = self._engine.resolve_analysis_source(
            ResolveAnalysisSourceRequest(
                project_id=project_id,
                recording_id=recording_id,
                source_id=source_id,
            )
        )
        if res and getattr(res.source, "video_identity_key", None):
            return str(res.source.video_identity_key)
        return None

    def get_scene_video(self, project_id: str, recording_id: str):
        return self._sync_preview.get_scene_video(project_id, recording_id)

    def create_variant(
        self,
        project_id: str,
        aoi_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        canonical_recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> AoiVariantView:
        try:
            source_id = str(analysis_source_id or "original_scene")
            resolved_source = self._resolve_analysis_source(
                project_id, canonical_recording_id, source_id
            )
            source_kind = (
                str(getattr(resolved_source, "kind", "synced_external") or "synced_external")
                if resolved_source is not None
                else "original_scene"
            )
            variant = self._engine.create_aoi_variant(
                project_id,
                aoi_id,
                AoiScopeMode(scope_mode),
                recording_ids,
                canonical_recording_id,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
            )
            return self._variant_view(variant)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "VARIANT_SCOPE_CONFLICT") from err

    def update_variant_scope(
        self,
        project_id: str,
        aoi_id: str,
        variant_id: str,
        scope_mode: str,
        recording_ids: Sequence[str],
        analysis_source_id: str | None = None,
    ) -> AoiVariantView:
        try:
            source_id = None if analysis_source_id is None else str(analysis_source_id or "original_scene")
            source_kind = None
            if source_id is not None:
                definition = self._engine.get_aoi(project_id, aoi_id)
                variant = next(
                    item
                    for item in tuple(getattr(definition, "variants", ()) or ())
                    if str(getattr(item, "variant_id", "")) == str(variant_id)
                )
                source_recording_id = str(
                    getattr(variant, "canonical_recording_id", "")
                    or next(iter(tuple(getattr(variant, "recording_ids", ()) or ())), "")
                    or ""
                )
                if source_id != "original_scene":
                    resolved_source = self._resolve_analysis_source(
                        project_id,
                        source_recording_id,
                        source_id,
                    )
                    source_kind = str(
                        getattr(resolved_source, "kind", "synced_external")
                        or "synced_external"
                    )
                else:
                    source_kind = "original_scene"
            variant = self._engine.update_aoi_variant_scope(
                project_id,
                aoi_id,
                variant_id,
                AoiScopeMode(scope_mode),
                recording_ids,
                analysis_source_id=source_id,
                analysis_source_kind=source_kind,
                video_identity_key=(
                    getattr(resolved_source, "video_identity_key", None)
                    if source_id != "original_scene"
                    else None
                ),
            )
            return self._variant_view(variant)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "VARIANT_SCOPE_CONFLICT") from err

    def resolve_reference(
        self,
        project_id: str,
        aoi_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> Optional[AoiResolvedReferenceView]:
        try:
            source_id = str(analysis_source_id or "original_scene")
            # A photo AOI recognised by the trained project model has no
            # frame reference to show; that is "none", not an error.
            resolved = self._engine.resolve_aoi_reference(
                project_id, aoi_id, recording_id, source_id,
                model_photo_as_none=True,
            )
            if resolved is None:
                return None
            if source_id != "original_scene":
                source_recording_id = str(
                    getattr(resolved, "source_recording_id", "") or recording_id
                )
                source = self._resolve_analysis_source(
                    project_id, source_recording_id, source_id
                )
                self._assert_source_provenance(
                    resolved,
                    self._source_provenance(source),
                    label=QCoreApplication.translate("LibraryMixin", "AOI reference"),
                )
            return AoiResolvedReferenceView(
                aoi_id=resolved.aoi_id,
                variant_id=resolved.variant_id,
                reference_type=str(resolved.reference_type),
                source_recording_id=resolved.source_recording_id,
                reference_id=resolved.reference_id,
                anchor_id=resolved.anchor_id,
                frame_idx=resolved.frame_idx,
                revision_id=resolved.revision_id,
                analysis_source_id=getattr(resolved, "analysis_source_id", analysis_source_id),
                analysis_source_kind=getattr(resolved, "analysis_source_kind", "original_scene"),
                source_video_sha256=getattr(resolved, "source_video_sha256", None),
                transfer_run_id=getattr(resolved, "transfer_run_id", None),
                alignment_id=getattr(resolved, "alignment_id", None),
                event_projection_id=getattr(resolved, "event_projection_id", None),
                video_identity_key=getattr(resolved, "video_identity_key", None),
                derived_from_reference_id=getattr(resolved, "derived_from_reference_id", None),
                reference_origin_source_id=getattr(resolved, "reference_origin_source_id", None),
                reuse_reason=getattr(resolved, "reuse_reason", None),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "REFERENCE_RESOLUTION_FAILED") from err
