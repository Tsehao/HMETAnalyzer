"""Geometry derivation utilities for binary segmentation masks.

``mask_to_bbox`` and ``mask_area`` use the ``mask_bbox_area`` kernel when the
mask qualifies (see :mod:`._native_masks`); ``mask_to_centroid`` and
``polygon_to_mask`` stay NumPy-only.
"""

from __future__ import annotations

from typing import Optional, Sequence
import numpy as np

from headgaze_v01 import native

from ._native_masks import is_native_mask


def _native_bbox_area(mask: np.ndarray) -> Optional[tuple[int, int, int, int, int]]:
    """``(x_min, y_min, x_max, y_max, area)``, or ``None`` when the kernel is not used."""
    if not is_native_mask(mask):
        return None
    return native.run("mask_bbox_area", (mask,), lambda: None)


def mask_to_bbox(mask: np.ndarray) -> tuple[Optional[int], Optional[int], Optional[int], Optional[int]]:
    """
    Compute (x, y, w, h) bounding box of binary mask.
    Returns (None, None, None, None) if mask has no positive pixels.
    """
    return _mask_to_bbox_impl(mask, use_native=True)


def _mask_to_bbox_numpy(mask: np.ndarray) -> tuple[Optional[int], Optional[int], Optional[int], Optional[int]]:
    """NumPy reference for :func:`mask_to_bbox`."""
    return _mask_to_bbox_impl(mask, use_native=False)


def _mask_to_bbox_impl(mask: np.ndarray, *, use_native: bool):
    if mask is None or mask.size == 0:
        return (None, None, None, None)

    native_res = _native_bbox_area(mask) if use_native else None
    if native_res is not None:
        x_min, y_min, x_max, y_max, _ = native_res
        if x_min < 0:
            return (None, None, None, None)
        return (x_min, y_min, x_max - x_min + 1, y_max - y_min + 1)

    pos = np.where(mask > 0)
    if len(pos[0]) == 0:
        return (None, None, None, None)

    y_min, y_max = int(np.min(pos[0])), int(np.max(pos[0]))
    x_min, x_max = int(np.min(pos[1])), int(np.max(pos[1]))

    return (x_min, y_min, x_max - x_min + 1, y_max - y_min + 1)


def mask_to_centroid(mask: np.ndarray) -> tuple[Optional[float], Optional[float]]:
    """
    Compute (centroid_x, centroid_y) center of mass of binary mask.
    Returns (None, None) if empty.
    """
    if mask is None or mask.size == 0:
        return (None, None)

    pos = np.where(mask > 0)
    if len(pos[0]) == 0:
        return (None, None)

    mean_y = float(np.mean(pos[0]))
    mean_x = float(np.mean(pos[1]))

    return (mean_x, mean_y)


def mask_area(mask: np.ndarray) -> int:
    """Compute total pixel area of binary mask."""
    return _mask_area_impl(mask, use_native=True)


def _mask_area_numpy(mask: np.ndarray) -> int:
    """NumPy reference for :func:`mask_area`."""
    return _mask_area_impl(mask, use_native=False)


def _mask_area_impl(mask: np.ndarray, *, use_native: bool) -> int:
    if mask is None or mask.size == 0:
        return 0
    native_res = _native_bbox_area(mask) if use_native else None
    if native_res is not None:
        return int(native_res[4])
    return int(np.sum(mask > 0))


def polygon_to_mask(points: Sequence[tuple[float, float]], width: int, height: int) -> np.ndarray:
    """
    Convert a sequence of (x, y) vertices into a binary mask of shape (height, width).
    Uses scanline / polygon fill.
    """
    mask = np.zeros((height, width), dtype=np.uint8)
    if not points or len(points) < 3:
        return mask

    # Use PIL or cv2 for fast drawing if available, otherwise pure numpy / matplotlib path
    try:
        from PIL import Image, ImageDraw
        img = Image.new("L", (width, height), 0)
        draw = ImageDraw.Draw(img)
        poly = [(float(p[0]), float(p[1])) for p in points]
        draw.polygon(poly, outline=1, fill=1)
        return np.array(img, dtype=np.uint8)
    except ImportError:
        # Fallback matplotlib
        from matplotlib.path import Path
        poly_path = Path(points)
        y, x = np.mgrid[:height, :width]
        coords = np.vstack((x.flatten(), y.flatten())).T
        grid = poly_path.contains_points(coords)
        return grid.reshape((height, width)).astype(np.uint8)
