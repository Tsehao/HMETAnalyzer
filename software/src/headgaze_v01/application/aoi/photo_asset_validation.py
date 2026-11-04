"""Read-only integrity checks for persisted photo AOI assets."""

from __future__ import annotations

import re
import stat
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import numpy as np
from PIL import Image

_MAX_IMAGE_SIDE_PX = 12_000
_MAX_IMAGE_PIXELS = 48_000_000
_REPARSE_POINT_ATTRIBUTE = 0x400


@dataclass(frozen=True)
class PhotoAssetIntegrity:
    """Transient validation outcome; never persisted to the AOI Library."""

    status: str
    error: str | None = None


class PhotoAssetValidationError(ValueError):
    """A saved photo reference no longer matches its immutable provenance."""


def validate_photo_reference_assets(reference: Any, project_dir: Path) -> PhotoAssetIntegrity:
    """Inspect the full saved source/mask/object asset set for one photo reference.

    The raw input photo is deliberately not consulted: committed normalized
    assets are self-contained and remain usable after the original is moved.
    """

    try:
        _validate_photo_reference_assets(reference, Path(project_dir))
    except (OSError, ValueError, TypeError, KeyError, Image.DecompressionBombError) as error:
        return PhotoAssetIntegrity("DAMAGED", str(error) or "Saved photo assets are damaged.")
    return PhotoAssetIntegrity("AVAILABLE")


def _validate_photo_reference_assets(reference: Any, project_dir: Path) -> None:
    provenance = getattr(reference, "photo_asset", None)
    if provenance is None:
        raise PhotoAssetValidationError("Photo asset provenance is missing.")

    metadata = getattr(reference, "metadata", None)
    if not isinstance(metadata, dict):
        raise PhotoAssetValidationError("Photo asset paths are missing from reference metadata.")

    root = project_dir.resolve(strict=True)
    source_bytes = _read_contained_asset(root, metadata.get("source_image_rel_path"), "source image")
    mask_bytes = _read_contained_asset(root, metadata.get("mask_image_rel_path"), "mask image")
    object_bytes = _read_contained_asset(root, metadata.get("object_image_rel_path"), "object crop")

    expected_hashes = (
        ("source image", source_bytes, getattr(provenance, "normalized_source_sha256", None)),
        ("mask image", mask_bytes, getattr(provenance, "mask_sha256", None)),
        ("object crop", object_bytes, getattr(provenance, "object_sha256", None)),
    )
    for label, payload, expected in expected_hashes:
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise PhotoAssetValidationError(f"Saved photo {label} hash is missing or invalid.")
        if sha256(payload).hexdigest() != expected:
            raise PhotoAssetValidationError(f"Saved photo {label} hash does not match its recorded provenance.")

    width = int(getattr(provenance, "width_px", 0))
    height = int(getattr(provenance, "height_px", 0))
    if (
        width <= 0
        or height <= 0
        or width > _MAX_IMAGE_SIDE_PX
        or height > _MAX_IMAGE_SIDE_PX
        or width * height > _MAX_IMAGE_PIXELS
    ):
        raise PhotoAssetValidationError("Saved photo dimensions are invalid or exceed the supported limit.")

    source_rgb = _decode_png(source_bytes, "source image", "RGB", (width, height))
    mask_pixels = _decode_png(mask_bytes, "mask image", "L", (width, height))
    object_rgba = _decode_png(object_bytes, "object crop", "RGBA")

    mask_rle = getattr(reference, "mask_rle", None)
    if not isinstance(mask_rle, str) or not mask_rle:
        raise PhotoAssetValidationError("Saved photo mask RLE is missing.")
    binary_mask = _decode_rle(mask_rle, width, height)
    area = int(np.count_nonzero(binary_mask))
    if area == 0 or area >= width * height * 0.98:
        raise PhotoAssetValidationError("Saved photo mask is empty or covers nearly the full image.")
    if not np.array_equal(mask_pixels, binary_mask.astype(np.uint8) * 255):
        raise PhotoAssetValidationError("Saved photo mask pixels do not match the recorded mask RLE.")

    ys, xs = np.where(binary_mask)
    x_min, x_max = int(xs.min()), int(xs.max()) + 1
    y_min, y_max = int(ys.min()), int(ys.max()) + 1
    expected_object = source_rgb[y_min:y_max, x_min:x_max]
    expected_alpha = binary_mask[y_min:y_max, x_min:x_max].astype(np.uint8) * 255
    if object_rgba.shape != (y_max - y_min, x_max - x_min, 4):
        raise PhotoAssetValidationError("Saved photo object crop dimensions do not match the mask bounds.")
    if not np.array_equal(object_rgba[..., :3], expected_object) or not np.array_equal(
        object_rgba[..., 3], expected_alpha
    ):
        raise PhotoAssetValidationError("Saved photo object crop pixels or alpha do not match the source mask.")


