"""Frame sharpness, head motion and anchor-candidate quality scoring."""

from __future__ import annotations

import math
from pathlib import Path
from typing import (
    Any,
    Iterable,
    Optional,
)
import cv2
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer._shared import (
    _finite_or_none,
    safe_float,
)
from headgaze_v01.application.gaze_transfer.frame_grays import QUALITY_MAX_SIDE, quality_gray, to_gray
from headgaze_v01.application.gaze_transfer.frame_reader import (
    _cached_frame,
    active_gray_store,
    read_frame_at,
    VideoFrameReader,
)
from headgaze_v01.application.gaze_transfer.models import (
    AnchorCandidate,
    Config,
    FrameQuality,
    HeadMotionMetrics,
    VideoMeta,
)


def _small_gray(image: np.ndarray, max_side: int = QUALITY_MAX_SIDE) -> np.ndarray:
    """Grayscale copy, area-downscaled so its longest side is at most ``max_side``."""
    return quality_gray(to_gray(image), max_side)


def _frame_sharpness(frame: np.ndarray, max_side: int = QUALITY_MAX_SIDE) -> float:
    """Variance of the Laplacian on the small grayscale copy (the quality gate's sharpness)."""
    return float(cv2.Laplacian(_small_gray(frame, max_side), cv2.CV_64F).var())


def compute_frame_quality(
    frame: Optional[np.ndarray],
    previous_frame: Optional[np.ndarray] = None,
    min_sharpness: float = 500.0,
    max_frame_diff: float = 30.0,
    max_side: int = QUALITY_MAX_SIDE,
    *,
    gray: Optional[np.ndarray] = None,
    previous_gray: Optional[np.ndarray] = None,
) -> FrameQuality:
    """Return simple, observable quality gates for a video frame.

    ``sharpness`` is the variance of the Laplacian on a small grayscale copy.
    ``frame_diff`` is the mean absolute difference from the previous video
    frame.  The metrics are intentionally used as conservative gates rather
    than interpreted as probabilities: a blurred/rapidly changing frame is a
    poor place to initialise a cross-camera correspondence or trust a point
    track, even when a neural model reports high confidence.

    ``gray`` / ``previous_gray`` are the frames' ``max_side`` grayscale copies
    when the caller already has them (from the run's gray store); they are
    the same values this function would compute from the frames.
    """
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return FrameQuality(valid=False, reason="frame_unreadable")

    if gray is None:
        gray = _small_gray(frame, max_side)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    frame_diff = float("nan")
    if previous_gray is None and previous_frame is not None and isinstance(previous_frame, np.ndarray) and previous_frame.size:
        previous_gray = _small_gray(previous_frame, max_side)
    if previous_gray is not None:
        if previous_gray.shape != gray.shape:
            previous_gray = cv2.resize(previous_gray, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_AREA)
        frame_diff = float(cv2.absdiff(gray, previous_gray).mean())

    reasons: list[str] = []
    if math.isfinite(min_sharpness) and sharpness < min_sharpness:
        reasons.append("low_sharpness")
    if math.isfinite(max_frame_diff) and math.isfinite(frame_diff) and frame_diff > max_frame_diff:
        reasons.append("high_frame_diff")
    return FrameQuality(
        sharpness=sharpness,
        frame_diff=frame_diff,
        valid=not reasons,
        reason=";".join(reasons),
    )


