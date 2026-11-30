"""Application services for the Add Photo AOI editing session (Phase 2).

Two stateless helpers owned by the controller:

- ``decode_photo_file`` — background-safe decode with EXIF orientation
  normalization, sha256 content identity, and explicit size caps.  The
  original input file is never rewritten.
- ``validate_confirmed_mask`` — the confirm-time gate: non-empty, shape
  match, whole-image rejection, and multi-fragment warning.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

from hmet_analyzer.application.aoi_photo_models import (
    PHOTO_MAX_IMAGE_PIXELS,
    PHOTO_MAX_IMAGE_SIDE_PX,
    PhotoCandidate,
)
from headgaze_v01.api.aoi_assets import (
    decode_rle_mask,
    mask_array_fragment_stats,
)
from PySide6.QtCore import QCoreApplication


class PhotoDecodeError(ValueError):
    """A photo file could not be decoded into a usable normalized RGB image."""

    def __init__(self, file_name: str, reason: str) -> None:
        super().__init__(f"{file_name}: {reason}")
        self.file_name = file_name
        self.reason = reason


def decode_photo_file(path: str) -> np.ndarray:
    """Decode one photo to an EXIF-normalized RGB uint8 array.

    Raises ``PhotoDecodeError`` with a specific, user-facing reason for
    missing files, undecodable payloads, and over-cap dimensions.
    """
    from pathlib import Path

    from PySide6.QtGui import QImage, QImageReader

    file_path = Path(path)
    name = file_path.name
    if not file_path.is_file():
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "The source file does not exist or was deleted."))

    reader = QImageReader(str(file_path))
    reader.setAutoTransform(True)  # Bake EXIF orientation into the pixels.
    if not reader.canRead():
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "Not a PNG/JPEG image that this machine can decode."))
    # Reject oversized sources from their header before QImageReader allocates
    # the decoded raster. PNG and JPEG readers expose dimensions without read().
    # Unknown-size payloads are rejected instead of decoding unbounded memory.
    declared_size = reader.size()
    if not declared_size.isValid():
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "The image size cannot be confirmed before decoding; reading was refused."))
    declared_width, declared_height = declared_size.width(), declared_size.height()
    if declared_width <= 0 or declared_height <= 0:
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "Invalid image size."))
    if declared_width > PHOTO_MAX_IMAGE_SIDE_PX or declared_height > PHOTO_MAX_IMAGE_SIDE_PX:
        raise PhotoDecodeError(
            name,
            QCoreApplication.translate("PhotoDecodeError", "An image side exceeds the {PHOTO_MAX_IMAGE_SIDE_PX} px limit (file header {declared_width}×{declared_height}). Shrink it and import it again.").format(PHOTO_MAX_IMAGE_SIDE_PX=PHOTO_MAX_IMAGE_SIDE_PX, declared_width=declared_width, declared_height=declared_height),
        )
    if declared_width * declared_height > PHOTO_MAX_IMAGE_PIXELS:
        raise PhotoDecodeError(
            name,
            QCoreApplication.translate("PhotoDecodeError", "The image exceeds the {value} MP limit (file header {value2:.1f} MP). Shrink it and import it again.").format(value=PHOTO_MAX_IMAGE_PIXELS // 1_000_000, value2=declared_width * declared_height / 1_000_000),
        )
    image = reader.read()
    if image.isNull():
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "Decoding the image failed: {value}").format(value=reader.errorString()))
    width, height = image.width(), image.height()
    if width <= 0 or height <= 0:
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "Invalid image size."))
    if width > PHOTO_MAX_IMAGE_SIDE_PX or height > PHOTO_MAX_IMAGE_SIDE_PX:
        raise PhotoDecodeError(
            name,
            QCoreApplication.translate("PhotoDecodeError", "An image side exceeds the {PHOTO_MAX_IMAGE_SIDE_PX} px limit (actual {width}×{height}). Shrink it and import it again.").format(PHOTO_MAX_IMAGE_SIDE_PX=PHOTO_MAX_IMAGE_SIDE_PX, width=width, height=height),
        )
    if width * height > PHOTO_MAX_IMAGE_PIXELS:
        raise PhotoDecodeError(
            name,
            QCoreApplication.translate("PhotoDecodeError", "The image exceeds the {value} MP limit (actual {value2:.1f} MP). Shrink it and import it again.").format(value=PHOTO_MAX_IMAGE_PIXELS // 1_000_000, value2=width * height / 1_000_000),
        )
    rgb = image.convertToFormat(QImage.Format.Format_RGB888)
    if rgb.isNull():
        raise PhotoDecodeError(name, QCoreApplication.translate("PhotoDecodeError", "The image cannot be converted to RGB."))
    height_px, width_px = rgb.height(), rgb.width()
    row_stride = int(rgb.bytesPerLine())
    buffer = np.frombuffer(
        rgb.constBits(), dtype=np.uint8, count=int(rgb.sizeInBytes())
    )
    rows = buffer.reshape((height_px, row_stride))
    array = rows[:, : width_px * 3].reshape((height_px, width_px, 3)).copy()
    return np.ascontiguousarray(array)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class MaskValidation:
    ok: bool
    error: str = ""
    warning: str = ""
    fragment_count: int = 1
    coverage: float = 0.0


#: A mask covering essentially the whole image is not a confirmed target.
_FULL_IMAGE_COVERAGE = 0.98


def validate_confirmed_mask(
    candidate: PhotoCandidate, image_width: int, image_height: int
) -> MaskValidation:
    """Confirm-time gate for one candidate mask (§5.2).

    Rejects empty masks, shape mismatches, and whole-image masks; multi-
    fragment masks pass with a warning the UI must surface (never silently).
    """
    if candidate.mask_width != int(image_width) or candidate.mask_height != int(image_height):
        return MaskValidation(
            False,
            error=(
                QCoreApplication.translate("PhotoDecodeError", "Mask size {mask_width}×{mask_height} does not match image {image_width}×{image_height}.").format(mask_width=candidate.mask_width, mask_height=candidate.mask_height, image_width=image_width, image_height=image_height)
            ),
        )
    try:
        mask = decode_rle_mask(
            candidate.mask_rle, candidate.mask_width, candidate.mask_height
        )
    except (TypeError, ValueError) as error:
        return MaskValidation(False, error=QCoreApplication.translate("PhotoDecodeError", "Invalid mask data: {error}").format(error=error))
    actual_area = int(np.count_nonzero(mask))
    if actual_area <= 0:
        return MaskValidation(False, error=QCoreApplication.translate("PhotoDecodeError", "The mask is empty. Click the target object again."))
    if int(candidate.area) != actual_area:
        return MaskValidation(
            False,
            error=QCoreApplication.translate(
                "PhotoDecodeError",
                "The pixel count of the SAM mask does not match its area metadata "
                "(mask={actual_area}, metadata={area}). Segment again.",
            ).format(actual_area=actual_area, area=candidate.area),
        )
    fragments, coverage = mask_array_fragment_stats(mask)
    if coverage >= _FULL_IMAGE_COVERAGE:
        return MaskValidation(
            False,
            error=QCoreApplication.translate("PhotoDecodeError", "The mask covers almost the whole image; the full image cannot be the target object. Use more precise point prompts."),
            fragment_count=fragments,
            coverage=coverage,
        )
    warning = ""
    if fragments > 1:
        warning = QCoreApplication.translate("PhotoDecodeError", "The target is split into {fragments} disconnected regions. Check whether several objects were selected.").format(fragments=fragments)
    return MaskValidation(True, warning=warning, fragment_count=fragments, coverage=coverage)


