"""View/DTO conversion helpers and analysis-source provenance checks."""

from __future__ import annotations

from pathlib import Path
from typing import (
    Mapping,
    Optional,
)


from headgaze_v01.api.contracts import ResolveAnalysisSourceRequest
from headgaze_v01.api.errors import (
    ErrorCode,
    HeadGazeError,
)
from headgaze_v01.api.aoi import PhotoAssetIntegrity
from hmet_analyzer.application.dto.aoi import (
    AoiAnchorView,
    AoiDefinitionView,
    AoiPhotoAssetView,
    AoiPhotoReferenceSetView,
    AoiSemanticBindingView,
    AoiRecordingOverrideView,
    AoiReferenceView,
    AoiVariantView,
)
from hmet_analyzer.application.errors import UserError
from PySide6.QtCore import QCoreApplication


class ViewConversionMixin:
    """View/DTO conversion helpers and analysis-source provenance checks."""

    @staticmethod
    def _map_value_error(error: ValueError, code: str) -> UserError:
        return UserError(
            code=code,
            title=QCoreApplication.translate("ViewConversionMixin", "AOI settings conflict") if code == "VARIANT_SCOPE_CONFLICT" else QCoreApplication.translate("ViewConversionMixin", "AOI operation failed"),
            message=str(error),
            retryable=False,
            technical_detail=type(error).__name__,
        )

    @staticmethod
    def _variant_view(
        variant, photo_health: Optional[Mapping[str, PhotoAssetIntegrity]] = None
    ) -> AoiVariantView:
        health = photo_health or {}
        photo_set = getattr(variant, "photo_reference_set", None)
        photo_set_health = PhotoAssetIntegrity("UNCHECKED")
        if photo_set is not None:
            members = [health.get(reference_id) for reference_id in photo_set.reference_ids]
            if any(member is None for member in members):
                photo_set_health = PhotoAssetIntegrity(
                    "DAMAGED", QCoreApplication.translate("ViewConversionMixin", "One or more photo-set references are missing from the AOI Library.")
                )
            elif members and all(member.status == "AVAILABLE" for member in members if member is not None):
                photo_set_health = PhotoAssetIntegrity("AVAILABLE")
            elif any(member is not None and member.status == "DAMAGED" for member in members):
                errors = [
                    f"{reference_id}: {member.error}"
                    for reference_id, member in zip(photo_set.reference_ids, members, strict=True)
                    if member is not None and member.status == "DAMAGED" and member.error
                ]
                photo_set_health = PhotoAssetIntegrity("DAMAGED", "; ".join(errors))
            else:
                photo_set_health = PhotoAssetIntegrity("UNCHECKED")
        return AoiVariantView(
            variant_id=variant.variant_id,
            scope_mode=variant.scope_mode.value,
            recording_ids=tuple(variant.recording_ids),
            canonical_recording_id=variant.canonical_recording_id,
            canonical_reference_id=variant.canonical_reference_id,
            active=variant.active,
            overrides=tuple(
                AoiRecordingOverrideView(
                    recording_id=item.recording_id,
                    reference_id=item.reference_id,
                    anchor_id=item.anchor_id,
                    frame_idx=item.frame_idx,
                    active=item.active,
                    parent_reference_id=item.parent_reference_id,
                    parent_revision=item.parent_revision,
                )
                for item in variant.overrides
            ),
            analysis_source_id=getattr(variant, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(variant, "analysis_source_kind", "original_scene"),
            video_identity_key=getattr(variant, "video_identity_key", None),
            photo_reference_set=(
                AoiPhotoReferenceSetView(
                    reference_set_id=photo_set.reference_set_id,
                    revision=photo_set.revision,
                    reference_ids=tuple(photo_set.reference_ids),
                    canonical_reference_id=photo_set.canonical_reference_id,
                    backend=photo_set.backend.value,
                    backend_revision=photo_set.backend_revision,
                    model_revision_id=photo_set.model_revision_id,
                    model_status=photo_set.model_status.value,
                    model_sha256=photo_set.model_sha256,
                    analysis_source_id=photo_set.analysis_source_id,
                    analysis_source_kind=photo_set.analysis_source_kind,
                    training_image_count=photo_set.training_image_count,
                    asset_status=photo_set_health.status,
                    asset_error=photo_set_health.error,
                )
                if photo_set is not None
                else None
            ),
            semantic_binding=(
                AoiSemanticBindingView(
                    binding_id=variant.semantic_binding.binding_id,
                    model_asset_id=variant.semantic_binding.model_asset_id,
                    model_revision=getattr(variant.semantic_binding, "model_revision", "main"),
                    canonical_semantic_key=getattr(variant.semantic_binding, "canonical_semantic_key", "vehicle"),
                    raw_class_names=tuple(getattr(variant.semantic_binding, "raw_class_names", ()) or getattr(variant.semantic_binding, "target_classes", ())),
                    status=getattr(variant.semantic_binding, "status", "READY"),
                    mapping_version=getattr(variant.semantic_binding, "mapping_version", "v1"),
                    provider_type=getattr(variant.semantic_binding, "provider_type", "pretrained_yolo"),
                    model_task=getattr(variant.semantic_binding, "model_task", "detect"),
                    minimum_confidence=getattr(variant.semantic_binding, "minimum_confidence", 0.25),
                    iou_threshold=getattr(variant.semantic_binding, "iou_threshold", 0.45),
                    top_k=getattr(variant.semantic_binding, "top_k", 3),
                    prompt_text=getattr(variant.semantic_binding, "prompt_text", None),
                    custom_model_ref=getattr(variant.semantic_binding, "custom_model_ref", None),
                    metadata=dict(getattr(variant.semantic_binding, "metadata", {}) or {}),
                )
                if getattr(variant, "semantic_binding", None) is not None
                else None
            ),
            resolved_strategy=(
                "PRETRAINED_YOLO"
                if getattr(variant, "semantic_binding", None) is not None
                else ("CUSTOM_YOLO_SEG" if photo_set is not None else "REFERENCE_V3")
            ),
        )

    def _aoi_view(self, aoi, project_dir: Path | None = None) -> AoiDefinitionView:
        photo_reference_ids = {
            reference_id
            for variant in aoi.variants
            if getattr(variant, "photo_reference_set", None) is not None
            for reference_id in variant.photo_reference_set.reference_ids
        }
        photo_health: dict[str, PhotoAssetIntegrity] = {}
        for reference in aoi.references:
            if getattr(reference, "photo_asset", None) is None and reference.reference_id not in photo_reference_ids:
                continue
            if project_dir is None:
                photo_health[reference.reference_id] = PhotoAssetIntegrity("UNCHECKED")
            elif getattr(reference, "photo_asset", None) is None:
                photo_health[reference.reference_id] = PhotoAssetIntegrity(
                    "DAMAGED", QCoreApplication.translate("ViewConversionMixin", "Photo asset provenance is missing.")
                )
            else:
                photo_health[reference.reference_id] = self._engine.validate_aoi_photo_reference(reference, project_dir)

        return AoiDefinitionView(
            aoi_id=aoi.aoi_id,
            name=aoi.name,
            description=aoi.description,
            color_hex=aoi.color_hex,
            semantic_label=aoi.semantic_label,
            references=tuple(
                AoiReferenceView(
                    reference_id=r.reference_id,
                    source_type=r.source_type.value,
                    image_rel_path=r.image_rel_path,
                    mask_rle=r.mask_rle,
                    created_at_utc=r.created_at_utc,
                    metadata=r.metadata,
                    analysis_source_id=getattr(r, "analysis_source_id", "original_scene"),
                    analysis_source_kind=getattr(r, "analysis_source_kind", "original_scene"),
                    source_video_sha256=getattr(r, "source_video_sha256", None),
                    transfer_run_id=getattr(r, "transfer_run_id", None),
                    alignment_id=getattr(r, "alignment_id", None),
                    event_projection_id=getattr(r, "event_projection_id", None),
                    video_identity_key=getattr(r, "video_identity_key", None),
                    derived_from_reference_id=getattr(r, "derived_from_reference_id", None),
                    reference_origin_source_id=getattr(r, "reference_origin_source_id", None),
                    reuse_reason=getattr(r, "reuse_reason", None),
                    photo_asset=(
                        AoiPhotoAssetView(
                            raw_source_sha256=r.photo_asset.raw_source_sha256,
                            normalized_source_sha256=r.photo_asset.normalized_source_sha256,
                            mask_sha256=r.photo_asset.mask_sha256,
                            object_sha256=r.photo_asset.object_sha256,
                            width_px=r.photo_asset.width_px,
                            height_px=r.photo_asset.height_px,
                            asset_status=photo_health.get(
                                r.reference_id, PhotoAssetIntegrity("UNCHECKED")
                            ).status,
                            asset_error=photo_health.get(
                                r.reference_id, PhotoAssetIntegrity("UNCHECKED")
                            ).error,
                        )
                        if getattr(r, "photo_asset", None) is not None
                        else None
                    ),
                )
                for r in aoi.references
            ),
            variants=(
                variant_views := tuple(self._variant_view(item, photo_health) for item in aoi.variants)
            ),
            created_at_utc=aoi.created_at_utc,
            updated_at_utc=aoi.updated_at_utc,
            enabled=getattr(aoi, "enabled", True),
            parent_aoi_id=getattr(aoi, "parent_aoi_id", None),
            resolved_strategy=(
                variant_views[0].resolved_strategy if variant_views else "REFERENCE_V3"
            ),
            semantic_binding=(
                variant_views[0].semantic_binding if variant_views else None
            ),
        )

    def _project_dir(self, project_id: str) -> Path | None:
        project_path = getattr(self._engine, "project_path", None)
        if project_path is None:
            return None
        try:
            return Path(project_path(project_id))
        except (OSError, TypeError, ValueError):
            return None

    @staticmethod
    def _anchor_view(anchor) -> AoiAnchorView:
        return AoiAnchorView(
            aoi_id=anchor.aoi_id,
            recording_id=anchor.recording_id,
            frame_idx=anchor.frame_idx,
            mask_rle=anchor.mask_rle,
            created_at_utc=anchor.created_at_utc,
            anchor_id=anchor.anchor_id,
            variant_id=anchor.variant_id,
            reference_id=anchor.reference_id,
            reference_role=(
                anchor.reference_role.value if anchor.reference_role else None
            ),
            localization_method=anchor.localization_method,
            localization_score=anchor.localization_score,
            source_recording_id=anchor.source_recording_id,
            source_frame_idx=anchor.source_frame_idx,
            analysis_source_id=getattr(anchor, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(anchor, "analysis_source_kind", "original_scene"),
            source_video_sha256=getattr(anchor, "source_video_sha256", None),
            transfer_run_id=getattr(anchor, "transfer_run_id", None),
            alignment_id=getattr(anchor, "alignment_id", None),
            event_projection_id=getattr(anchor, "event_projection_id", None),
            video_identity_key=getattr(anchor, "video_identity_key", None),
            derived_from_anchor_id=getattr(anchor, "derived_from_anchor_id", None),
            reference_origin_source_id=getattr(anchor, "reference_origin_source_id", None),
            reuse_reason=getattr(anchor, "reuse_reason", None),
        )

    def _resolve_analysis_source(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str,
    ):
        """Resolve a source for an AOI operation and fail closed when stale.

        AOI localization and anchor writes are allowed to read only the
        explicitly requested source.  In particular, an unavailable Sync
        bundle must not silently fall back to the original scene video.
        """
        source_id = str(analysis_source_id or "original_scene")
        if source_id == "original_scene":
            return None
        source = self._engine.resolve_analysis_source(
            ResolveAnalysisSourceRequest(
                project_id=project_id,
                recording_id=recording_id,
                source_id=source_id,
            )
        )
        if str(getattr(source, "kind", "")) != "synced_external" or not bool(
            getattr(source, "available", False)
        ):
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                QCoreApplication.translate("ViewConversionMixin", "Analysis source '{source_id}' is not READY for recording '{recording_id}'.").format(source_id=source_id, recording_id=recording_id),
                recoverable=True,
                suggested_action=QCoreApplication.translate("ViewConversionMixin", "Finish sync and publish an external source that passed validation first."),
            )
        return source

    @staticmethod
    def _source_provenance(source) -> dict[str, Optional[str]]:
        if source is None:
            return {
                "analysis_source_id": "original_scene",
                "analysis_source_kind": "original_scene",
                "source_video_sha256": None,
                "transfer_run_id": None,
                "alignment_id": None,
                "event_projection_id": None,
            }
        return {
            "analysis_source_id": str(getattr(source, "source_id", "") or ""),
            "analysis_source_kind": str(getattr(source, "kind", "") or ""),
            "source_video_sha256": str(getattr(source, "video_sha256", "") or "") or None,
            "transfer_run_id": str(getattr(source, "transfer_run_id", "") or "") or None,
            "alignment_id": str(getattr(source, "alignment_id", "") or "") or None,
            "event_projection_id": str(getattr(source, "event_projection_id", "") or "") or None,
        }

    @staticmethod
    def _assert_source_provenance(
        value,
        expected: Mapping[str, Optional[str]],
        *,
        label: str,
    ) -> None:
        """Reject an AOI object that is not pinned to a compatible external source.

        When an AOI reference or anchor is rebound across analysis sources using
        the same external video, its analysis_source_id matches the target source.
        Differences in historical transfer_run_id, alignment_id, or event_projection_id
        between revisions do not block visual reference reuse as long as the
        video identity key or analysis_source_id matches.
        """
        target_source_id = str(expected.get("analysis_source_id") or "").strip()
        actual_source_id = str(getattr(value, "analysis_source_id", None) or "").strip()
        if target_source_id and actual_source_id != target_source_id:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                QCoreApplication.translate("ViewConversionMixin", "{label} provenance field 'analysis_source_id' does not match the selected external source.").format(label=label),
                recoverable=True,
                suggested_action=QCoreApplication.translate("ViewConversionMixin", "Rebuild the AOI reference/anchor with the current sync source."),
            )
        target_kind = str(expected.get("analysis_source_kind") or "").strip()
        actual_kind = str(getattr(value, "analysis_source_kind", None) or "").strip()
        if target_kind and actual_kind != target_kind:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                QCoreApplication.translate("ViewConversionMixin", "{label} provenance field 'analysis_source_kind' does not match the selected external source.").format(label=label),
                recoverable=True,
                suggested_action=QCoreApplication.translate("ViewConversionMixin", "Rebuild the AOI reference/anchor with the current sync source."),
            )
        # If the object is derived / rebound from an origin source or has video_identity_key,
        # we do not fail on origin transfer/event/alignment differences.
        is_rebound = bool(
            getattr(value, "reference_origin_source_id", None)
            or getattr(value, "derived_from_reference_id", None)
            or getattr(value, "derived_from_anchor_id", None)
            or getattr(value, "reuse_reason", None)
        )
        if not is_rebound:
            for field in (
                "source_video_sha256",
                "transfer_run_id",
                "alignment_id",
                "event_projection_id",
            ):
                expected_value = str(expected.get(field) or "").strip()
                actual_value = str(getattr(value, field, None) or "").strip()
                if expected_value and actual_value and actual_value != expected_value:
                    # Allow relaxation if both share same video_identity_key
                    val_id_key = str(getattr(value, "video_identity_key", "") or "").strip()
                    exp_id_key = str(expected.get("video_identity_key") or "").strip()
                    if val_id_key and exp_id_key and val_id_key == exp_id_key:
                        continue
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        QCoreApplication.translate("ViewConversionMixin", "{label} provenance field '{field}' does not match the selected external source.").format(label=label, field=field),
                        recoverable=True,
                        suggested_action=QCoreApplication.translate("ViewConversionMixin", "Rebuild the AOI reference/anchor with the current sync source."),
                    )