def compute_head_motion(
    frame: Optional[np.ndarray],
    previous_frame: Optional[np.ndarray],
    config: Config,
    max_side: int = QUALITY_MAX_SIDE,
    *,
    gray: Optional[np.ndarray] = None,
    previous_gray: Optional[np.ndarray] = None,
) -> HeadMotionMetrics:
    """Estimate dominant scene-camera motion from adjacent frames.

    Sparse Lucas–Kanade tracks are fitted with a RANSAC similarity transform.
    A large dominant translation/rotation or a large flow tail marks a likely
    head/camera-motion interval.  The estimate is deliberately independent of
    the gaze point, so it cannot be made artificially stable by the gaze
    trajectory itself.

    ``gray`` / ``previous_gray`` are the frames' ``max_side`` grayscale copies
    when the caller already has them; a ``previous_gray`` stands in for an
    unread ``previous_frame``.
    """
    previous_present = previous_gray is not None or previous_frame is not None
    previous_empty = previous_gray is None and previous_frame is not None and previous_frame.size == 0
    if frame is None or not previous_present or frame.size == 0 or previous_empty:
        return HeadMotionMetrics(
            valid=not previous_present,
            reason="" if not previous_present else "head_motion_frame_unreadable",
        )

    if previous_gray is None:
        previous_gray = _small_gray(previous_frame, max_side)
    current_gray = gray if gray is not None else _small_gray(frame, max_side)
    if previous_gray.shape != current_gray.shape:
        current_gray = cv2.resize(current_gray, (previous_gray.shape[1], previous_gray.shape[0]), interpolation=cv2.INTER_AREA)

    points = cv2.goodFeaturesToTrack(
        previous_gray,
        maxCorners=500,
        qualityLevel=0.01,
        minDistance=5,
        blockSize=7,
    )
    if points is None or len(points) < config.head_motion_min_features:
        return HeadMotionMetrics(
            feature_count=0 if points is None else int(len(points)),
            valid=False,
            reason="head_motion_insufficient_features",
        )

    next_points, status, _ = cv2.calcOpticalFlowPyrLK(
        previous_gray,
        current_gray,
        points,
        None,
        winSize=(21, 21),
        maxLevel=3,
        criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01),
    )
    if next_points is None or status is None:
        return HeadMotionMetrics(valid=False, reason="head_motion_tracking_failed")
    keep = status.reshape(-1).astype(bool)
    previous_points = points.reshape(-1, 2)[keep]
    current_points = next_points.reshape(-1, 2)[keep]
    finite = np.isfinite(previous_points).all(axis=1) & np.isfinite(current_points).all(axis=1)
    previous_points = previous_points[finite]
    current_points = current_points[finite]
    if len(previous_points) < config.head_motion_min_features:
        return HeadMotionMetrics(
            feature_count=int(len(previous_points)),
            valid=False,
            reason="head_motion_insufficient_tracks",
        )

    flow = np.linalg.norm(current_points - previous_points, axis=1)
    transform, inlier_mask = cv2.estimateAffinePartial2D(
        previous_points.astype(np.float32),
        current_points.astype(np.float32),
        method=cv2.RANSAC,
        ransacReprojThreshold=2.0,
        maxIters=2000,
        confidence=0.99,
        refineIters=10,
    )
    if transform is None or inlier_mask is None:
        return HeadMotionMetrics(
            feature_count=int(len(previous_points)),
            flow_median_px=float(np.median(flow)),
            flow_p95_px=float(np.percentile(flow, 95)),
            valid=False,
            reason="head_motion_model_failed",
        )

    inliers = inlier_mask.reshape(-1).astype(bool)
    inlier_ratio = float(inliers.mean()) if len(inliers) else float("nan")
    tx, ty = float(transform[0, 2]), float(transform[1, 2])
    global_shift = float(np.hypot(tx, ty))
    rotation = float(np.degrees(np.arctan2(transform[1, 0], transform[0, 0])))
    reasons: list[str] = []
    if math.isfinite(inlier_ratio) and inlier_ratio < config.head_motion_min_inlier_ratio:
        reasons.append("head_motion_low_inlier_ratio")
    if math.isfinite(global_shift) and global_shift > config.head_motion_max_shift_px:
        reasons.append("head_motion_global_shift")
    flow_p95 = float(np.percentile(flow, 95))
    if math.isfinite(flow_p95) and flow_p95 > config.head_motion_max_flow_p95_px:
        reasons.append("head_motion_flow_p95")
    if math.isfinite(rotation) and abs(rotation) > config.head_motion_max_rotation_deg:
        reasons.append("head_motion_rotation")
    return HeadMotionMetrics(
        feature_count=int(len(previous_points)),
        inlier_ratio=inlier_ratio,
        flow_median_px=float(np.median(flow)),
        flow_p95_px=flow_p95,
        global_shift_px=global_shift,
        rotation_deg=rotation,
        valid=not reasons,
        reason=";".join(reasons),
    )


