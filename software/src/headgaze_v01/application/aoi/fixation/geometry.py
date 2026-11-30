"""AOI-independent gaze uncertainty geometry for SAM point prompts.

The P4S/P7 spatial-support helpers shared by the weighted mapping stages live
in this module too, so stage code does not import the retired V2 core.
"""

from __future__ import annotations


import cv2
import numpy as np

from headgaze_v01 import native
from headgaze_v01.application.aoi._native_masks import is_native_mask


# ---------------------------------------------------------------------------
# Spatial Support Helpers (P4S and Phase 7N)
# ---------------------------------------------------------------------------

def compute_gaussian_gaze_probability_map(
    shape: tuple[int, int],
    gaze_xy: tuple[float, float],
    sigma_px: float,
) -> np.ndarray:
    H, W = shape
    gx, gy = gaze_xy
    y_coords, x_coords = np.ogrid[:H, :W]
    d2 = (x_coords - gx) ** 2 + (y_coords - gy) ** 2
    gmap = np.exp(-0.5 * d2 / max(sigma_px ** 2, 1e-6))
    total = gmap.sum()
    return gmap / total if total > 0 else gmap


def build_gaze_core_mask(
    shape: tuple[int, int],
    gaze_xy: tuple[float, float],
    core_radius_px: float,
) -> np.ndarray:
    H, W = shape
    gx, gy = gaze_xy
    y_coords, x_coords = np.ogrid[:H, :W]
    return ((x_coords - gx) ** 2 + (y_coords - gy) ** 2) <= (core_radius_px ** 2)


def compute_signed_mask_distance(
    gaze_xy: tuple[float, float],
    mask: np.ndarray,
    bbox: tuple[int, int, int, int],
) -> tuple[float, float, bool]:
    H, W = mask.shape[:2]
    gx, gy = int(round(gaze_xy[0])), int(round(gaze_xy[1]))
    inside = bool(mask[gy, gx]) if (0 <= gy < H and 0 <= gx < W) else False
    dist_map = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 3)
    dist_outside = float(dist_map[np.clip(gy, 0, H - 1), np.clip(gx, 0, W - 1)])
    if inside:
        dist_inside = float(cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)[gy, gx])
        return -dist_inside, dist_inside, True
    return dist_outside, dist_outside, False


def compute_mask_core_iou(mask: np.ndarray | None, core_mask: np.ndarray) -> float:
    return _compute_mask_core_iou_impl(mask, core_mask, use_native=True)


def _compute_mask_core_iou_numpy(mask: np.ndarray | None, core_mask: np.ndarray) -> float:
    """NumPy reference for :func:`compute_mask_core_iou`."""
    return _compute_mask_core_iou_impl(mask, core_mask, use_native=False)


def _compute_mask_core_iou_impl(
    mask: np.ndarray | None, core_mask: np.ndarray, *, use_native: bool
) -> float:
    if mask is None:
        return 0.0
    # Same-shape 2-D bool/uint8 pairs only: NumPy would broadcast other shapes.
    if (
        use_native
        and is_native_mask(mask)
        and is_native_mask(core_mask)
        and mask.shape == core_mask.shape
    ):
        counts = native.run("mask_iou_counts", (mask, core_mask), lambda: None)
        if counts is not None:
            inter, union = counts
            return float(inter / union) if union > 0 else 0.0
    inter = np.logical_and(mask, core_mask).sum()
    union = np.logical_or(mask, core_mask).sum()
    return float(inter / union) if union > 0 else 0.0
