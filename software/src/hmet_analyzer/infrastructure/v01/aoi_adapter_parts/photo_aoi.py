"""Photo and semantic AOI save paths, YOLO model listing and reference asset build."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional
import numpy as np


from headgaze_v01.api.errors import (
    ErrorCode,
    HeadGazeError,
)
from headgaze_v01.api.aoi import (
    AoiPhotoBackend,
    AoiScopeMode,
    PhotoReferenceAssetPayload,
)
from headgaze_v01.api import aoi_assets as reference_assets
from hmet_analyzer.application.aoi_photo_service import decode_photo_file
from hmet_analyzer.application.dto.aoi import (
    AoiDefinitionView,
    AoiPhotoSaveRequest,
    AoiSemanticSaveRequest,
    PretrainedYoloModelView,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class PhotoAoiMixin:
    """Photo and semantic AOI save paths, YOLO model listing and reference asset build."""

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
                    raise ValueError(QCoreApplication.translate("PhotoAoiMixin", "Unsupported photo matching mode '{matching_mode}'.").format(matching_mode=request.matching_mode))
            except ValueError as error:
                raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(error)) from error
            if backend is AoiPhotoBackend.CUSTOM_YOLO_SEG and len(request.photos) < 2:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    QCoreApplication.translate("PhotoAoiMixin", "Custom YOLO photo training requires at least two confirmed photos."),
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
                        QCoreApplication.translate("PhotoAoiMixin", "Source photo '{name}' no longer exists.").format(name=source_path.name),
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
                        QCoreApplication.translate("PhotoAoiMixin", "Source photo '{name}' could not be inspected: {error}.").format(name=source_path.name, error=error),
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
                        QCoreApplication.translate("PhotoAoiMixin", "Source photo '{name}' could not be read: {error}.").format(name=source_path.name, error=error),
                        recoverable=True,
                    ) from error
                except ValueError as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_NOT_READABLE,
                        QCoreApplication.translate("PhotoAoiMixin", "Source photo '{name}' could not be decoded again: {error}.").format(name=source_path.name, error=error),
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
                        QCoreApplication.translate("PhotoAoiMixin", "Source photo '{name}' changed since it was decoded; reopen it before saving.").format(name=source_path.name),
                        recoverable=True,
                    )
                image_rgb = np.asarray(photo.image_rgb)
                if image_rgb.dtype != np.uint8 or image_rgb.ndim != 3 or image_rgb.shape[2] != 3:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        QCoreApplication.translate("PhotoAoiMixin", "Confirmed photo '{name}' must be an 8-bit RGB image.").format(name=source_path.name),
                    )
                if not np.array_equal(decoded_rgb, image_rgb):
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        QCoreApplication.translate("PhotoAoiMixin", "Confirmed pixels for '{name}' do not match the current EXIF-normalized source image.").format(name=source_path.name),
                        recoverable=True,
                        suggested_action=QCoreApplication.translate("PhotoAoiMixin", "Reopen the source photo and confirm its mask again before saving."),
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
                        QCoreApplication.translate("PhotoAoiMixin", "Confirmed photo '{name}' has invalid reference assets: {error}.").format(name=source_path.name, error=error),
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

            aoi = self._engine.save_photo_aoi(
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