def assess_head_motion_at(
    path: Path,
    frame_index: int,
    config: Config,
    motion_cache: dict[tuple[str, int], HeadMotionMetrics],
    frame: Optional[np.ndarray] = None,
    previous_frame: Optional[np.ndarray] = None,
    *,
    gray: Optional[np.ndarray] = None,
    previous_gray: Optional[np.ndarray] = None,
) -> HeadMotionMetrics:
    """Estimate scene head motion once per frame and cache the scalar result."""
    key = (str(path), int(frame_index))
    if key in motion_cache:
        return motion_cache[key]
    current = frame if frame is not None else read_frame_at(path, int(frame_index))
    previous = previous_frame
    if previous is None and previous_gray is None and frame_index > 0:
        previous = read_frame_at(path, int(frame_index) - 1)
    metrics = compute_head_motion(current, previous, config, gray=gray, previous_gray=previous_gray)
    motion_cache[key] = metrics
    return metrics


def _sharpness_sample_indices(frame_count: int, sample_count: int) -> list[int]:
    """Evenly spaced, unique, sorted frame indices over [0, frame_count - 1]."""
    last = max(0, int(frame_count) - 1)
    count = max(1, int(sample_count))
    if count > last:
        return list(range(last + 1))
    return sorted({int(round(value)) for value in np.linspace(0, last, count)})


def _sample_sharpness_values(video: VideoMeta, sample_count: int) -> list[float]:
    cap = cv2.VideoCapture(str(video.path))
    if not cap.isOpened():
        return []
    values: list[float] = []
    try:
        for frame_index in _sharpness_sample_indices(video.frame_count, sample_count):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_index))
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            value = _frame_sharpness(frame)
            if math.isfinite(value):
                values.append(value)
    finally:
        cap.release()
    return values


def calibrate_sharpness_thresholds(
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
) -> dict[str, dict]:
    """Derive the keyframe sharpness gate for each video of this recording.

    In ``relative`` mode each video's gate is the configured percentile of its
    own sampled sharpness values, floored at ``keyframe_sharpness_floor`` and
    capped at ``keyframe_min_sharpness``, so calibration can only relax the
    absolute gate.  ``absolute`` mode returns ``keyframe_min_sharpness`` for
    both videos without reading any frames.  Keys are ``str(video path)``.
    """
    mode = str(config.keyframe_sharpness_threshold_mode)
    absolute_cap = float(config.keyframe_min_sharpness)
    percentile = float(config.keyframe_sharpness_relative_percentile)
    floor = float(config.keyframe_sharpness_floor)
    sample_count = int(config.keyframe_sharpness_sample_frames)
    results: dict[str, dict] = {}
    for video in (scene_meta, action_meta):
        values = [] if mode == "absolute" else _sample_sharpness_values(video, sample_count)
        quantiles: dict[str, Optional[float]] = {}
        if values:
            points = np.percentile(np.asarray(values, dtype=np.float64), [5, 10, 25, 50, 75, 90])
            quantiles = {f"p{p}": _finite_or_none(v) for p, v in zip((5, 10, 25, 50, 75, 90), points)}
        else:
            quantiles = {f"p{p}": None for p in (5, 10, 25, 50, 75, 90)}
        fallback: Optional[str] = None
        if mode == "absolute":
            threshold = absolute_cap
        elif len(values) < 10 or not math.isfinite(absolute_cap):
            threshold = absolute_cap
            fallback = "too_few_samples" if len(values) < 10 else "non_finite_absolute_cap"
        else:
            relative = float(np.percentile(np.asarray(values, dtype=np.float64), percentile))
            threshold = min(absolute_cap, max(floor, relative))
        results[str(video.path)] = {
            "threshold": float(threshold),
            "mode": mode,
            "percentile": percentile if mode == "relative" else None,
            "samples": int(len(values)),
            **quantiles,
            "absolute_cap": absolute_cap,
            "fallback": fallback,
        }
    return results


def _sharpness_calibration_report_lines(run_stats: dict[str, Any]) -> list[str]:
    calibration = run_stats.get("sharpness_calibration") or {}
    lines: list[str] = []
    for video_path, info in calibration.items():
        lines.append(
            f"- sharpness gate `{Path(video_path).name}`: mode `{info.get('mode')}`; "
            f"threshold `{info.get('threshold')}` (absolute cap `{info.get('absolute_cap')}`); "
            f"p10 `{info.get('p10')}`; p50 `{info.get('p50')}`; samples `{info.get('samples')}`"
        )
    return lines


