"""Per-recording AOI edits, overrides, anchors and canonical reference lookup."""

from __future__ import annotations

from typing import (
    Optional,
    Sequence,
)
import numpy as np


from headgaze_v01.api.errors import (
    ErrorCode,
    HeadGazeError,
)
from headgaze_v01.api.aoi import (
    AoiReferenceRole,
    AoiScopeMode,
    ReferenceSourceType,
)
from headgaze_v01.api import aoi_assets as reference_assets
from hmet_analyzer.application.dto.aoi import (
    AoiAnchorView,
    AoiCandidateView,
    AoiDefinitionView,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class AoiEditAnchorMixin:
    """Per-recording AOI edits, overrides, anchors and canonical reference lookup."""

    def save_aoi_edit(self, *, project_id: str, current_recording_id: str, edit_target: str,
                      aoi_id: Optional[str], variant_id: Optional[str], name: str,
                      description: str, color_hex: str, scope_mode: str,
                      recording_ids: Sequence[str], canonical_recording_id: str,
                      frame_idx: int, frame_time_us: int, image_rgb: np.ndarray,
                      candidate: Optional[AoiCandidateView],
                      semantic_label: Optional[str] = None,
                      analysis_source_id: str = "original_scene") -> AoiDefinitionView:
        try:
            source_id = str(analysis_source_id or "original_scene")
            source = self._resolve_analysis_source(
                project_id, current_recording_id, source_id
            )
            source_provenance = self._source_provenance(source)
            source_kind = source_provenance["analysis_source_kind"]
            source_sha = source_provenance["source_video_sha256"]
            transfer_run_id = source_provenance["transfer_run_id"]
            alignment_id = source_provenance["alignment_id"]
            event_projection_id = source_provenance["event_projection_id"]
            if candidate is None:
                if edit_target != "NEW_AOI":
                    raise ValueError(QCoreApplication.translate("AoiEditAnchorMixin", "A visual SAM mask is required when editing an existing AOI."))
                label = str(semantic_label or name).strip()
                if not label:
                    raise ValueError(QCoreApplication.translate("AoiEditAnchorMixin", "A semantic AOI name is required before saving."))
                created = self._engine.create_aoi(
                    project_id,
                    name.strip(),
                    description,
                    color_hex,
                    semantic_label=label,
                )
                return self.get_aoi(project_id, created.aoi_id)

            image_bytes = self._encode_png(image_rgb)
            reference_assets, mask_bbox = self._build_reference_assets(
                image_rgb,
                candidate.mask_rle,
                allow_legacy_full_frame=(
                    candidate.mask_width is None and candidate.mask_height is None
                ),
            )
            metadata = {
                "recording_id": current_recording_id,
                "frame_idx": frame_idx,
                "frame_time_us": frame_time_us,
                "frame_width": int(image_rgb.shape[1]),
                "frame_height": int(image_rgb.shape[0]),
                "prompt_points": [list(point) for point in candidate.points],
                "point_labels": list(candidate.point_labels),
                "reference_role": "OVERRIDE" if edit_target == "RECORDING_OVERRIDE" else "CANONICAL",
                "source": "SAM_REFINED",
                "model_name": candidate.model_name,
                "model_version": candidate.model_version,
                "checkpoint": candidate.checkpoint,
                "backend": candidate.backend,
                "is_fallback": candidate.is_fallback,
                "frame_generation": candidate.frame_generation,
                "mask_bbox": list(mask_bbox),
                "analysis_source_id": source_id,
                "analysis_source_kind": source_kind,
                "source_video_sha256": source_sha,
                "transfer_run_id": transfer_run_id,
                "alignment_id": alignment_id,
                "event_projection_id": event_projection_id,
            }
            if edit_target == "NEW_AOI":
                created = self._engine.create_aoi(project_id, name, description, color_hex)
                aoi_id = created.aoi_id
                group = self._engine.create_aoi_variant(
                    project_id,
                    aoi_id,
                    AoiScopeMode(scope_mode),
                    recording_ids,
                    canonical_recording_id,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                )
                reference = self._engine.add_aoi_reference(
                    project_id,
                    aoi_id,
                    ReferenceSourceType.VIDEO_FRAME,
                    image_bytes,
                    candidate.mask_rle,
                    metadata,
                    reference_assets,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    source_video_sha256=source_sha,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
                self._engine.set_aoi_canonical_reference(
                    project_id, aoi_id, group.variant_id, reference.reference_id,
                    analysis_source_id=source_id,
                )
            elif edit_target == "RECORDING_OVERRIDE":
                if not aoi_id or not variant_id:
                    raise ValueError(QCoreApplication.translate("AoiEditAnchorMixin", "An override requires an AOI and variant."))
                reference = self._engine.add_aoi_reference(
                    project_id,
                    aoi_id,
                    ReferenceSourceType.VIDEO_FRAME,
                    image_bytes,
                    candidate.mask_rle,
                    metadata,
                    reference_assets,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    source_video_sha256=source_sha,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
                self._engine.create_aoi_override(
                    project_id,
                    aoi_id,
                    variant_id,
                    current_recording_id,
                    reference.reference_id,
                    frame_idx,
                    analysis_source_id=source_id,
                )
            elif edit_target == "GROUP_REFERENCE":
                if not aoi_id or not variant_id:
                    raise ValueError(QCoreApplication.translate("AoiEditAnchorMixin", "A group-reference edit requires an AOI and variant."))
                reference = self._engine.add_aoi_reference(
                    project_id,
                    aoi_id,
                    ReferenceSourceType.VIDEO_FRAME,
                    image_bytes,
                    candidate.mask_rle,
                    metadata,
                    reference_assets,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    source_video_sha256=source_sha,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
                self._engine.set_aoi_canonical_reference(
                    project_id, aoi_id, variant_id, reference.reference_id,
                    analysis_source_id=source_id,
                )
            assert aoi_id is not None
            if candidate.mask_rle and not candidate.is_fallback:
                resolved = self._engine.resolve_aoi_reference(
                    project_id, aoi_id, current_recording_id, source_id
                )
                self._engine.set_aoi_anchor(
                    project_id=project_id,
                    recording_id=current_recording_id,
                    aoi_id=aoi_id,
                    frame_idx=frame_idx,
                    frame_time_us=frame_time_us,
                    mask_rle=candidate.mask_rle,
                    variant_id=(resolved.variant_id if resolved is not None else variant_id),
                    reference_id=reference.reference_id,
                    reference_role=(
                        AoiReferenceRole.OVERRIDE
                        if edit_target == "RECORDING_OVERRIDE"
                        else AoiReferenceRole.CANONICAL
                    ),
                    localization_method="MANUAL_SAM",
                    source_recording_id=current_recording_id,
                    source_frame_idx=frame_idx,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                    source_video_sha256=source_sha,
                    transfer_run_id=transfer_run_id,
                    alignment_id=alignment_id,
                    event_projection_id=event_projection_id,
                )
            return self.get_aoi(project_id, aoi_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_SAVE_FAILED") from err

    def delete_override(self, project_id: str, aoi_id: str, variant_id: str, recording_id: str) -> None:
        try:
            self._engine.delete_aoi_override(project_id, aoi_id, variant_id, recording_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def list_anchors(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: Optional[str] = None,
    ) -> list[AoiAnchorView]:
        try:
            source_id = (
                str(analysis_source_id or "original_scene")
                if analysis_source_id is not None
                else None
            )
            source = None
            if source_id is not None and source_id != "original_scene":
                source = self._resolve_analysis_source(
                    project_id, recording_id, source_id
                )
            anchors = self._engine.list_aoi_anchors(
                project_id, recording_id, source_id
            )
            if source is not None:
                expected = self._source_provenance(source)
                for anchor in anchors:
                    self._assert_source_provenance(
                        anchor,
                        expected,
                        label=QCoreApplication.translate("AoiEditAnchorMixin", "AOI anchor"),
                    )
            return [
                AoiAnchorView(
                    aoi_id=a.aoi_id,
                    recording_id=a.recording_id,
                    frame_idx=a.frame_idx,
                    mask_rle=a.mask_rle,
                    created_at_utc=a.created_at_utc,
                    anchor_id=a.anchor_id,
                    variant_id=a.variant_id,
                    reference_id=a.reference_id,
                    reference_role=(a.reference_role.value if a.reference_role else None),
                    localization_method=a.localization_method,
                    localization_score=a.localization_score,
                    source_recording_id=a.source_recording_id,
                    source_frame_idx=a.source_frame_idx,
                    analysis_source_id=getattr(a, "analysis_source_id", "original_scene"),
                    analysis_source_kind=getattr(a, "analysis_source_kind", "original_scene"),
                    source_video_sha256=getattr(a, "source_video_sha256", None),
                    transfer_run_id=getattr(a, "transfer_run_id", None),
                    alignment_id=getattr(a, "alignment_id", None),
                    event_projection_id=getattr(a, "event_projection_id", None),
                )
                for a in anchors
            ]
        except HeadGazeError as err:
            raise map_v01_error(err) from err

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
        try:
            source = self._resolve_analysis_source(
                project_id, recording_id, analysis_source_id
            )
            provenance = self._source_provenance(source)
            if source is not None:
                supplied = {
                    "source_video_sha256": source_video_sha256,
                    "transfer_run_id": transfer_run_id,
                    "alignment_id": alignment_id,
                    "event_projection_id": event_projection_id,
                }
                for field, value in supplied.items():
                    if value is not None and str(value) != str(provenance[field]):
                        raise HeadGazeError(
                            ErrorCode.INVALID_ARGUMENT,
                            QCoreApplication.translate("AoiEditAnchorMixin", "AOI anchor provenance field '{field}' does not match the selected source.").format(field=field),
                        )
            a = self._engine.set_aoi_anchor(
                project_id=project_id,
                recording_id=recording_id,
                aoi_id=aoi_id,
                frame_idx=frame_idx,
                frame_time_us=frame_time_us,
                mask_rle=mask_rle,
                variant_id=variant_id,
                reference_id=reference_id,
                reference_role=(
                    AoiReferenceRole(reference_role) if reference_role else None
                ),
                localization_method=localization_method,
                localization_score=localization_score,
                source_recording_id=source_recording_id,
                source_frame_idx=source_frame_idx,
                analysis_source_id=provenance["analysis_source_id"],
                analysis_source_kind=provenance["analysis_source_kind"],
                source_video_sha256=provenance["source_video_sha256"],
                transfer_run_id=provenance["transfer_run_id"],
                alignment_id=provenance["alignment_id"],
                event_projection_id=provenance["event_projection_id"],
            )
            return self._anchor_view(a)
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_ANCHOR_SAVE_FAILED") from err

    @staticmethod
    def _canonical_reference(aoi, analysis_source_id: str = "original_scene"):
        """Return the active immutable canonical reference and its provenance."""
        source_id = str(analysis_source_id or "original_scene")
        for variant in tuple(getattr(aoi, "variants", ())):
            if not variant.active or not variant.canonical_reference_id:
                continue
            if str(getattr(variant, "analysis_source_id", "original_scene") or "original_scene") != source_id:
                continue
            reference = next(
                (
                    item
                    for item in tuple(getattr(aoi, "references", ()))
                    if item.reference_id == variant.canonical_reference_id
                ),
                None,
            )
            if reference is None:
                continue
            reference_source_id = str(
                getattr(reference, "analysis_source_id", "original_scene")
                or "original_scene"
            )
            if reference_source_id != source_id:
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    QCoreApplication.translate("AoiEditAnchorMixin", "AOI reference '{reference_id}' belongs to '{reference_source_id}', not '{source_id}'.").format(reference_id=reference.reference_id, reference_source_id=reference_source_id, source_id=source_id),
                    recoverable=False,
                )
            metadata = dict(reference.metadata or {})
            source_recording_id = (
                variant.canonical_recording_id or metadata.get("recording_id")
            )
            source_frame_idx = metadata.get("frame_idx")
            if not isinstance(source_frame_idx, int) or isinstance(source_frame_idx, bool):
                source_frame_idx = None
            return variant, reference, source_recording_id, source_frame_idx
        raise HeadGazeError(
            ErrorCode.AOI_LOCALIZATION_FAILED,
            QCoreApplication.translate("AoiEditAnchorMixin", "AOI '{aoi_id}' has no active canonical reference to match.").format(aoi_id=aoi.aoi_id),
            recoverable=False,
        )
