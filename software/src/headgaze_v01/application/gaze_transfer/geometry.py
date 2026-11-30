"""Pure local transform and gaze-transfer geometry helpers."""

from __future__ import annotations

import math
from typing import (
    Iterable,
    Optional,
)
import cv2
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer._shared import safe_float
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    CorrespondenceSet,
    LocalTransfer,
)


# ---------------------------------------------------------------------------
# Local transfer and video helpers
# ---------------------------------------------------------------------------


def _transfer_gaze_local_radius(
    gaze_xy: np.ndarray,
    correspondences: CorrespondenceSet,
    config: Config,
    radius: float,
) -> LocalTransfer:
    gaze_uv = np.asarray(gaze_xy, dtype=np.float32)
    # This function receives pixel coordinates in the scene frame.  Convert
    # using the normalized coordinate system required by the roadmap.
    scene_size = np.array(
        [correspondences.scene_transform.original_width, correspondences.scene_transform.original_height],
        dtype=np.float32,
    )
    gaze_uv = gaze_uv / scene_size
    distances = np.linalg.norm(correspondences.scene_uv - gaze_uv[None, :], axis=1)
    nearby = np.flatnonzero(distances <= radius)
    if len(nearby) == 0:
        return LocalTransfer(nearest_match_distance=float(np.nanmin(distances)) if len(distances) else float("nan"))

    order = nearby[np.argsort(distances[nearby])]
    selected = order[: config.local_match_k]
    selected_distances = distances[selected]
    selected_scene = correspondences.scene_uv[selected]
    selected_action = correspondences.action_uv[selected]
    selected_conf = correspondences.confidence_norm[selected]
    nearest = float(selected_distances[0])

    # Local affine is the primary mapping.  The threshold is in normalized
    # coordinates and intentionally local; no global homography is fitted.
    if len(selected) >= config.min_local_matches:
        try:
            affine, mask = cv2.estimateAffine2D(
                selected_scene.astype(np.float32),
                selected_action.astype(np.float32),
                method=cv2.RANSAC,
                ransacReprojThreshold=0.025,
                maxIters=5000,
                confidence=0.99,
                refineIters=10,
            )
        except cv2.error:
            affine, mask = None, None
        if affine is not None and mask is not None:
            inlier_mask = mask.reshape(-1).astype(bool)
            inlier_count = int(inlier_mask.sum())
            if (
                inlier_count >= 4
                and _non_degenerate_support(selected_scene[inlier_mask])
                and _non_degenerate_support(selected_action[inlier_mask])
                and _transform_well_conditioned(affine, selected_scene[inlier_mask], homography=False)
            ):
                pred_uv = cv2.transform(gaze_uv.reshape(1, 1, 2), affine).reshape(2)
                residual = np.linalg.norm(
                    cv2.transform(selected_scene[inlier_mask].reshape(1, -1, 2), affine).reshape(-1, 2)
                    - selected_action[inlier_mask],
                    axis=1,
                )
                residual_norm = float(np.median(residual)) if len(residual) else float("nan")
                mean_conf = float(np.mean(selected_conf[inlier_mask])) if inlier_count else 0.0
                coverage = min(1.0, inlier_count / max(config.min_local_matches, 1))
                geometry = math.exp(-residual_norm / 0.05) if np.isfinite(residual_norm) else 0.0
                match_confidence = float(mean_conf * coverage * geometry)
                action_size = np.array(
                    [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                    dtype=np.float32,
                )
                action_xy = pred_uv * action_size
                inside = bool(
                    np.isfinite(action_xy).all()
                    and 0 <= action_xy[0] < action_size[0]
                    and 0 <= action_xy[1] < action_size[1]
                )
                if inside:
                    return LocalTransfer(
                        action_xy=action_xy.astype(np.float32),
                        valid=bool(match_confidence >= config.min_mast3r_conf),
                        method="affine",
                        match_confidence=match_confidence,
                        local_match_count=int(len(selected)),
                        local_inlier_count=inlier_count,
                        local_residual_norm=residual_norm,
                        nearest_match_distance=nearest,
                    transform_model="affine",
                    transform_matrix=np.asarray(affine, dtype=np.float32),
                    )

    # A projective transform is useful when a locally planar region changes
    # perspective. It is fitted only from the bounded support around this
    # individual gaze sample; no fixation-wide or global homography is reused.
    homography: Optional[np.ndarray] = None
    homography_mask: Optional[np.ndarray] = None
    if len(selected) >= max(int(config.local_homography_min_controls), 4) and _non_degenerate_support(selected_scene):
        try:
            homography, homography_mask = cv2.findHomography(
                selected_scene.astype(np.float32),
                selected_action.astype(np.float32),
                method=cv2.RANSAC,
                ransacReprojThreshold=float(config.local_homography_ransac_threshold_norm),
                maxIters=1000,
                confidence=0.99,
            )
        except cv2.error:
            homography, homography_mask = None, None
    if homography is not None and homography_mask is not None and np.isfinite(homography).all():
        inlier_mask = homography_mask.reshape(-1).astype(bool)
        inlier_count = int(inlier_mask.sum())
        if (
            inlier_count >= int(config.local_homography_min_inliers)
            and _non_degenerate_support(selected_scene[inlier_mask])
            and _non_degenerate_support(selected_action[inlier_mask])
            and _transform_well_conditioned(homography, selected_scene[inlier_mask], homography=True)
        ):
            projected = cv2.perspectiveTransform(
                selected_scene[inlier_mask].reshape(1, -1, 2), homography
            ).reshape(-1, 2)
            residual = np.linalg.norm(projected - selected_action[inlier_mask], axis=1)
            residual_norm = float(np.median(residual)) if len(residual) else float("nan")
            mean_conf = float(np.mean(selected_conf[inlier_mask])) if inlier_count else 0.0
            coverage = min(1.0, inlier_count / max(int(config.min_local_matches), 1))
            geometry = math.exp(-residual_norm / 0.05) if np.isfinite(residual_norm) else 0.0
            match_confidence = float(mean_conf * coverage * geometry)
            action_size = np.array(
                [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                dtype=np.float32,
            )
            if str(config.mapping_mode) in {"samplewise_mast3r", "keyframe_mast3r", "visual_control_cotracker"}:
                action_xy = apply_normalized_transform_to_samples(
                    gaze_uv,
                    homography,
                    tuple(int(value) for value in action_size),
                    homography=True,
                ).reshape(2)
                if not np.isfinite(action_xy).all():
                    return LocalTransfer(
                        local_match_count=int(len(selected)),
                        local_inlier_count=inlier_count,
                        local_residual_norm=residual_norm,
                        nearest_match_distance=nearest,
                        transform_model="homography",
                        transform_matrix=np.asarray(homography, dtype=np.float32),
                    )
            else:
                pred_uv = cv2.perspectiveTransform(gaze_uv.reshape(1, 1, 2), homography).reshape(2)
                action_xy = pred_uv * action_size
            inside = bool(
                np.isfinite(action_xy).all()
                and 0 <= action_xy[0] < action_size[0]
                and 0 <= action_xy[1] < action_size[1]
            )
            if inside:
                return LocalTransfer(
                    action_xy=action_xy.astype(np.float32),
                    valid=bool(match_confidence >= config.min_mast3r_conf),
                    method="homography",
                    match_confidence=match_confidence,
                    local_match_count=int(len(selected)),
                    local_inlier_count=inlier_count,
                    local_residual_norm=residual_norm,
                    nearest_match_distance=nearest,
                    transform_model="homography",
                    transform_matrix=np.asarray(homography, dtype=np.float32),
                )

    # Weighted KNN fallback.  It is deliberately allowed with at least three
    # nearby matches, but remains subject to the same confidence threshold.
    if len(selected) >= 3:
        weights = selected_conf / (selected_distances + 1e-4)
        weights = np.where(np.isfinite(weights) & (weights > 0), weights, 0.0)
        if float(weights.sum()) > 0:
            displacement = np.sum(weights[:, None] * (selected_action - selected_scene), axis=0) / weights.sum()
            pred_uv = gaze_uv + displacement
            action_size = np.array(
                [correspondences.action_transform.original_width, correspondences.action_transform.original_height],
                dtype=np.float32,
            )
            action_xy = pred_uv * action_size
            mean_conf = float(np.average(selected_conf, weights=weights))
            count_factor = min(1.0, len(selected) / max(config.min_local_matches, 1))
            proximity = math.exp(-nearest / max(radius, 1e-6))
            match_confidence = float(mean_conf * count_factor * proximity)
            inside = bool(
                np.isfinite(action_xy).all()
                and 0 <= action_xy[0] < action_size[0]
                and 0 <= action_xy[1] < action_size[1]
            )
            if inside:
                return LocalTransfer(
                    action_xy=action_xy.astype(np.float32),
                    valid=bool(match_confidence >= config.min_mast3r_conf),
                    method="knn",
                    match_confidence=match_confidence,
                    local_match_count=int(len(selected)),
                    local_inlier_count=0,
                    local_residual_norm=float("nan"),
                    nearest_match_distance=nearest,
                    transform_model="weighted_knn",
                )

    return LocalTransfer(
        local_match_count=int(len(selected)),
        local_inlier_count=0,
        nearest_match_distance=nearest,
    )


def transfer_gaze_local(gaze_xy: np.ndarray, correspondences: CorrespondenceSet, config: Config) -> LocalTransfer:
    """Transfer one gaze point with bounded, adaptive local-support radii."""
    radii = [float(config.local_match_radius)]
    radii.extend(float(value) for value in config.local_match_radii)
    radii = sorted({value for value in radii if math.isfinite(value) and value > 0})
    best: Optional[LocalTransfer] = None
    for radius in radii:
        transfer = _transfer_gaze_local_radius(gaze_xy, correspondences, config, radius)
        transfer.local_match_radius_used = radius
        if best is None:
            best = transfer
        else:
            transfer_score = (
                int(transfer.valid),
                int(transfer.local_inlier_count),
                int(transfer.local_match_count),
                safe_float(transfer.match_confidence) if math.isfinite(safe_float(transfer.match_confidence)) else -float("inf"),
            )
            best_score = (
                int(best.valid),
                int(best.local_inlier_count),
                int(best.local_match_count),
                safe_float(best.match_confidence) if math.isfinite(safe_float(best.match_confidence)) else -float("inf"),
            )
            if transfer_score > best_score:
                best = transfer
        if transfer.valid:
            return transfer
    return best if best is not None else LocalTransfer()


def _local_control_indices(
    scene_gaze_xy: np.ndarray,
    mapped_mask: np.ndarray,
    mapping_source: Iterable[str],
    target_index: int,
    scene_size: tuple[int, int],
    radius_norm: float,
) -> np.ndarray:
    """Return reliable, local, non-repair controls for one target sample."""
    scene_gaze_xy = np.asarray(scene_gaze_xy, dtype=np.float64)
    mapped_mask = np.asarray(mapped_mask, dtype=bool)
    sources = np.asarray(list(mapping_source), dtype=object)
    if len(scene_gaze_xy) != len(mapped_mask) or len(sources) != len(mapped_mask):
        return np.asarray([], dtype=np.int64)
    if target_index < 0 or target_index >= len(scene_gaze_xy) or not np.isfinite(scene_gaze_xy[target_index]).all():
        return np.asarray([], dtype=np.int64)
    eligible = mapped_mask & np.isfinite(scene_gaze_xy).all(axis=1)
    eligible &= np.asarray([not str(value).endswith("REPAIR") for value in sources], dtype=bool)
    indices = np.flatnonzero(eligible)
    if len(indices) == 0:
        return np.asarray([], dtype=np.int64)
    scene_size_array = np.asarray(scene_size, dtype=np.float64)
    distances = np.linalg.norm((scene_gaze_xy[indices] - scene_gaze_xy[target_index]) / scene_size_array, axis=1)
    return indices[distances <= max(float(radius_norm), 0.0)]


def _non_degenerate_support(points: np.ndarray) -> bool:
    """Require 2-D support before fitting a local geometric transform."""
    points = np.asarray(points, dtype=np.float64)
    if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
        return False
    centered = points - np.mean(points, axis=0, keepdims=True)
    if np.linalg.matrix_rank(centered, tol=1e-7) < 2:
        return False
    hull = cv2.convexHull(points.astype(np.float32))
    return bool(len(hull) >= 3 and cv2.contourArea(hull) > 1e-6)


def _transform_well_conditioned(
    transform: np.ndarray,
    points_uv: np.ndarray,
    *,
    homography: bool,
) -> bool:
    """Reject collapsed, singular, or locally explosive normalized maps."""
    matrix = np.asarray(transform, dtype=np.float64)
    points = np.asarray(points_uv, dtype=np.float64).reshape(-1, 2)
    if not np.isfinite(matrix).all() or not _non_degenerate_support(points):
        return False
    if not homography:
        if matrix.shape != (2, 3):
            return False
        jacobian = matrix[:, :2]
    else:
        if matrix.shape != (3, 3):
            return False
        homogeneous = np.column_stack((points, np.ones(len(points), dtype=np.float64))) @ matrix.T
        denominator = homogeneous[:, 2]
        if (
            not np.isfinite(denominator).all()
            or np.any(np.abs(denominator) < 1e-6)
            or np.any(np.sign(denominator) != np.sign(denominator[0]))
        ):
            return False
        center = np.mean(points, axis=0)
        epsilon = 1e-4
        probe = np.asarray(
            [center, center + [epsilon, 0.0], center + [0.0, epsilon]],
            dtype=np.float64,
        )
        projected_h = np.column_stack((probe, np.ones(len(probe)))) @ matrix.T
        den = projected_h[:, 2]
        if not np.isfinite(den).all() or np.any(np.abs(den) < 1e-6):
            return False
        projected = projected_h[:, :2] / den[:, None]
        jacobian = np.column_stack(
            ((projected[1] - projected[0]) / epsilon, (projected[2] - projected[0]) / epsilon)
        )
    if not np.isfinite(jacobian).all() or abs(float(np.linalg.det(jacobian))) < 1e-6:
        return False
    singular_values = np.linalg.svd(jacobian, compute_uv=False)
    return bool(
        len(singular_values) == 2
        and float(singular_values.min()) >= 0.02
        and float(singular_values.max()) <= 50.0
    )


def _fit_local_affine(
    scene_points: np.ndarray,
    action_points: np.ndarray,
    config: Config,
) -> tuple[Optional[np.ndarray], int, float]:
    """Fit a guarded normalized local affine transform."""
    if len(scene_points) < max(int(config.local_affine_min_controls), 3) or not _non_degenerate_support(scene_points):
        return None, 0, float("nan")
    try:
        affine, mask = cv2.estimateAffine2D(
            np.asarray(scene_points, dtype=np.float32),
            np.asarray(action_points, dtype=np.float32),
            method=cv2.RANSAC,
            ransacReprojThreshold=float(config.local_affine_max_residual_norm),
            maxIters=3000,
            confidence=0.99,
            refineIters=10,
        )
    except cv2.error:
        return None, 0, float("nan")
    if affine is None or mask is None:
        return None, 0, float("nan")
    inliers = mask.reshape(-1).astype(bool)
    inlier_count = int(inliers.sum())
    if inlier_count < max(3, int(config.local_affine_min_controls) - 1):
        return None, inlier_count, float("nan")
    predicted = cv2.transform(np.asarray(scene_points[inliers], dtype=np.float32).reshape(1, -1, 2), affine).reshape(-1, 2)
    residual = np.linalg.norm(predicted - np.asarray(action_points[inliers], dtype=np.float32), axis=1)
    residual_norm = float(np.median(residual)) if len(residual) else float("nan")
    if not np.isfinite(residual_norm) or residual_norm > float(config.local_affine_max_residual_norm):
        return None, inlier_count, residual_norm
    # A rank-deficient set of gaze controls is not a meaningful local affine.
    if not _non_degenerate_support(scene_points[inliers]) or not _non_degenerate_support(action_points[inliers]):
        return None, inlier_count, residual_norm
    return np.asarray(affine, dtype=np.float32), inlier_count, residual_norm


def _fit_local_homography(
    scene_points: np.ndarray,
    action_points: np.ndarray,
    config: Config,
) -> tuple[Optional[np.ndarray], int, float]:
    """Fit a strictly local RANSAC homography with support/QC guards."""
    if len(scene_points) < max(int(config.local_homography_min_controls), 4) or not _non_degenerate_support(scene_points):
        return None, 0, float("nan")
    try:
        homography, mask = cv2.findHomography(
            np.asarray(scene_points, dtype=np.float32),
            np.asarray(action_points, dtype=np.float32),
            method=cv2.RANSAC,
            ransacReprojThreshold=float(config.local_homography_ransac_threshold_norm),
            maxIters=3000,
            confidence=0.99,
        )
    except cv2.error:
        return None, 0, float("nan")
    if homography is None or mask is None or not np.isfinite(homography).all():
        return None, 0, float("nan")
    inliers = mask.reshape(-1).astype(bool)
    inlier_count = int(inliers.sum())
    if inlier_count < int(config.local_homography_min_inliers):
        return None, inlier_count, float("nan")
    projected = cv2.perspectiveTransform(
        np.asarray(scene_points[inliers], dtype=np.float32).reshape(1, -1, 2),
        homography,
    ).reshape(-1, 2)
    residual = np.linalg.norm(projected - np.asarray(action_points[inliers], dtype=np.float32), axis=1)
    residual_norm = float(np.median(residual)) if len(residual) else float("nan")
    if not np.isfinite(residual_norm) or residual_norm > float(config.local_homography_max_residual_norm):
        return None, inlier_count, residual_norm
    if not _non_degenerate_support(scene_points[inliers]) or not _non_degenerate_support(action_points[inliers]):
        return None, inlier_count, residual_norm
    return np.asarray(homography, dtype=np.float32), inlier_count, residual_norm


def apply_normalized_transform_to_samples(
    scene_points_uv: np.ndarray,
    transform: np.ndarray,
    action_size: tuple[int, int],
    *,
    homography: bool = False,
) -> np.ndarray:
    """Apply one normalized frame transform independently to every gaze point.

    The input can contain any number of samples from the same source frame.
    Invalid transforms and predictions outside the external image remain NaN.
    """
    points = np.asarray(scene_points_uv, dtype=np.float32)
    original_shape = points.shape
    if points.ndim == 1:
        points = points.reshape(1, 2)
    else:
        points = points.reshape(-1, 2)
    matrix = np.asarray(transform, dtype=np.float32)
    expected_shape = (3, 3) if homography else (2, 3)
    output = np.full((len(points), 2), np.nan, dtype=np.float32)
    if matrix.shape != expected_shape or not np.isfinite(matrix).all():
        return output.reshape(original_shape)
    finite = np.isfinite(points).all(axis=1)
    if finite.any():
        if homography:
            homogeneous = np.column_stack((points[finite], np.ones(int(finite.sum()), dtype=np.float32))) @ matrix.T
            denominator = homogeneous[:, 2]
            projected = np.full((len(homogeneous), 2), np.nan, dtype=np.float32)
            denominator_ok = np.isfinite(denominator) & (np.abs(denominator) >= 1e-6)
            # Reject a local horizon crossing around a gaze point. OpenCV's
            # perspectiveTransform can return a finite zero-like value when
            # the homogeneous denominator is exactly zero.
            finite_points = points[finite]
            neighborhood_offsets = np.asarray(
                [
                    [0.0, 0.0],
                    [0.02, 0.0],
                    [-0.02, 0.0],
                    [0.0, 0.02],
                    [0.0, -0.02],
                    [0.02, 0.02],
                    [0.02, -0.02],
                    [-0.02, 0.02],
                    [-0.02, -0.02],
                ],
                dtype=np.float32,
            )
            neighborhood = finite_points[:, None, :] + neighborhood_offsets[None, :, :]
            neighborhood_h = np.concatenate(
                (neighborhood, np.ones((*neighborhood.shape[:2], 1), dtype=np.float32)), axis=2
            ) @ matrix.T
            neighborhood_denominator = neighborhood_h[..., 2]
            neighborhood_safe = (
                np.isfinite(neighborhood_denominator).all(axis=1)
                & (np.abs(neighborhood_denominator) >= 1e-6).all(axis=1)
                & (
                    np.sign(neighborhood_denominator)
                    == np.sign(neighborhood_denominator[:, :1])
                ).all(axis=1)
            )
            denominator_ok &= neighborhood_safe
            projected[denominator_ok] = homogeneous[denominator_ok, :2] / denominator[denominator_ok, None]
        else:
            try:
                projected = cv2.transform(points[finite].reshape(1, -1, 2), matrix).reshape(-1, 2)
            except cv2.error:
                return output.reshape(original_shape)
        pixel_size = np.asarray(action_size, dtype=np.float32).reshape(2)
        projected *= pixel_size
        inside = (
            np.isfinite(projected).all(axis=1)
            & (projected[:, 0] >= 0)
            & (projected[:, 0] < pixel_size[0])
            & (projected[:, 1] >= 0)
            & (projected[:, 1] < pixel_size[1])
        )
        finite_indices = np.flatnonzero(finite)
        output[finite_indices[inside]] = projected[inside]
    return output.reshape(original_shape)


def samplewise_transform_refresh_reason(
    *,
    previous_fixation_id: Optional[int],
    fixation_id: int,
    scene_stable: bool,
    action_stable: bool,
    support_count: int,
    minimum_support: int,
    occluded: bool = False,
    geometry_ok: bool = True,
) -> str:
    """Explain why a prior paired-view transform cannot be reused."""
    if previous_fixation_id is None or int(previous_fixation_id) != int(fixation_id):
        return "fixation_boundary"
    if not scene_stable or not action_stable:
        return "motion_qc"
    if occluded:
        return "occlusion"
    if int(support_count) < max(int(minimum_support), 1):
        return "poor_support"
    if not geometry_ok:
        return "geometry_error"
    return "stable_views"


def _predict_local_transform(
    scene_point: np.ndarray,
    action_size: tuple[int, int],
    transform: np.ndarray,
    *,
    homography: bool,
) -> Optional[np.ndarray]:
    """Apply a normalized local transform and enforce action bounds."""
    point = np.asarray(scene_point, dtype=np.float32).reshape(1, 1, 2)
    try:
        if homography:
            predicted = cv2.perspectiveTransform(point, transform).reshape(2)
        else:
            predicted = cv2.transform(point, transform).reshape(2)
    except cv2.error:
        return None
    if not np.isfinite(predicted).all():
        return None
    action_width, action_height = [float(value) for value in action_size]
    if not (0.0 <= float(predicted[0]) < 1.0 and 0.0 <= float(predicted[1]) < 1.0):
        return None
    return (predicted * np.asarray([action_width, action_height], dtype=np.float32)).astype(np.float32)


def _gaze_near_visual_controls(
    gaze_xy: np.ndarray,
    controls_xy: np.ndarray,
    scene_size: tuple[int, int],
    radius_norm: float,
) -> bool:
    gaze = np.asarray(gaze_xy, dtype=np.float32).reshape(2)
    controls = np.asarray(controls_xy, dtype=np.float32).reshape(-1, 2)
    if not np.isfinite(gaze).all() or not np.isfinite(controls).all() or len(controls) < 4:
        return False
    scale = np.asarray(scene_size, dtype=np.float32).reshape(2)
    distances = np.linalg.norm(controls / scale - gaze[None, :] / scale, axis=1)
    return bool(np.isfinite(distances).any() and float(np.nanmin(distances)) <= max(float(radius_norm), 0.0))


def _gaze_within_visual_control_hull(
    gaze_xy: np.ndarray,
    controls_xy: np.ndarray,
) -> bool:
    """Require a finite gaze inside the 2-D hull of at least four controls."""
    gaze = np.asarray(gaze_xy, dtype=np.float32).reshape(2)
    controls = np.asarray(controls_xy, dtype=np.float32).reshape(-1, 2)
    if not np.isfinite(gaze).all() or not np.isfinite(controls).all() or len(controls) < 4:
        return False
    unique_controls = np.unique(controls, axis=0)
    if len(unique_controls) < 4:
        return False
    centered = unique_controls.astype(np.float64) - unique_controls.mean(axis=0, dtype=np.float64)
    if int(np.linalg.matrix_rank(centered, tol=1e-3)) < 2:
        return False
    contour = cv2.convexHull(unique_controls.reshape(-1, 1, 2))
    if len(contour) < 3 or float(cv2.contourArea(contour)) <= 1e-3:
        return False
    return bool(
        cv2.pointPolygonTest(
            contour,
            (float(gaze[0]), float(gaze[1])),
            False,
        ) >= 0
    )


def _sample_time_seconds(row: pd.Series) -> float:
    """Read the canonical scene time, with the pipeline's raw-ms fallback."""
    scene_time = safe_float(row.get("scene_time_sec"))
    if math.isfinite(scene_time):
        return float(scene_time)
    timestamp = safe_float(row.get("timestamp"))
    return float(timestamp / 1000.0) if math.isfinite(timestamp) else float("nan")