def assess_frame_quality_at(
    path: Path,
    frame_index: int,
    config: Config,
    quality_cache: dict[tuple[str, int], FrameQuality],
    frame: Optional[np.ndarray] = None,
    previous_frame: Optional[np.ndarray] = None,
    *,
    gray: Optional[np.ndarray] = None,
    previous_gray: Optional[np.ndarray] = None,
) -> FrameQuality:
    """Assess one video frame while caching only the small quality result."""
    key = (str(path), int(frame_index))
    if key in quality_cache:
        return quality_cache[key]
    current = frame if frame is not None else read_frame_at(path, int(frame_index))
    previous = previous_frame
    if previous is None and previous_gray is None and frame_index > 0:
        previous = read_frame_at(path, int(frame_index) - 1)
    quality = compute_frame_quality(
        current,
        previous,
        min_sharpness=config.sharpness_threshold_by_path.get(str(path), config.keyframe_min_sharpness),
        max_frame_diff=config.keyframe_max_frame_diff,
        gray=gray,
        previous_gray=previous_gray,
    )
    quality_cache[key] = quality
    return quality


def pair_quality_reason(
    scene_quality: FrameQuality,
    action_quality: FrameQuality,
    scene_head_motion: Optional[HeadMotionMetrics] = None,
) -> str:
    reasons: list[str] = []
    if not scene_quality.valid:
        reasons.extend(f"scene_{part}" for part in scene_quality.reason.split(";") if part)
    if not action_quality.valid:
        reasons.extend(f"action_{part}" for part in action_quality.reason.split(";") if part)
    if scene_head_motion is not None and not scene_head_motion.valid:
        reasons.extend(part for part in scene_head_motion.reason.split(";") if part)
    return ";".join(dict.fromkeys(reasons))


# ---------------------------------------------------------------------------
# Fixation-centric V2 P0 helpers
# ---------------------------------------------------------------------------


def rank_anchor_candidates(
    candidates: Iterable[AnchorCandidate],
    max_candidates: Optional[int] = None,
) -> list[AnchorCandidate]:
    """Return quality-ranked candidates with the fixation centre as a tie-break.

    Candidate quality is computed from both camera views by
    :func:`scan_fixation_frame_quality`.  Keeping this ordering as a small pure
    function makes the "middle-first, but quality wins" rule deterministic and
    directly testable without loading either model.
    """
    ranked = sorted(
        list(candidates),
        key=lambda item: (
            bool(item.pair_quality_ok),
            safe_float(item.anchor_score) if math.isfinite(safe_float(item.anchor_score)) else -float("inf"),
            safe_float(item.pair_quality_score) if math.isfinite(safe_float(item.pair_quality_score)) else -float("inf"),
            safe_float(item.center_score) if math.isfinite(safe_float(item.center_score)) else -float("inf"),
            -int(item.sample_position),
        ),
        reverse=True,
    )
    if max_candidates is None or int(max_candidates) <= 0:
        return ranked
    return ranked[: int(max_candidates)]


def _normalize_quality_values(values: np.ndarray, *, inverse: bool = False) -> np.ndarray:
    """Normalize a fixation-local quality vector to [0, 1] without fabrication."""
    values = np.asarray(values, dtype=np.float64)
    finite = np.isfinite(values)
    output = np.zeros(len(values), dtype=np.float64)
    if not finite.any():
        return output
    finite_values = values[finite]
    low = float(np.min(finite_values))
    high = float(np.max(finite_values))
    if high - low <= 1e-12:
        output[finite] = 1.0
    else:
        output[finite] = (finite_values - low) / (high - low)
    if inverse:
        output[finite] = 1.0 - output[finite]
    return np.clip(output, 0.0, 1.0)


