"""RLE (Run-Length Encoding) codec for binary segmentation masks."""

from __future__ import annotations

import numpy as np


def encode_mask(mask: np.ndarray) -> str:
    """
    Encode 2D binary numpy uint8 / bool mask (H, W) into an RLE string.
    Order is column-major / Fortran-style for standard compatibility with COCO/RLE.
    Format: 'H,W:count0,count1,count2,...'
    """
    if mask is None or mask.size == 0:
        return "0,0:"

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

    counts = [int(c) for c in count_part.split(",") if c.strip()]
    total_pixels = h * w

    flat = np.zeros(total_pixels, dtype=np.uint8)
    curr_idx = 0
    val = 0

    for count in counts:
        if count > 0:
            flat[curr_idx : curr_idx + count] = val
            curr_idx += count
        val = 1 - val

    return flat.reshape((h, w), order="F")
