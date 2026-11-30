"""Core geometry summary for RLE-encoded AOI masks.

The app bridge consumes plain numbers from here instead of decoding masks and
running geometry kernels itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from headgaze_v01.application.aoi.geometry import mask_area, mask_to_bbox, mask_to_centroid
from headgaze_v01.application.aoi.rle import decode_mask


@dataclass(frozen=True)
class RleMaskGeometry:
    """Dimensions and geometry of one decoded RLE mask.

    ``width``/``height`` are 0 when the decoded array is not 2-D.  ``bbox`` and
    ``centroid`` are ``None`` for an empty mask.
    """

    width: int
    height: int
    area: int
    bbox: Optional[tuple]
    centroid: Optional[tuple[float, float]]


def describe_rle_mask(mask_rle: str) -> RleMaskGeometry:
    """Decode an RLE mask and return its size, area, bounding box and centroid."""
    mask = decode_mask(mask_rle)
    return RleMaskGeometry(
        width=int(mask.shape[1]) if mask.ndim == 2 else 0,
        height=int(mask.shape[0]) if mask.ndim == 2 else 0,
        area=mask_area(mask),
        bbox=mask_to_bbox(mask) if mask.size else None,
        centroid=mask_to_centroid(mask) if mask.size else None,
    )