def scan_fixation_frame_quality(
    group: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    config: Config,
    quality_cache: Optional[dict[tuple[str, int], FrameQuality]] = None,
    motion_cache: Optional[dict[tuple[str, int], HeadMotionMetrics]] = None,
    frame_cache: Optional[dict[tuple[str, int], Optional[np.ndarray]]] = None,
    frame_readers: Optional[dict[str, VideoFrameReader]] = None,
) -> list[AnchorCandidate]:
    """Scan every unique valid scene/action pair in one fixation.

    The scan is intentionally independent of MASt3R.  It records both-view
    sharpness, frame change, head motion and a centre prior before any model
    call.  This prevents the first sample (or a single blur frame) from
    deciding the fixation's anchor.
    """
    quality_cache = quality_cache if quality_cache is not None else {}
    motion_cache = motion_cache if motion_cache is not None else {}
    frame_cache = frame_cache if frame_cache is not None else {}
    gray_store = active_gray_store()
    ordered = group.sort_values("timestamp")
    candidates_raw: list[dict[str, Any]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for sample_position, (_, row) in enumerate(ordered.iterrows()):
        scene_frame = int(row["scene_frame"])
        action_frame = int(row["action_frame"])
        pair = (scene_frame, action_frame)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        gaze_valid = bool(row.get("valid_input", row.get("gaze_valid", False)))
        gaze_valid = gaze_valid and math.isfinite(safe_float(row.get("gaze_x"))) and math.isfinite(safe_float(row.get("gaze_y")))
        scene_key = (str(scene_meta.path), int(scene_frame))
        action_key = (str(action_meta.path), int(action_frame))
        scene_needs_previous = scene_frame > 0 and (scene_key not in quality_cache or scene_key not in motion_cache)
        action_needs_previous = action_frame > 0 and action_key not in quality_cache
        # The run's gray store already holds the small grayscale copies of
        # frames the reader decoded; the previous full frame is then not read.
        scene_previous_gray = (
            gray_store.quality(str(scene_meta.path), scene_frame - 1)
            if gray_store is not None and scene_needs_previous
            else None
        )
        action_previous_gray = (
            gray_store.quality(str(action_meta.path), action_frame - 1)
            if gray_store is not None and action_needs_previous
            else None
        )
        scene_previous_image = (
            _cached_frame(scene_meta.path, scene_frame - 1, frame_cache, frame_readers)
            if scene_needs_previous and scene_previous_gray is None
            else None
        )
        action_previous_image = (
            _cached_frame(action_meta.path, action_frame - 1, frame_cache, frame_readers)
            if action_needs_previous and action_previous_gray is None
            else None
        )
        scene_frame_image = _cached_frame(scene_meta.path, scene_frame, frame_cache, frame_readers)
        action_frame_image = _cached_frame(action_meta.path, action_frame, frame_cache, frame_readers)
        scene_gray = gray_store.quality(str(scene_meta.path), scene_frame) if gray_store is not None else None
        action_gray = gray_store.quality(str(action_meta.path), action_frame) if gray_store is not None else None
        scene_quality = assess_frame_quality_at(
            scene_meta.path,
            scene_frame,
            config,
            quality_cache,
            frame=scene_frame_image,
            previous_frame=scene_previous_image,
            gray=scene_gray,
            previous_gray=scene_previous_gray,
        )
        action_quality = assess_frame_quality_at(
            action_meta.path,
            action_frame,
            config,
            quality_cache,
            frame=action_frame_image,
            previous_frame=action_previous_image,
            gray=action_gray,
            previous_gray=action_previous_gray,
        )
        if action_frame < 0 or action_frame >= action_meta.frame_count:
            action_quality = FrameQuality(valid=False, reason="action_frame_out_of_range")
        if scene_frame < 0 or scene_frame >= scene_meta.frame_count:
            scene_quality = FrameQuality(valid=False, reason="scene_frame_out_of_range")
        scene_motion = assess_head_motion_at(
            scene_meta.path,
            scene_frame,
            config,
            motion_cache,
            frame=scene_frame_image,
            previous_frame=scene_previous_image,
            gray=scene_gray,
            previous_gray=scene_previous_gray,
        )
        if not gaze_valid:
            scene_quality = FrameQuality(
                sharpness=scene_quality.sharpness,
                frame_diff=scene_quality.frame_diff,
                valid=False,
                reason="invalid_gaze" if not scene_quality.reason else f"invalid_gaze;{scene_quality.reason}",
            )
        candidates_raw.append(
            {
                "sample_position": sample_position,
                "sample_id": int(row.get("sample_id", ordered.index[sample_position])),
                "fixation_id": int(row["fixation_id"]),
                "scene_frame": scene_frame,
                "action_frame": action_frame,
                "scene_quality": scene_quality,
                "action_quality": action_quality,
                "head_motion": scene_motion,
                "pair_quality_ok": bool(scene_quality.valid and action_quality.valid and scene_motion.valid),
                "reason": pair_quality_reason(scene_quality, action_quality, scene_motion),
            }
        )
    if not candidates_raw:
        return []

    scene_sharp = _normalize_quality_values(np.asarray([item["scene_quality"].sharpness for item in candidates_raw]))
    action_sharp = _normalize_quality_values(np.asarray([item["action_quality"].sharpness for item in candidates_raw]))
    scene_diff = _normalize_quality_values(np.asarray([item["scene_quality"].frame_diff for item in candidates_raw]), inverse=True)
    action_diff = _normalize_quality_values(np.asarray([item["action_quality"].frame_diff for item in candidates_raw]), inverse=True)
    scene_motion = _normalize_quality_values(
        np.asarray([item["head_motion"].global_shift_px for item in candidates_raw]), inverse=True
    )
    flow_motion = _normalize_quality_values(
        np.asarray([item["head_motion"].flow_p95_px for item in candidates_raw]), inverse=True
    )
    total = max(len(candidates_raw) - 1, 1)
    center_scores = np.asarray(
        [1.0 - abs(2.0 * item["sample_position"] / total - 1.0) for item in candidates_raw],
        dtype=np.float64,
    )
    output: list[AnchorCandidate] = []
    for index, item in enumerate(candidates_raw):
        # The min of the two view scores ensures a sharp scene frame paired
        # with a blurred action frame cannot rank as a strong anchor.
        scene_score = 0.65 * scene_sharp[index] + 0.35 * scene_diff[index]
        action_score = 0.65 * action_sharp[index] + 0.35 * action_diff[index]
        view_score = min(scene_score, action_score)
        motion_score = min(scene_motion[index], flow_motion[index])
        pair_score = float(0.75 * view_score + 0.25 * motion_score)
        anchor_score = float(0.75 * pair_score + 0.25 * center_scores[index])
        output.append(
            AnchorCandidate(
                sample_position=int(item["sample_position"]),
                sample_id=int(item["sample_id"]),
                fixation_id=int(item["fixation_id"]),
                scene_frame=int(item["scene_frame"]),
                action_frame=int(item["action_frame"]),
                center_score=float(center_scores[index]),
                pair_quality_score=pair_score,
                anchor_score=anchor_score,
                pair_quality_ok=bool(item["pair_quality_ok"]),
                scene_quality=item["scene_quality"],
                action_quality=item["action_quality"],
                head_motion=item["head_motion"],
                reason=str(item["reason"]),
            )
        )
    return rank_anchor_candidates(output)


def detect_imu_motion_intervals(
    input_dir: Path,
    sd_threshold: float = 3.0,
    *,
    scene_start_ns: float | None = None,
    imu_path: Path | None = None,
    imu_path_explicit: bool = False,
) -> list[tuple[float, float, float]]:
    """Detect high head-motion time intervals from IMU gyroscope data.

    With ``imu_path_explicit`` the caller has resolved the file (a stream
    binding) and ``imu_path`` is used as is, ``None`` meaning no IMU.

    Returns a list of (start_time_sec, end_time_sec, peak_magnitude_deg_s).
    If IMU data does not exist, has fewer than 20 rows, or lacks gyro columns,
    returns an empty list.
    """
    candidates = [
        input_dir / "imu.csv",
        input_dir / "source" / "imu.csv",
        input_dir / "canonical" / "imu.csv",
        input_dir.parent / "imu.csv",
    ]
    if imu_path_explicit:
        candidates = [imu_path] if imu_path is not None else []
    imu_path = next((p for p in candidates if p.is_file() and p.stat().st_size > 200), None)
    if imu_path is None:
        return []
    try:
        df = pd.read_csv(imu_path)
        if len(df) < 20:
            return []
        gyro_cols = None
        for cols in (
            ["gyro_x_deg_s", "gyro_y_deg_s", "gyro_z_deg_s"],
            ["gyro_x", "gyro_y", "gyro_z"],
        ):
            if all(c in df.columns for c in cols):
                gyro_cols = cols
                break
        if gyro_cols is None:
            return []

        df_clean = df.dropna(subset=gyro_cols).copy()
        if len(df_clean) < 20:
            return []

        gx = df_clean[gyro_cols[0]].to_numpy(dtype=float)
        gy = df_clean[gyro_cols[1]].to_numpy(dtype=float)
        gz = df_clean[gyro_cols[2]].to_numpy(dtype=float)
        mag = np.sqrt(gx**2 + gy**2 + gz**2)
        mean_mag = float(np.mean(mag))
        std_mag = float(np.std(mag))
        if std_mag <= 1e-4:
            return []

        threshold = mean_mag + sd_threshold * std_mag
        high_mask = mag > threshold
        if not np.any(high_mask):
            return []

        time_sec = None
        # A bound IMU file converted by the stream binding already carries
        # recording time (microseconds from the first scene frame).
        if "t_session_us" in df_clean.columns and df_clean["t_session_us"].dropna().count() >= 20:
            time_sec = df_clean["t_session_us"].to_numpy(dtype=float) / 1e6
        for col, scale in [] if time_sec is not None else [
            ("host_monotonic_ns", 1e9),
            ("imu_timestamp_ns", 1e9),
            ("utc_time_ns", 1e9),
            ("lsl_time_s", 1.0),
        ]:
            if col in df_clean.columns and df_clean[col].dropna().count() >= 20:
                raw_t = df_clean[col].to_numpy(dtype=float)
                if col == "host_monotonic_ns" and scene_start_ns is not None:
                    time_sec = (raw_t - scene_start_ns) / scale
                else:
                    time_sec = (raw_t - raw_t[0]) / scale
                break

        if time_sec is None:
            return []

        high_times = time_sec[high_mask]
        high_mags = mag[high_mask]

        intervals: list[tuple[float, float, float]] = []
        cur_start = float(high_times[0])
        cur_end = float(high_times[0])
        cur_peak = float(high_mags[0])

        for t_val, m_val in zip(high_times[1:], high_mags[1:]):
            t_f = float(t_val)
            m_f = float(m_val)
            if t_f - cur_end <= 0.5:
                cur_end = t_f
                cur_peak = max(cur_peak, m_f)
            else:
                intervals.append((max(0.0, cur_start - 0.2), cur_end + 0.2, cur_peak))
                cur_start = t_f
                cur_end = t_f
                cur_peak = m_f
        intervals.append((max(0.0, cur_start - 0.2), cur_end + 0.2, cur_peak))
        return intervals
    except Exception:
        return []


def detect_fixation_large_head_motion(
    candidates: list[AnchorCandidate],
    config: Config,
    *,
    imu_intervals: Optional[list[tuple[float, float, float]]] = None,
    fixation_time_range: Optional[tuple[float, float]] = None,
) -> tuple[bool, str]:
    """Detect whether a fixation exhibits significant head/camera motion.

    Checks IMU gyroscope 3-SD threshold crossings first if available.
    Then checks optical head motion metrics (shift, rotation, flow).
    """
    reasons: list[str] = []
    if imu_intervals and fixation_time_range:
        f_start, f_end = fixation_time_range
        for i_start, i_end, peak_mag in imu_intervals:
            if max(f_start, i_start) <= min(f_end, i_end):
                reasons.append(f"imu_gyro_exceeded_3sd(peak={peak_mag:.1f}deg/s)")
                break

    if candidates:
        max_shift = 0.0
        max_flow = 0.0
        max_rot = 0.0
        for cand in candidates:
            hm = cand.head_motion
            if hm is not None:
                if math.isfinite(hm.global_shift_px):
                    max_shift = max(max_shift, float(hm.global_shift_px))
                if math.isfinite(hm.flow_p95_px):
                    max_flow = max(max_flow, float(hm.flow_p95_px))
                if math.isfinite(hm.rotation_deg):
                    max_rot = max(max_rot, abs(float(hm.rotation_deg)))

        threshold_shift = float(getattr(config, "cross_fixation_large_motion_shift_px", 12.0))
        threshold_flow = float(getattr(config, "cross_fixation_large_motion_flow_p95_px", 16.0))
        threshold_rot = float(getattr(config, "cross_fixation_large_motion_rotation_deg", 3.0))

        if max_shift > threshold_shift:
            reasons.append(f"large_head_shift({max_shift:.1f}px>{threshold_shift:.1f}px)")
        if max_flow > threshold_flow:
            reasons.append(f"large_head_flow({max_flow:.1f}px>{threshold_flow:.1f}px)")
        if max_rot > threshold_rot:
            reasons.append(f"large_head_rotation({max_rot:.1f}deg>{threshold_rot:.1f}deg)")

    if reasons:
        return True, ";".join(reasons)
    return False, ""