def _read_contained_asset(project_root: Path, relative_path: Any, label: str) -> bytes:
    if not isinstance(relative_path, str) or not relative_path.strip() or "\x00" in relative_path:
        raise PhotoAssetValidationError(f"Saved photo {label} path is missing or invalid.")
    normalized = relative_path.replace("\\", "/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(relative_path)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or any(part in ("", ".", "..") for part in posix.parts)
    ):
        raise PhotoAssetValidationError(f"Saved photo {label} path escapes the project directory.")

    candidate = project_root.joinpath(*posix.parts)
    current = project_root
    for part in posix.parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError as error:
            raise PhotoAssetValidationError(f"Saved photo {label} asset is missing.") from error
        if stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & _REPARSE_POINT_ATTRIBUTE):
            raise PhotoAssetValidationError(f"Saved photo {label} path contains a symlink or reparse point.")

    resolved = candidate.resolve(strict=True)
    try:
        resolved.relative_to(project_root)
    except ValueError as error:
        raise PhotoAssetValidationError(f"Saved photo {label} path escapes the project directory.") from error
    if not resolved.is_file():
        raise PhotoAssetValidationError(f"Saved photo {label} asset is not a file.")
    try:
        return resolved.read_bytes()
    except OSError as error:
        raise PhotoAssetValidationError(f"Saved photo {label} asset is not readable: {error}.") from error


def _decode_png(
    payload: bytes,
    label: str,
    mode: str,
    expected_size: tuple[int, int] | None = None,
) -> np.ndarray:
    try:
        with Image.open(BytesIO(payload)) as image:
            if image.format != "PNG" or image.mode != mode:
                raise PhotoAssetValidationError(f"Saved photo {label} is not a {mode} PNG.")
            width, height = image.size
            if width <= 0 or height <= 0 or width > _MAX_IMAGE_SIDE_PX or height > _MAX_IMAGE_SIDE_PX:
                raise PhotoAssetValidationError(f"Saved photo {label} dimensions are invalid.")
            if width * height > _MAX_IMAGE_PIXELS:
                raise PhotoAssetValidationError(f"Saved photo {label} exceeds the supported image size.")
            if expected_size is not None and image.size != expected_size:
                raise PhotoAssetValidationError(f"Saved photo {label} dimensions do not match provenance.")
            image.load()
            return np.asarray(image).copy()
    except (OSError, Image.DecompressionBombError) as error:
        raise PhotoAssetValidationError(f"Saved photo {label} PNG cannot be decoded: {error}.") from error


def _decode_rle(mask_rle: str, width: int, height: int) -> np.ndarray:
    match = re.fullmatch(r"(\d+),(\d+):([0-9]+(?:,[0-9]+)*)", mask_rle)
    if match is None or (int(match.group(1)), int(match.group(2))) != (height, width):
        raise PhotoAssetValidationError("Saved photo mask RLE is malformed or has incorrect dimensions.")
    counts = [int(item) for item in match.group(3).split(",")]
    total = width * height
    if len(counts) > total + 1 or any(count > total for count in counts) or sum(counts) != total:
        raise PhotoAssetValidationError("Saved photo mask RLE runs do not exactly cover the image.")
    flat = np.zeros(total, dtype=np.uint8)
    cursor = 0
    foreground = False
    for count in counts:
        end = cursor + count
        if foreground and count:
            flat[cursor:end] = 1
        cursor = end
        foreground = not foreground
    return flat.reshape((height, width), order="F")
