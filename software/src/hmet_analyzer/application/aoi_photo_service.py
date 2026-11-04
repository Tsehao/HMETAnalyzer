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
from hmet_analyzer.application.aoi_reference_assets import (
    decode_rle_mask,
    mask_array_fragment_stats,
)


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
        raise PhotoDecodeError(name, "源文件不存在或已被删除。")

    reader = QImageReader(str(file_path))
    reader.setAutoTransform(True)  # Bake EXIF orientation into the pixels.
    if not reader.canRead():
        raise PhotoDecodeError(name, "不是本机可解码的 PNG/JPEG 图片。")
    # Reject oversized sources from their header before QImageReader allocates
    # the decoded raster. PNG and JPEG readers expose dimensions without read().
    # Unknown-size payloads are rejected instead of decoding unbounded memory.
    declared_size = reader.size()
    if not declared_size.isValid():
        raise PhotoDecodeError(name, "无法在解码前确认图片尺寸，已拒绝读取。")
    declared_width, declared_height = declared_size.width(), declared_size.height()
    if declared_width <= 0 or declared_height <= 0:
        raise PhotoDecodeError(name, "图片尺寸无效。")
    if declared_width > PHOTO_MAX_IMAGE_SIDE_PX or declared_height > PHOTO_MAX_IMAGE_SIDE_PX:
        raise PhotoDecodeError(
            name,
            f"图片单边超过 {PHOTO_MAX_IMAGE_SIDE_PX} 像素上限"
            f"（文件头 {declared_width}×{declared_height}），请缩小后重新导入。",
        )
    if declared_width * declared_height > PHOTO_MAX_IMAGE_PIXELS:
        raise PhotoDecodeError(
            name,
            f"图片总像素超过 {PHOTO_MAX_IMAGE_PIXELS // 1_000_000}MP 上限"
            f"（文件头 {declared_width * declared_height / 1_000_000:.1f}MP），请缩小后重新导入。",
        )
    image = reader.read()
    if image.isNull():
        raise PhotoDecodeError(name, f"图片解码失败：{reader.errorString()}")
    width, height = image.width(), image.height()
    if width <= 0 or height <= 0:
        raise PhotoDecodeError(name, "图片尺寸无效。")
    if width > PHOTO_MAX_IMAGE_SIDE_PX or height > PHOTO_MAX_IMAGE_SIDE_PX:
        raise PhotoDecodeError(
            name,
            f"图片单边超过 {PHOTO_MAX_IMAGE_SIDE_PX} 像素上限"
            f"（实际 {width}×{height}），请缩小后重新导入。",
        )
    if width * height > PHOTO_MAX_IMAGE_PIXELS:
        raise PhotoDecodeError(
            name,
            f"图片总像素超过 {PHOTO_MAX_IMAGE_PIXELS // 1_000_000}MP 上限"
            f"（实际 {width * height / 1_000_000:.1f}MP），请缩小后重新导入。",
        )
    rgb = image.convertToFormat(QImage.Format.Format_RGB888)
    if rgb.isNull():
        raise PhotoDecodeError(name, "图片无法转换为 RGB 格式。")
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
                f"mask 尺寸 {candidate.mask_width}×{candidate.mask_height} 与图片 "
                f"{image_width}×{image_height} 不一致。"
            ),
        )
    try:
        mask = decode_rle_mask(
            candidate.mask_rle, candidate.mask_width, candidate.mask_height
        )
    except (TypeError, ValueError) as error:
        return MaskValidation(False, error=f"mask 数据无效：{error}")
    actual_area = int(np.count_nonzero(mask))
    if actual_area <= 0:
        return MaskValidation(False, error="mask 为空，请重新点选目标物体。")
    if int(candidate.area) != actual_area:
        return MaskValidation(
            False,
            error=(
                f"SAM 返回的 mask 像素数与面积元数据不一致"
                f"（mask={actual_area}，元数据={candidate.area}），请重新分割。"
            ),
        )
    fragments, coverage = mask_array_fragment_stats(mask)
    if coverage >= _FULL_IMAGE_COVERAGE:
        return MaskValidation(
            False,
            error="mask 几乎覆盖整张图片，不能把完整图片当作目标物体，请用更精确的点提示。",
            fragment_count=fragments,
            coverage=coverage,
        )
    warning = ""
    if fragments > 1:
        warning = f"目标被分成 {fragments} 个互不连通的区域，请检查是否选到了多个物体。"
    return MaskValidation(True, warning=warning, fragment_count=fragments, coverage=coverage)


