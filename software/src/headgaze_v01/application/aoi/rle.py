"""RLE (Run-Length Encoding) codec for binary segmentation masks.

Each public function uses the ``hmet_native`` kernel when the input qualifies
(see :mod:`._native_masks`) and falls back to the NumPy reference otherwise.
"""

from __future__ import annotations

import numpy as np

from headgaze_v01 import native

from ._native_masks import is_native_mask

# Largest total pixel count decoded natively (268 MP, far above 8K video).
# Rust aborts the process on allocation failure, while NumPy raises a
# catchable MemoryError, so corrupt headers with huge dimensions stay on NumPy.
_NATIVE_MAX_TOTAL = 1 << 28


def encode_mask(mask: np.ndarray) -> str:
    """
    Encode 2D binary numpy uint8 / bool mask (H, W) into an RLE string.
    Order is column-major / Fortran-style for standard compatibility with COCO/RLE.
    Format: 'H,W:count0,count1,count2,...'
    """
    return _encode_mask_impl(mask, use_native=True)


def _encode_mask_numpy(mask: np.ndarray) -> str:
    """NumPy reference for :func:`encode_mask`."""
    return _encode_mask_impl(mask, use_native=False)


def _encode_mask_impl(mask: np.ndarray, *, use_native: bool) -> str:
    if mask is None or mask.size == 0:
        return "0,0:"

    if use_native and is_native_mask(mask):
        return native.run("rle_encode_mask", (mask,), lambda: _encode_mask_impl(mask, use_native=False))

    h, w = mask.shape[:2]
    # Flatten column-major
    pixels = (mask > 0).astype(np.uint8).flatten(order="F")

    # Calculate run lengths
    changes = np.diff(pixels)
    change_indices = np.where(changes != 0)[0] + 1
    run_lengths = np.diff(np.concatenate(([0], change_indices, [len(pixels)])))

    # If first pixel is 1, prepend 0 count for zeros
    counts = []
    if len(pixels) > 0 and pixels[0] == 1:
        counts.append(0)
    counts.extend(run_lengths.tolist())

    counts_str = ",".join(str(c) for c in counts)
    return f"{h},{w}:{counts_str}"


def decode_mask(rle_str: str) -> np.ndarray:
    """
    Decode RLE string back to 2D binary numpy uint8 mask (H, W).
    """
    return _decode_mask_impl(rle_str, use_native=True)


def _decode_mask_numpy(rle_str: str) -> np.ndarray:
    """NumPy reference for :func:`decode_mask`."""
    return _decode_mask_impl(rle_str, use_native=False)


def _decode_mask_impl(rle_str: str, *, use_native: bool) -> np.ndarray:
    if not rle_str or ":" not in rle_str:
        return np.zeros((0, 0), dtype=np.uint8)

    dim_part, count_part = rle_str.split(":", 1)
    if not dim_part:
        return np.zeros((0, 0), dtype=np.uint8)

    h, w = (int(x) for x in dim_part.split(","))
    if h == 0 or w == 0:
        return np.zeros((h, w), dtype=np.uint8)

    if not count_part.strip():
        return np.zeros((h, w), dtype=np.uint8)

    total_pixels = h * w

    flat = None
    if use_native and 0 < h and 0 < w and total_pixels <= _NATIVE_MAX_TOTAL:
        # None means "not representable natively" (or kernel missing): use NumPy below.
        flat = native.run("rle_decode_counts", (count_part, total_pixels), lambda: None)
    if flat is None:
        flat = _decode_counts_numpy(count_part, total_pixels)

    return flat.reshape((h, w), order="F")


def _decode_counts_numpy(count_part: str, total_pixels: int) -> np.ndarray:
    """Flat column-major buffer from the count part (NumPy reference loop)."""
    counts = [int(c) for c in count_part.split(",") if c.strip()]

    flat = np.zeros(total_pixels, dtype=np.uint8)
    curr_idx = 0
    val = 0

    for count in counts:
        if count > 0:
            flat[curr_idx : curr_idx + count] = val
            curr_idx += count
        val = 1 - val

    return flat
