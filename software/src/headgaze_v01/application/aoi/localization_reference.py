"""Core reads of the canonical AOI reference used by localization.

Path resolution, image decoding (OpenCV) and mask decoding live here so the
app bridge only passes the reference record through.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.aoi.rle import decode_mask


def localization_reference_path(project_path: Path, reference) -> Path:
    """Resolve the on-disk image for a reference, confined to the project directory."""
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


def read_localization_reference_rgb(project_path: Path, reference) -> np.ndarray:
    """Decode the reference image as RGB uint8 using OpenCV."""
    try:
        import cv2
    except Exception as error:
        raise HeadGazeError(
            ErrorCode.AOI_LOCALIZATION_UNAVAILABLE,
            f"OpenCV is required to read AOI reference images: {error}",
            recoverable=True,
        ) from error
    image_path = localization_reference_path(project_path, reference)
    image_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image_bgr is None:
        raise HeadGazeError(
            ErrorCode.AOI_LOCALIZATION_FAILED,
            f"Could not decode AOI reference image: {image_path}",
            recoverable=True,
        )
    return cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)


def load_localization_reference(project_path: Path, reference) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(image_rgb, decoded_mask)`` for a canonical reference.

    The image is read first; a malformed mask raises afterwards, matching the
    previous bridge-side order of operations.
    """
    image_rgb = read_localization_reference_rgb(project_path, reference)
    mask = decode_mask(reference.mask_rle)
    return image_rgb, mask
