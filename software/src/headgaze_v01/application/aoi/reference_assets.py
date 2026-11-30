"""Shared reference asset builders for AOI references.

Core-side helpers that build the companion assets persisted with an AOI
reference (``source.png``, ``mask.png``, ``object.png`` semantics).  The video
frame adapter and the photo AOI pipeline both use them so they produce
identical assets.  The module is pure NumPy + stdlib; the only optional
dependency is an OpenCV/SciPy fallback for fragment counting.  No Qt and no
app-layer imports.
"""

from __future__ import annotations

import struct
import zlib
from typing import Optional

import numpy as np

# The project RLE codec is column-major (Fortran order): ``"H,W:c0,c1,..."``
# with alternating background/foreground run lengths over the flattened mask
# and a possible leading zero run when the first pixel is foreground.  This
# mirrors the engine codec contract without importing the engine.


def decode_rle_mask(mask_rle: str, width: int, height: int) -> np.ndarray:
    """Decode the project column-major RLE string into a uint8 mask."""
    if not mask_rle or width <= 0 or height <= 0 or ":" not in mask_rle:
        raise ValueError("The mask RLE payload is empty or malformed.")
    dim_part, counts_text = mask_rle.split(":", 1)
    try:
        header_height, header_width = (int(item) for item in dim_part.split(","))
        raw_counts = counts_text.split(",")
        if not raw_counts or any(not item.strip() for item in raw_counts):
            raise ValueError("empty run")
        counts = [int(item.strip()) for item in raw_counts]
    except ValueError as error:
        raise ValueError("The mask RLE payload is malformed.") from error
    if (header_height, header_width) != (int(height), int(width)):
        raise ValueError("The mask RLE dimensions do not match the supplied mask size.")
    expected = int(height) * int(width)
    if any(count < 0 for count in counts):
        raise ValueError("The mask RLE runs cannot be negative.")
    mask = np.zeros(expected, dtype=np.uint8)
    cursor = 0
    value = 0
    for count in counts:
        if cursor + count > expected:
            raise ValueError("The mask RLE runs exceed the supplied mask size.")
        if count > 0:
            mask[cursor : cursor + count] = value
            cursor += count
        value = 1 - value
    if cursor != expected:
        raise ValueError("The mask RLE runs do not cover the full mask.")
    return mask.reshape((height, width), order="F")


def encode_png_array(image: np.ndarray, color_type: int) -> bytes:
    """Encode an 8-bit grayscale/RGB/RGBA array as a dependency-free PNG."""
    image = np.asarray(image, dtype=np.uint8)
    channels = {0: 1, 2: 3, 6: 4}
    expected_channels = channels.get(color_type)
    if expected_channels is None:
        raise ValueError(f"Unsupported PNG color type: {color_type}")
    if image.ndim == 2 and expected_channels == 1:
        image = image[..., np.newaxis]
    if image.ndim != 3 or image.shape[2] != expected_channels:
        raise ValueError("AOI asset has an invalid image shape for its PNG color type.")
    height, width, _ = image.shape
    raw = b"".join(b"\x00" + image[row].tobytes() for row in range(height))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return signature + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def encode_png_rgb(image_rgb: np.ndarray) -> bytes:
    """Encode an RGB uint8 image as a dependency-free PNG."""
    image = np.asarray(image_rgb, dtype=np.uint8)
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("AOI reference frame must have shape (height, width, 3).")
    return encode_png_array(image, color_type=2)


def build_reference_assets(
    image_rgb: np.ndarray,
    mask_rle: Optional[str],
    allow_legacy_full_frame: bool = False,
) -> tuple[dict[str, bytes], tuple[int, int, int, int]]:
    """Build the companion assets persisted with an AOI reference.

    Returns ``({"object.png", "mask.png"}, bbox)`` where the object crop is
    RGBA with the mask as alpha and the mask is a 0/255 grayscale PNG.  The
    bbox is ``(x, y, width, height)`` in source-image pixels.
    """
    image = np.asarray(image_rgb, dtype=np.uint8)
    if image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("AOI reference frame must have shape (height, width, 3).")
    if not mask_rle:
        raise ValueError("A SAM mask is required before saving an AOI reference.")

    height, width = image.shape[:2]
    mask = decode_rle_mask(mask_rle, width, height)
    positive_y, positive_x = np.where(mask > 0)
    if positive_y.size == 0:
        if allow_legacy_full_frame:
            # Older adapter callers supplied a compact placeholder such as
            # ``H,W:HW`` without mask dimensions on the DTO.  Preserve that
            # compatibility path; the photo pipeline never passes it.
            mask = np.ones((height, width), dtype=np.uint8)
            positive_y, positive_x = np.where(mask > 0)
        else:
            raise ValueError("The SAM mask is empty; refine the object before saving.")

    x_min = int(np.min(positive_x))
    y_min = int(np.min(positive_y))
    x_max = int(np.max(positive_x)) + 1
    y_max = int(np.max(positive_y)) + 1
    object_rgb = image[y_min:y_max, x_min:x_max]
    object_alpha = (mask[y_min:y_max, x_min:x_max] > 0).astype(np.uint8) * 255
    object_rgba = np.concatenate((object_rgb, object_alpha[..., np.newaxis]), axis=2)
    mask_image = (mask > 0).astype(np.uint8) * 255
    bbox = (x_min, y_min, x_max - x_min, y_max - y_min)
    return {
        "object.png": encode_png_array(object_rgba, color_type=6),
        "mask.png": encode_png_array(mask_image, color_type=0),
    }, bbox


def mask_array_fragment_stats(mask: np.ndarray) -> tuple[int, float]:
    """Compute 8-connected fragments and coverage from an already decoded mask."""
    mask = np.asarray(mask, dtype=np.uint8)
    if mask.ndim != 2:
        raise ValueError("A decoded mask must be a two-dimensional array.")
    total = int(mask.size)
    if total == 0:
        return 0, 0.0
    positive = int(np.count_nonzero(mask))
    if positive == 0:
        return 0, 0.0

    try:
        import cv2

        component_count, _labels = cv2.connectedComponents(
            np.ascontiguousarray(mask), connectivity=8
        )
        fragments = max(0, int(component_count) - 1)
    except ImportError:
        try:
            from scipy import ndimage

            structure = np.ones((3, 3), dtype=np.uint8)
            _labels, fragments = ndimage.label(mask, structure=structure)
            fragments = int(fragments)
        except ImportError as error:
            raise RuntimeError(
                "8-connected mask validation requires the configured OpenCV or SciPy runtime."
            ) from error
    return fragments, positive / total
