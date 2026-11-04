"""V01 Adapter implementation for AOIPort."""

from __future__ import annotations

import logging
import hashlib
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence
import numpy as np

from headgaze_v01.api.engine import HeadGazeEngine
from headgaze_v01.api.contracts import (
    ListEventRunsRequest,
    StartDetectionRequest,
    ResolveAnalysisSourceRequest,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.localization_service import (
    AoiLocalizationConfig,
    AoiLocalizationResult,
)
from headgaze_v01.application.aoi.models import (
    AoiPhotoBackend,
    AoiReferenceRole,
    AoiScopeMode,
    MaskSource,
    ReferenceSourceType,
)
from headgaze_v01.application.aoi.rle import decode_mask
from headgaze_v01.application.aoi.library_service import PhotoReferenceAssetPayload
from headgaze_v01.application.aoi.photo_asset_validation import (
    PhotoAssetIntegrity,
    validate_photo_reference_assets,
)
from hmet_analyzer.application import aoi_reference_assets as reference_assets
from hmet_analyzer.application.aoi_photo_service import decode_photo_file
from headgaze_v01.application.aoi.trackers.cutie_runtime_options import CutieRuntimeOptions
from headgaze_v01.application.recording_resource_service import (
    NATIVE_EVENTS_RESOURCE_ID,
)
from headgaze_v01.events.vendor import VENDOR_EVENT_CONVERTER_VERSION
from hmet_analyzer.application.dto.aoi import (
    AoiAnchorView,
    AoiCandidateView,
    AoiCompositeFixationView,
    AoiCompositePreflightView,
    AoiCompositeRunView,
    AoiDefinitionView,
    AoiPhotoAssetView,
    AoiPhotoReferenceSetView,
    AoiPhotoSaveRequest,
    AoiSemanticBindingView,
    AoiSemanticSaveRequest,
    AoiMappingReadinessView,
    AoiWeightedMappingV3PreflightView,
    AoiLocalizationBatchView,
    AoiLocalizationCandidateView,
    AoiLocalizationResultView,
    AoiMaskRevisionView,
    AoiRecordingOverrideView,
    AoiResolvedReferenceView,
    AoiReferenceView,
    AoiReviewView,
    AoiSegmentedMaskView,
    AoiVariantView,
    MaskSourceView,
    PretrainedYoloModelView,
    RecordingAoiStatusView,
    TrackingRunView,
    TrackerCapabilityView,
    TrackingPreflightView,
    TrackingReadinessView,
)
from hmet_analyzer.application.dto.common import CapabilityState
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.aoi_port import AOIPort
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import (
    to_v01_cancellation_token,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from hmet_analyzer.infrastructure.v01.sync_preview_adapter import V01SyncPreviewAdapter

logger = logging.getLogger(__name__)



class V01AOIAdapter(AOIPort):
    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine
        self._sync_preview = V01SyncPreviewAdapter(engine)

    @property
    def capability(self) -> CapabilityState:
        return CapabilityState.REAL

    @staticmethod
    def _map_value_error(error: ValueError, code: str) -> UserError:
        return UserError(
            code=code,
            title="AOI 设置冲突" if code == "VARIANT_SCOPE_CONFLICT" else "AOI 操作失败",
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
                    "DAMAGED", "One or more photo-set references are missing from the AOI Library."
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

    @classmethod
    def _aoi_view(cls, aoi, project_dir: Path | None = None) -> AoiDefinitionView:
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
                    "DAMAGED", "Photo asset provenance is missing."
                )
            else:
                photo_health[reference.reference_id] = validate_photo_reference_assets(reference, project_dir)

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
                variant_views := tuple(cls._variant_view(item, photo_health) for item in aoi.variants)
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
        store = getattr(self._engine, "store", None)
        if store is None:
            return None
        try:
            return Path(store.project_path(project_id))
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
        source = self._engine.analysis_source_service.resolve_source(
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
                f"Analysis source '{source_id}' is not READY for recording '{recording_id}'.",
                recoverable=True,
                suggested_action="请先完成同步并发布通过校验的 external source。",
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
                f"{label} provenance field 'analysis_source_id' does not match the selected external source.",
                recoverable=True,
                suggested_action="请重新使用当前 Sync source 建立 AOI reference/anchor。",
            )
        target_kind = str(expected.get("analysis_source_kind") or "").strip()
        actual_kind = str(getattr(value, "analysis_source_kind", None) or "").strip()
        if target_kind and actual_kind != target_kind:
            raise HeadGazeError(
                ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                f"{label} provenance field 'analysis_source_kind' does not match the selected external source.",
                recoverable=True,
                suggested_action="请重新使用当前 Sync source 建立 AOI reference/anchor。",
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
                        f"{label} provenance field '{field}' does not match the selected external source.",
                        recoverable=True,
                        suggested_action="请重新使用当前 Sync source 建立 AOI reference/anchor。",
                    )

    def list_aois(self, project_id: str) -> list[AoiDefinitionView]:
        try:
            items = self._engine.aoi_library_service.list_aois(project_id)
            project_dir = self._project_dir(project_id)
            return [self._aoi_view(a, project_dir) for a in items]
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def get_aoi(self, project_id: str, aoi_id: str) -> AoiDefinitionView:
        try:
            a = self._engine.aoi_library_service.get_aoi(project_id, aoi_id)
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
            a = self._engine.aoi_library_service.create_aoi(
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
            a = self._engine.aoi_library_service.update_aoi(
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
            self._engine.aoi_library_service.delete_aoi(project_id, aoi_id)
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
                        "An external AOI reference requires source_recording_id (or metadata.recording_id).",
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
                        f"AOI reference provenance field '{field}' does not match the selected source.",
                    )
            ref = self._engine.aoi_library_service.add_reference(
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

    def save_photo_aoi(self, request: AoiPhotoSaveRequest) -> AoiDefinitionView:
        """Validate confirmed photo drafts and commit them as one Library write."""
        try:
            try:
                scope_mode = AoiScopeMode(request.scope_mode)
                match_mode = str(request.matching_mode).upper()
                if match_mode == "EXISTING_REFERENCE":
                    backend = AoiPhotoBackend.REFERENCE_V3
                elif match_mode == "YOLO_MODEL":
                    backend = AoiPhotoBackend.CUSTOM_YOLO_SEG
                else:
                    raise ValueError(f"Unsupported photo matching mode '{request.matching_mode}'.")
            except ValueError as error:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
            if backend is AoiPhotoBackend.CUSTOM_YOLO_SEG and len(request.photos) < 2:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Custom YOLO photo training requires at least two confirmed photos.",
                )

            source = self._resolve_analysis_source(
                request.project_id,
                request.canonical_recording_id,
                request.analysis_source_id,
            )
            provenance = self._source_provenance(source)
            photo_payloads: list[PhotoReferenceAssetPayload] = []
            for photo in request.photos:
                source_path = Path(photo.source_path)
                if not source_path.is_file():
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_FOUND,
                        f"Source photo '{source_path.name}' no longer exists.",
                        recoverable=True,
                    )
                try:
                    before_stat = source_path.stat()
                    before_signature = (
                        before_stat.st_size,
                        before_stat.st_mtime_ns,
                        before_stat.st_ctime_ns,
                        getattr(before_stat, "st_ino", 0),
                    )
                except OSError as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"Source photo '{source_path.name}' could not be inspected: {error}.",
                        recoverable=True,
                    ) from error
                digest = hashlib.sha256()
                try:
                    with source_path.open("rb") as source_file:
                        for block in iter(lambda: source_file.read(1024 * 1024), b""):
                            digest.update(block)
                    decoded_rgb = decode_photo_file(str(source_path))
                    after_digest = hashlib.sha256()
                    with source_path.open("rb") as source_file:
                        for block in iter(lambda: source_file.read(1024 * 1024), b""):
                            after_digest.update(block)
                    after_stat = source_path.stat()
                except OSError as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"Source photo '{source_path.name}' could not be read: {error}.",
                        recoverable=True,
                    ) from error
                except ValueError as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        f"Source photo '{source_path.name}' could not be decoded again: {error}.",
                        recoverable=True,
                    ) from error
                after_signature = (
                    after_stat.st_size,
                    after_stat.st_mtime_ns,
                    after_stat.st_ctime_ns,
                    getattr(after_stat, "st_ino", 0),
                )
                digest_hex = digest.hexdigest()
                if (
                    before_signature != after_signature
                    or digest_hex != after_digest.hexdigest()
                    or digest_hex != str(photo.raw_source_sha256).lower()
                ):
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        f"Source photo '{source_path.name}' changed since it was decoded; reopen it before saving.",
                        recoverable=True,
                    )
                image_rgb = np.asarray(photo.image_rgb)
                if image_rgb.dtype != np.uint8 or image_rgb.ndim != 3 or image_rgb.shape[2] != 3:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Confirmed photo '{source_path.name}' must be an 8-bit RGB image.",
                    )
                if not np.array_equal(decoded_rgb, image_rgb):
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        f"Confirmed pixels for '{source_path.name}' do not match the current EXIF-normalized source image.",
                        recoverable=True,
                        suggested_action="Reopen the source photo and confirm its mask again before saving.",
                    )
                height_px, width_px = image_rgb.shape[:2]
                try:
                    source_png = reference_assets.encode_png_rgb(image_rgb)
                    assets, _bbox = reference_assets.build_reference_assets(
                        image_rgb,
                        photo.mask_rle,
                        allow_legacy_full_frame=False,
                    )
                except (TypeError, ValueError) as error:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Confirmed photo '{source_path.name}' has invalid reference assets: {error}.",
                    ) from error
                photo_payloads.append(
                    PhotoReferenceAssetPayload(
                        reference_draft_id=str(photo.reference_draft_id),
                        source_image_bytes=source_png,
                        mask_rle=str(photo.mask_rle),
                        asset_files=assets,
                        raw_source_sha256=digest_hex,
                        width_px=int(width_px),
                        height_px=int(height_px),
                        original_file_name=(photo.original_file_name or source_path.name),
                    )
                )

            aoi = self._engine.aoi_library_service.save_photo_aoi(
                project_id=request.project_id,
                operation_id=request.operation_id,
                name=request.name,
                description=request.description,
                color_hex=request.color_hex,
                scope_mode=scope_mode,
                recording_ids=request.recording_ids,
                canonical_recording_id=request.canonical_recording_id,
                analysis_source_id=str(provenance["analysis_source_id"] or "original_scene"),
                analysis_source_kind=str(provenance["analysis_source_kind"] or "original_scene"),
                backend=backend,
                canonical_reference_draft_id=request.canonical_reference_draft_id,
                photos=photo_payloads,
            )
            return self._aoi_view(aoi, self._project_dir(request.project_id))
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def save_semantic_aoi(self, request: AoiSemanticSaveRequest) -> AoiDefinitionView:
        try:
            aoi = self._engine.save_semantic_aoi(
                project_id=request.project_id,
                name=request.name,
                target_classes=request.target_classes,
                color_hex=request.color_hex,
                aoi_id=request.aoi_id,
                description=request.description,
                parent_aoi_id=request.parent_aoi_id,
                enabled=request.enabled,
                model_asset_id=request.model_asset_id,
                minimum_confidence=request.minimum_confidence,
                top_k=request.top_k,
                iou_threshold=request.iou_threshold,
                prompt_text=request.prompt_text,
                custom_model_ref=request.custom_model_ref,
                metadata=request.metadata,
                scope_mode=request.scope_mode,
                recording_ids=request.recording_ids,
                analysis_source_id=request.analysis_source_id,
                analysis_source_kind=request.analysis_source_kind,
            )
            return self._aoi_view(aoi, self._project_dir(request.project_id))
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "INVALID_SEMANTIC_AOI") from err

    def list_pretrained_yolo_models(self) -> list[PretrainedYoloModelView]:
        raw_models = self._engine.list_pretrained_yolo_models()
        return [
            PretrainedYoloModelView(
                model_asset_id=m["model_asset_id"],
                display_name=m["display_name"],
                architecture=m["architecture"],
                dataset=m["dataset"],
                task=m["task"],
                classes=tuple(m["classes"]),
                is_available=bool(m["is_available"]),
                local_path=m.get("local_path"),
                description=m.get("description", ""),
            )
            for m in raw_models
        ]

    def delete_reference(self, project_id: str, aoi_id: str, reference_id: str) -> None:
        try:
            self._engine.aoi_library_service.delete_reference(project_id, aoi_id, reference_id)
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    def list_recording_choices(self, project_id: str):
        return self._sync_preview.list_recording_choices(project_id)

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
            variant = self._engine.aoi_library_service.create_variant(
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
                definition = self._engine.aoi_library_service.get_aoi(project_id, aoi_id)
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
            variant = self._engine.aoi_library_service.update_variant_scope(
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
            resolved = self._engine.aoi_library_service.resolve_reference(
                project_id, aoi_id, recording_id, source_id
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
                    label="AOI reference",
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
            for capability in self._engine.aoi_tracker_registry.list_capabilities()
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
            result = self._engine.aoi_tracking_preflight_service.inspect(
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

    def segment_image(
        self,
        image_rgb: np.ndarray,
        points: Optional[Sequence[tuple[float, float]]] = None,
        point_labels: Optional[Sequence[int]] = None,
        bbox: Optional[tuple[float, float, float, float]] = None,
    ) -> str:
        try:
            return self._engine.aoi_initialization_service.segment_image(
                image_rgb=image_rgb,
                points=points,
                point_labels=point_labels,
                bbox=bbox,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "SEGMENTATION_FAILED") from err

    def segment_frame(
        self,
        image_rgb: np.ndarray,
        points: Sequence[tuple[float, float]],
        point_labels: Sequence[int],
    ) -> AoiSegmentedMaskView:
        try:
            mask_rle = self._engine.aoi_initialization_service.segment_image(
                image_rgb=image_rgb,
                points=points,
                point_labels=point_labels,
            )
            mask = decode_mask(mask_rle)
            sam_runtime = self._engine.aoi_initialization_service.sam_adapter
            return AoiSegmentedMaskView(
                mask_rle=mask_rle,
                mask_width=int(mask.shape[1]) if mask.ndim == 2 else 0,
                mask_height=int(mask.shape[0]) if mask.ndim == 2 else 0,
                area=mask_area(mask),
                bbox=mask_to_bbox(mask) if mask.size else None,
                centroid=mask_to_centroid(mask) if mask.size else None,
                model_name="SAM2",
                model_version="SAM2.1-Hiera-Tiny",
                checkpoint=str(getattr(sam_runtime, "checkpoint_path", "configured")),
                backend=str(getattr(sam_runtime, "backend_name", "SAM2")),
                is_fallback=False,
                frame_idx=None,
                generation=None,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "SEGMENTATION_FAILED") from err

    def preload_sam_model(
        self, cancellation: Optional[CancellationPort] = None
    ) -> dict:
        """Build the SAM2 predictor once so the first click skips the load."""
        service = self._engine.aoi_initialization_service
        try:
            service.ensure_model_loaded(cancellation)
            return service.sam_model_state
        except HeadGazeError as err:
            raise map_v01_error(err) from err

    @classmethod
    def _encode_png(cls, image_rgb: np.ndarray) -> bytes:
        """Encode an RGB uint8 frame as a dependency-free PNG."""
        return reference_assets.encode_png_rgb(image_rgb)

    @classmethod
    def _build_reference_assets(
        cls,
        image_rgb: np.ndarray,
        mask_rle: Optional[str],
        allow_legacy_full_frame: bool = False,
    ) -> tuple[dict[str, bytes], tuple[int, int, int, int]]:
        """Build the source companion assets persisted with an AOI reference."""
        return reference_assets.build_reference_assets(
            image_rgb, mask_rle, allow_legacy_full_frame=allow_legacy_full_frame
        )

    def save_aoi_edit(self, *, project_id: str, current_recording_id: str, edit_target: str,
                      aoi_id: Optional[str], variant_id: Optional[str], name: str,
                      description: str, color_hex: str, scope_mode: str,
                      recording_ids: Sequence[str], canonical_recording_id: str,
                      frame_idx: int, frame_time_us: int, image_rgb: np.ndarray,
                      candidate: Optional[AoiCandidateView],
                      semantic_label: Optional[str] = None,
                      analysis_source_id: str = "original_scene") -> AoiDefinitionView:
        try:
            library = self._engine.aoi_library_service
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
                    raise ValueError("A visual SAM mask is required when editing an existing AOI.")
                label = str(semantic_label or name).strip()
                if not label:
                    raise ValueError("A semantic AOI name is required before saving.")
                created = library.create_aoi(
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
                created = library.create_aoi(project_id, name, description, color_hex)
                aoi_id = created.aoi_id
                group = library.create_variant(
                    project_id,
                    aoi_id,
                    AoiScopeMode(scope_mode),
                    recording_ids,
                    canonical_recording_id,
                    analysis_source_id=source_id,
                    analysis_source_kind=source_kind,
                )
                reference = library.add_reference(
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
                library.set_canonical_reference(
                    project_id, aoi_id, group.variant_id, reference.reference_id,
                    analysis_source_id=source_id,
                )
            elif edit_target == "RECORDING_OVERRIDE":
                if not aoi_id or not variant_id:
                    raise ValueError("An override requires an AOI and variant.")
                reference = library.add_reference(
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
                library.create_override(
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
                    raise ValueError("A group-reference edit requires an AOI and variant.")
                reference = library.add_reference(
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
                library.set_canonical_reference(
                    project_id, aoi_id, variant_id, reference.reference_id,
                    analysis_source_id=source_id,
                )
            assert aoi_id is not None
            if candidate.mask_rle and not candidate.is_fallback:
                resolved = library.resolve_reference(
                    project_id, aoi_id, current_recording_id, source_id
                )
                self._engine.aoi_initialization_service.set_anchor(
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
            self._engine.aoi_library_service.delete_override(project_id, aoi_id, variant_id, recording_id)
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
            anchors = self._engine.aoi_initialization_service.list_anchors(
                project_id, recording_id, source_id
            )
            if source is not None:
                expected = self._source_provenance(source)
                for anchor in anchors:
                    self._assert_source_provenance(
                        anchor,
                        expected,
                        label="AOI anchor",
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
                            f"AOI anchor provenance field '{field}' does not match the selected source.",
                        )
            a = self._engine.aoi_initialization_service.set_anchor(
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
    def _localization_reference_path(project_path: Path, reference) -> Path:
        metadata = dict(getattr(reference, "metadata", {}) or {})
        candidates: list[Path] = []
        for key in ("source_image_rel_path",):
            value = metadata.get(key)
            if value:
                candidates.append(project_path / str(value))
        image_rel_path = str(getattr(reference, "image_rel_path", ""))
        if image_rel_path:
            candidates.append(project_path / "derived" / "aoi_library" / image_rel_path)
            candidates.append(project_path / image_rel_path)
        project_resolved = project_path.resolve()
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                resolved.relative_to(project_resolved)
            except ValueError:
                continue
            if resolved.is_file():
                return resolved
        raise HeadGazeError(
            ErrorCode.AOI_LOCALIZATION_FAILED,
            f"AOI reference image is missing for reference '{reference.reference_id}'.",
            recoverable=False,
        )

    @classmethod
    def _read_localization_reference_image(cls, project_path: Path, reference) -> np.ndarray:
        try:
            import cv2
        except Exception as error:
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
                f"OpenCV is required to read AOI reference images: {error}",
                recoverable=True,
            ) from error
        image_path = cls._localization_reference_path(project_path, reference)
        image_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
        if image_bgr is None:
            raise HeadGazeError(
                ErrorCode.AOI_LOCALIZATION_FAILED,
                f"Could not decode AOI reference image: {image_path}",
                recoverable=True,
            )
        return cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)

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
                    f"AOI reference '{reference.reference_id}' belongs to '{reference_source_id}', not '{source_id}'.",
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
            f"AOI '{aoi.aoi_id}' has no active canonical reference to match.",
            recoverable=False,
        )

    def _localization_result_view(self, result: AoiLocalizationResult) -> AoiLocalizationResultView:
        candidate = result.candidate
        candidate_view = (
            AoiLocalizationCandidateView(
                frame_idx=candidate.frame_idx,
                bbox=candidate.bbox,
                appearance_score=candidate.appearance_score,
                shape_score=candidate.shape_score,
                final_score=candidate.final_score,
                mask_rle=candidate.mask_rle,
                mask_area=candidate.mask_area,
            )
            if candidate is not None
            else None
        )
        return AoiLocalizationResultView(
            recording_id=result.recording_id,
            aoi_id=result.aoi_id,
            status=result.status,
            message=result.message,
            source_recording_id=result.source_recording_id,
            source_frame_idx=result.source_frame_idx,
            analysis_source_id=getattr(result, "analysis_source_id", "original_scene"),
            analysis_source_kind=getattr(result, "analysis_source_kind", "original_scene"),
            source_video_sha256=getattr(result, "source_video_sha256", None),
            transfer_run_id=getattr(result, "transfer_run_id", None),
            alignment_id=getattr(result, "alignment_id", None),
            event_projection_id=getattr(result, "event_projection_id", None),
            candidate=candidate_view,
            anchor=(self._anchor_view(result.anchor) if result.anchor is not None else None),
            error_code=result.error_code,
        )

    def localize_aoi_recordings(
        self,
        project_id: str,
        aoi_id: str,
        recording_ids: Sequence[str],
        config: Optional[object] = None,
        progress: Optional[Callable[[int, int, str], None]] = None,
        cancellation=None,
        analysis_source_id: str = "original_scene",
    ) -> AoiLocalizationBatchView:
        """Localize one AOI independently in each requested recording."""
        try:
            settings = AoiLocalizationConfig.from_value(config)
            source_id = str(analysis_source_id or "original_scene")
            aoi = self._engine.aoi_library_service.get_aoi(project_id, aoi_id)
            variant, reference, source_recording_id, source_frame_idx = self._canonical_reference(
                aoi, source_id
            )
            target_ids = tuple(dict.fromkeys(str(item) for item in recording_ids if str(item)))
            if source_id != "original_scene" and not target_ids:
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    "At least one target recording is required for external-source localization.",
                    recoverable=False,
                )

            # A canonical reference is itself source-scoped.  Resolve its
            # source recording first so a reference captured from a different
            # Sync run cannot seed this run by matching only on reference_id.
            canonical_source = None
            if source_id != "original_scene":
                if not source_recording_id:
                    raise HeadGazeError(
                        ErrorCode.AOI_LOCALIZATION_FAILED,
                        f"External AOI reference '{reference.reference_id}' has no source recording.",
                        recoverable=False,
                    )
                canonical_source = self._resolve_analysis_source(
                    project_id, source_recording_id, source_id
                )
                canonical_provenance = self._source_provenance(canonical_source)
                for field in (
                    "analysis_source_id",
                    "analysis_source_kind",
                    "source_video_sha256",
                    "transfer_run_id",
                    "alignment_id",
                    "event_projection_id",
                ):
                    expected = canonical_provenance[field]
                    actual = getattr(reference, field, None)
                    if not expected or str(actual or "") != str(expected):
                        raise HeadGazeError(
                            ErrorCode.AOI_LOCALIZATION_FAILED,
                            f"External AOI reference '{reference.reference_id}' is not pinned to the selected source ({field}).",
                            recoverable=False,
                        )
            if not reference.mask_rle:
                raise HeadGazeError(
                    ErrorCode.AOI_LOCALIZATION_FAILED,
                    f"Canonical reference for AOI '{aoi_id}' has no mask; save a real SAM mask first.",
                    recoverable=False,
                )
            reference_image = self._read_localization_reference_image(
                self._engine.store.project_path(project_id),
                reference,
            )
            reference_mask = decode_mask(reference.mask_rle)
            results: list[AoiLocalizationResult] = []
            total = len(target_ids)
            for index, recording_id in enumerate(target_ids, start=1):
                if cancellation is not None and cancellation.is_cancel_requested():
                    results.append(
                        AoiLocalizationResult(
                            recording_id=recording_id,
                            aoi_id=aoi_id,
                            status="CANCELLED",
                            message="AOI localization was cancelled.",
                            source_recording_id=source_recording_id,
                            source_frame_idx=source_frame_idx,
                            analysis_source_id=source_id,
                            analysis_source_kind=(
                                "synced_external" if source_id != "original_scene" else "original_scene"
                            ),
                            error_code=ErrorCode.JOB_CANCELLED.value,
                        )
                    )
                    break
                if progress is not None:
                    progress(index - 1, total, f"Matching AOI {aoi_id} in recording {recording_id}…")
                try:
                    target_source = self._resolve_analysis_source(
                        project_id, recording_id, source_id
                    )
                    if target_source is None:
                        video_path = self._engine.aoi_frame_index_service.locate_scene_video(
                            project_id, recording_id
                        )
                        frame_count = self._engine.aoi_frame_index_service.get_frame_count(
                            project_id, recording_id
                        )
                        target_provenance = self._source_provenance(None)
                    else:
                        video_path_value = str(getattr(target_source, "video_path", "") or "")
                        if not video_path_value:
                            raise HeadGazeError(
                                ErrorCode.AOI_LOCALIZATION_FAILED,
                                f"External source '{source_id}' has no video descriptor for recording '{recording_id}'.",
                                recoverable=False,
                            )
                        video_path = Path(video_path_value)
                        frame_count = int(getattr(target_source, "total_frames", 0) or 0)
                        if frame_count <= 0:
                            raise HeadGazeError(
                                ErrorCode.AOI_LOCALIZATION_FAILED,
                                f"External source '{source_id}' has no valid frame count for recording '{recording_id}'.",
                                recoverable=False,
                            )
                        target_provenance = self._source_provenance(target_source)
                    existing_anchor = self._engine.aoi_initialization_service.get_anchor(
                        project_id, recording_id, aoi_id, source_id
                    )
                    result = self._engine.aoi_localization_service.localize_recording(
                        project_id=project_id,
                        aoi_id=aoi_id,
                        target_recording_id=recording_id,
                        target_video_path=video_path,
                        target_frame_count=frame_count,
                        reference_image_rgb=reference_image,
                        reference_mask=reference_mask,
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        reference_id=reference.reference_id,
                        variant_id=variant.variant_id,
                        reference_role=AoiReferenceRole.CANONICAL.value,
                        existing_anchor=existing_anchor,
                        config=settings,
                        progress=None,
                        cancellation=cancellation,
                        **target_provenance,
                    )
                except HeadGazeError as error:
                    result = AoiLocalizationResult(
                        recording_id=recording_id,
                        aoi_id=aoi_id,
                        status=(
                            "UNAVAILABLE"
                            if error.code is ErrorCode.AOI_LOCALIZATION_UNAVAILABLE
                            else "FAILED"
                        ),
                        message=error.message,
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=(
                            "synced_external" if source_id != "original_scene" else "original_scene"
                        ),
                        error_code=error.code.value,
                    )
                except Exception as error:
                    result = AoiLocalizationResult(
                        recording_id=recording_id,
                        aoi_id=aoi_id,
                        status="FAILED",
                        message=str(error),
                        source_recording_id=source_recording_id,
                        source_frame_idx=source_frame_idx,
                        analysis_source_id=source_id,
                        analysis_source_kind=(
                            "synced_external" if source_id != "original_scene" else "original_scene"
                        ),
                        error_code=ErrorCode.AOI_LOCALIZATION_FAILED.value,
                    )
                results.append(result)
                if progress is not None:
                    progress(index, total, result.message)
            return AoiLocalizationBatchView(
                project_id=project_id,
                aoi_id=aoi_id,
                source_recording_id=source_recording_id,
                results=tuple(self._localization_result_view(item) for item in results),
                backend=self._engine.aoi_localization_service.backend_name,
                analysis_source_id=source_id,
                analysis_source_kind=(
                    "synced_external" if source_id != "original_scene" else "original_scene"
                ),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_LOCALIZATION_FAILED") from err

    def _resolve_native_event_run(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: Optional[str],
        *,
        progress: Optional[Callable[[int, int, str], None]],
        cancellation,
    ) -> Optional[str]:
        """Resolve the native selector to a labeled V01 event artifact.

        NATIVE_EVENT_RUN_ID identifies the imported device event stream, not
        a persisted directory name. Mapping still needs the standard labeled
        gaze/membership artifacts, so materialize them with the vendor
        converter on first use. This path never invokes IVT/iDT or another
        gaze event algorithm.
        """

        if event_run_id != NATIVE_EVENT_RUN_ID:
            return event_run_id

        runs = self._engine.list_event_runs(
            ListEventRunsRequest(project_id=project_id, recording_id=recording_id)
        ).event_runs
        compatible_native_runs = []
        for run in runs:
            status = getattr(run, "status", "")
            status_text = str(getattr(status, "value", status)).casefold()
            algorithm_id = str(getattr(run, "algorithm_id", "")).casefold()
            version = str(getattr(run, "algorithm_version", "") or "")
            if (
                status_text in {"completed", "succeeded"}
                and algorithm_id == "vendor"
                and (not version or version == VENDOR_EVENT_CONVERTER_VERSION)
            ):
                compatible_native_runs.append(run)
        if compatible_native_runs:
            selected = max(
                compatible_native_runs,
                key=lambda item: str(getattr(item, "created_at_utc", "")),
            )
            return str(selected.event_run_id)

        if progress is not None:
            progress(0, 1, "MATERIALIZING_NATIVE_EVENTS")

        def native_progress(event) -> None:
            if progress is not None:
                total = int(event.total_units or 1)
                progress(
                    int(event.completed_units),
                    max(1, total),
                    "MATERIALIZING_NATIVE_EVENTS",
                )

        summary = self._engine.start_event_detection(
            StartDetectionRequest(
                project_id=project_id,
                recording_id=recording_id,
                algorithm_id="vendor",
                parameters={},
                source_mode="device_native",
                input_data_kind="canonical_raw",
            ),
            cancellation=cancellation,
            progress_callback=native_progress,
        )
        status = getattr(summary.status, "value", summary.status)
        if str(status).casefold() in {"cancelled", "canceled"}:
            raise HeadGazeError(
                ErrorCode.JOB_CANCELLED,
                "Native event materialization was cancelled.",
                recoverable=True,
            )
        resolved = getattr(summary, "event_run_id", None)
        if str(status).casefold() not in {"succeeded", "completed"} or not resolved:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                "The recording's native event stream could not be materialized.",
                recoverable=True,
                suggested_action="确认 recording 包含设备原生 event type 和 Count 后重试。",
            )
        if progress is not None:
            progress(1, 1, "MATERIALIZING_NATIVE_EVENTS")
        return str(resolved)

    # ------------------------------------------------------------------
    # Mapping readiness + default event resource resolution
    # ------------------------------------------------------------------

    @staticmethod
    def _is_original_scene_scope(
        analysis_source_id: str, analysis_source_kind: Optional[str]
    ) -> bool:
        kind = str(analysis_source_kind or "").strip()
        if not kind:
            kind = (
                "original_scene"
                if str(analysis_source_id or "original_scene") == "original_scene"
                else "synced_external"
            )
        return kind == "original_scene"

    @staticmethod
    def _is_concrete_event_run_id(event_run_id: Optional[str]) -> bool:
        """A concrete run id is a user-selected or prepared-scope-pinned run.

        ``None``, blank and the non-persisted native selector are *not*
        concrete; they leave the event choice to the snapshot default.
        """

        value = str(event_run_id or "").strip()
        return bool(value) and value != NATIVE_EVENT_RUN_ID

    def _resolve_default_mapping_event_run(
        self,
        project_id: str,
        recording_id: str,
        event_run_id: Optional[str],
        *,
        progress: Optional[Callable[[int, int, str], None]],
        cancellation,
    ) -> Optional[str]:
        """Resolve the snapshot's default event resource for this recording.

        A completed recomputed run wins (its id is passed through as-is);
        ``native_events`` materializes the vendor converter run through the
        existing native bridge.  A recording without a usable default keeps
        the caller's value so the engine surfaces its established
        source-pinned error style.
        """

        default_event_id = ""
        service = getattr(self._engine, "recording_resource_service", None)
        if service is not None:
            try:
                snapshot = service.get_or_build_snapshot(project_id, recording_id)
                default_event_id = str(
                    (getattr(snapshot, "defaults", None) or {}).get(
                        "event_resource_id"
                    )
                    or ""
                )
            except Exception:
                logger.debug(
                    "Recording resource snapshot unavailable for %s/%s",
                    project_id,
                    recording_id,
                    exc_info=True,
                )
        if default_event_id == NATIVE_EVENTS_RESOURCE_ID:
            return self._resolve_native_event_run(
                project_id,
                recording_id,
                NATIVE_EVENT_RUN_ID,
                progress=progress,
                cancellation=cancellation,
            )
        if default_event_id:
            return default_event_id
        return event_run_id

    def _resolve_required_reference_paths(
        self,
        project_id: str,
        recording_id: str,
        aoi_ids: Sequence[str],
        *,
        analysis_source_id: str = "original_scene",
    ) -> tuple[str, ...]:
        """Resolve AOI library canonical reference files for readiness.

        Lightweight: library definitions plus declared file existence only.
        Reference assets that cannot be resolved stay out of the required
        list — the V3 preflight still enforces reference lineage.
        """

        requested = tuple(
            dict.fromkeys(
                str(value).strip() for value in aoi_ids if str(value).strip()
            )
        )
        if not requested:
            return ()
        try:
            project_path = Path(self._engine.store.project_path(project_id))
        except Exception:  # readiness is best-effort, never fatal
            return ()
        resolved: list[str] = []
        for aoi_id in requested:
            try:
                aoi = self._engine.aoi_library_service.get_aoi(project_id, aoi_id)
                _variant, reference, _source_recording_id, _frame_idx = (
                    self._canonical_reference(aoi, analysis_source_id)
                )
                resolved.append(
                    str(self._localization_reference_path(project_path, reference))
                )
            except Exception:  # noqa: BLE001 - unresolvable references stay optional
                logger.debug(
                    "Reference file unresolvable for AOI %s on %s/%s",
                    aoi_id,
                    project_id,
                    recording_id,
                    exc_info=True,
                )
                continue
        return tuple(dict.fromkeys(resolved))

    def get_mapping_readiness(
        self,
        *,
        project_id: str,
        recording_id: str,
        aoi_ids: Optional[Sequence[str]] = None,
        required_reference_paths: Optional[Sequence[str]] = None,
    ) -> AoiMappingReadinessView:
        """Return the light mapping-readiness verdict for the page gate.

        On any backend error a not-ready view carries the error in
        ``missing[0]["detail"]`` — the page must never crash on readiness.
        """

        requested_aoi_ids = tuple(
            dict.fromkeys(
                str(value).strip()
                for value in (aoi_ids or ())
                if str(value).strip()
            )
        )
        try:
            caller_reference_paths = tuple(
                str(path)
                for path in (required_reference_paths or ())
                if str(path).strip()
            )
            resolved_reference_paths = self._resolve_required_reference_paths(
                project_id, recording_id, requested_aoi_ids
            )
            result = self._engine.get_mapping_readiness(
                project_id,
                recording_id,
                aoi_ids=requested_aoi_ids,
                required_reference_paths=(
                    *caller_reference_paths,
                    *resolved_reference_paths,
                ),
            )
            bundle = dict(result.default_bundle or {})
            origin = str(bundle.get("event_origin") or "none") or "none"
            return AoiMappingReadinessView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                ready=bool(result.ready),
                analysis_source_id=str(
                    bundle.get("analysis_source_id") or "original_scene"
                ),
                event_label=str(bundle.get("event_label") or ""),
                event_origin=origin,
                event_run_id=(
                    str(bundle["event_run_id"])
                    if bundle.get("event_run_id")
                    else None
                ),
                missing=tuple(dict(item) for item in result.missing),
                revision=int(result.revision or 0),
            )
        except Exception as error:  # noqa: BLE001 - readiness never raises
            return AoiMappingReadinessView(
                project_id=str(project_id),
                recording_id=str(recording_id),
                ready=False,
                missing=(
                    {
                        "role": "readiness_error",
                        "resource_id": "",
                        "detail": str(error),
                    },
                ),
            )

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
        """Return V3 input facts without creating a run artifact."""
        try:
            effective_event_run_id = event_run_id
            if (
                self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=None,
                    cancellation=None,
                )
            prepared = self._engine.prepare_weighted_fixation_mapping_v3(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=config,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
            )
            snapshot = prepared.to_dict()
            return AoiWeightedMappingV3PreflightView(
                ready=True,
                project_id=prepared.project_id,
                recording_id=prepared.recording_id,
                analysis_source_id=prepared.analysis_source_id,
                analysis_source_kind=prepared.analysis_source_kind,
                source_video_sha256=prepared.source_video_sha256,
                event_run_id=prepared.event_run_id,
                transfer_run_id=prepared.transfer_run_id,
                alignment_id=prepared.alignment_id,
                event_projection_id=prepared.event_projection_id,
                aoi_ids=prepared.aoi_ids,
                reference_count=prepared.reference_count,
                reference_scope_sha256=prepared.reference_scope_sha256,
                fixation_count=prepared.fixation_count,
                device_resolved=prepared.device_resolved,
                prepared_scope=snapshot,
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_MAPPING_V3_PREFLIGHT_FAILED") from err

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
        try:
            effective_event_run_id = event_run_id
            if (
                self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=None,
                    cancellation=None,
                )

            backend_config = config
            if hasattr(config, "to_backend_config"):
                backend_config = config.to_backend_config()

            preflight = self._engine.prepare_composite_aoi_mapping(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=backend_config,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
            )

            strategy_counts: dict[str, int] = {}
            for b in preflight.enabled_bindings:
                sk = b.strategy_kind.value if hasattr(b.strategy_kind, "value") else str(b.strategy_kind)
                strategy_counts[sk] = strategy_counts.get(sk, 0) + 1

            summary_parts = []
            if strategy_counts.get("REFERENCE_V3", 0) > 0:
                summary_parts.append(f"参考{strategy_counts['REFERENCE_V3']}")
            if strategy_counts.get("CUSTOM_YOLO_SEG", 0) > 0:
                summary_parts.append(f"自训练{strategy_counts['CUSTOM_YOLO_SEG']}")
            if strategy_counts.get("PRETRAINED_YOLO", 0) > 0:
                summary_parts.append(f"语义{strategy_counts['PRETRAINED_YOLO']}")
            summary = " · ".join(summary_parts) if summary_parts else "无启用AOI"

            return AoiCompositePreflightView(
                ready=preflight.can_run,
                project_id=project_id,
                recording_id=recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind or "original_scene",
                event_run_id=effective_event_run_id,
                enabled_aoi_ids=tuple(b.aoi_id for b in preflight.enabled_bindings),
                required_strategies=tuple(
                    s.value if hasattr(s, "value") else str(s)
                    for s in preflight.required_strategies
                ),
                model_asset_ids=tuple(preflight.model_asset_ids),
                blocking_errors=tuple(preflight.blocking_errors),
                warnings=tuple(preflight.warnings),
                strategy_summary=summary,
                prepared_scope=preflight.model_dump(),
                message="; ".join(preflight.blocking_errors) if preflight.blocking_errors else "",
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "COMPOSITE_PREFLIGHT_FAILED") from err

    def count_mapping_fixations(
        self,
        project_id: str,
        recording_id: str,
        analysis_source_id: str = "original_scene",
    ) -> int:
        try:
            return int(
                self._engine.count_composite_mapping_fixations(
                    project_id,
                    recording_id,
                    analysis_source_id=analysis_source_id,
                )
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err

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
        try:
            def _progress(completed: int, total: int, stage: str) -> None:
                if progress is not None:
                    progress(int(completed), int(total), str(stage))

            cancellation_token = to_v01_cancellation_token(cancellation)
            effective_event_run_id = event_run_id
            if (
                prepared_scope is None
                and self._is_original_scene_scope(analysis_source_id, analysis_source_kind)
                and not self._is_concrete_event_run_id(event_run_id)
            ):
                effective_event_run_id = self._resolve_default_mapping_event_run(
                    project_id,
                    recording_id,
                    event_run_id,
                    progress=_progress,
                    cancellation=cancellation_token,
                )

            backend_config = config
            if hasattr(config, "to_backend_config"):
                backend_config = config.to_backend_config()

            result = self._engine.run_composite_aoi_mapping(
                project_id,
                recording_id,
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind,
                config=backend_config,
                progress_callback=_progress,
                cancellation=cancellation_token,
                event_run_id=effective_event_run_id,
                aoi_ids=aoi_ids,
                fixation_ids=fixation_ids,
                frame_range=frame_range,
                prepared_scope=(
                    prepared_scope.to_backend_scope()
                    if isinstance(prepared_scope, AoiCompositePreflightView)
                    else prepared_scope
                ),
            )

            # Read decisions and bundle info if available
            fixation_views: list[AoiCompositeFixationView] = []
            bundle_dir: Optional[Path] = None
            try:
                from headgaze_v01.application.aoi.composite.artifacts import read_composite_bundle
                from headgaze_v01.application.aoi.source_artifact_paths import source_aoi_write_dir
                rec_dir = self._engine.store.project_path(project_id) / "recordings" / recording_id
                base_source_dir = source_aoi_write_dir(rec_dir, analysis_source_id, create=False)
                # run_id already carries the ``cmp_`` prefix.
                b_dir = base_source_dir / str(result.run_id)
                if b_dir.exists():
                    bundle_dir = b_dir
                    bundle = read_composite_bundle(b_dir)
                    decisions = (
                        bundle.get("decisions", ())
                        if isinstance(bundle, Mapping)
                        else (bundle[7] if isinstance(bundle, (tuple, list)) and len(bundle) > 7 else ())
                    )
                    for d in decisions:
                        is_map = isinstance(d, Mapping)
                        raw_win = d.get("winning_strategy") if is_map else getattr(d, "winning_strategy", None)
                        winning_str = None
                        if raw_win is not None:
                            winning_str = raw_win.value if hasattr(raw_win, "value") else str(raw_win)
                        primary_aoi = (
                            (d.get("primary_aoi_id") if is_map else getattr(d, "primary_aoi_id", None))
                            or None
                        )
                        secondary_aoi = (
                            (d.get("secondary_aoi_id") if is_map else getattr(d, "secondary_aoi_id", None))
                            or None
                        )
                        fixation_views.append(
                            AoiCompositeFixationView(
                                fixation_id=str(
                                    (d.get("fixation_id") if is_map else getattr(d, "fixation_id", "")) or ""
                                ),
                                primary_aoi_id=str(primary_aoi) if primary_aoi else None,
                                secondary_aoi_id=str(secondary_aoi) if secondary_aoi else None,
                                winning_strategy=winning_str,
                                assignment_status=str(
                                    (d.get("assignment_status") if is_map else getattr(d, "assignment_status", ""))
                                    or "UNMAPPED"
                                ),
                                unmapped_reason=(
                                    (d.get("unmapped_reason") if is_map else getattr(d, "unmapped_reason", None))
                                    or None
                                ),
                                primary_score=float(
                                    (d.get("primary_score") if is_map else getattr(d, "primary_score", 0.0))
                                    or 0.0
                                ),
                                primary_margin=float(
                                    (d.get("primary_margin") if is_map else getattr(d, "primary_margin", 0.0))
                                    or 0.0
                                ),
                                display_label=str(primary_aoi) if primary_aoi else "none",
                            )
                        )
            except Exception as read_err:
                logger.warning("Could not read composite decisions bundle: %s", read_err)

            counts = result.summary_counts or {}
            total_f = counts.get("total_fixations", len(fixation_views))
            matched_f = counts.get("matched_count", sum(1 for f in fixation_views if f.assignment_status == "MATCHED"))
            ambig_f = counts.get("ambiguous_count", sum(1 for f in fixation_views if f.assignment_status == "AMBIGUOUS"))
            not_matched_f = total_f - matched_f - ambig_f

            return AoiCompositeRunView(
                run_id=result.run_id,
                project_id=project_id,
                recording_id=recording_id,
                status=result.status,
                output_dir=str(bundle_dir) if bundle_dir else "",
                event_run_id=effective_event_run_id,
                total_fixations=total_f,
                fixation_count=total_f,
                matched_count=matched_f,
                ambiguous_count=ambig_f,
                not_matched_count=not_matched_f,
                aoi_ids=tuple(aoi_ids) if aoi_ids else (),
                required_strategies=tuple(
                    str(s.value if hasattr(s, "value") else s) for s in getattr(result, "strategies", ())
                ) if hasattr(result, "strategies") else (),
                child_run_ids=result.child_run_ids,
                summary_counts=counts,
                artifact_index_path=str(bundle_dir / "artifact_index.json") if bundle_dir and (bundle_dir / "artifact_index.json").exists() else None,
                fixation_results_path=str(bundle_dir / "fixation_results.parquet") if bundle_dir and (bundle_dir / "fixation_results.parquet").exists() else None,
                sample_candidates_path=str(bundle_dir / "sample_candidates.parquet") if bundle_dir and (bundle_dir / "sample_candidates.parquet").exists() else None,
                error_code=None,
                message="",
                analysis_source_id=analysis_source_id,
                analysis_source_kind=analysis_source_kind or "original_scene",
                fixations=tuple(fixation_views),
            )
        except HeadGazeError as err:
            raise map_v01_error(err) from err
        except ValueError as err:
            raise self._map_value_error(err, "AOI_COMPOSITE_MAPPING_FAILED") from err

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
            run = self._engine.aoi_tracking_service.run_tracking(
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
            r = self._engine.aoi_review_service.get_review(project_id, recording_id)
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
            self._engine.aoi_review_service.verify_recording(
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
            rev = self._engine.aoi_correction_service.correct_single_frame(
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
            revs = self._engine.aoi_correction_service.list_revisions(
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
            rev = self._engine.aoi_correction_service.activate_revision(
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
