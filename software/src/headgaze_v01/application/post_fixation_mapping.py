"""Offline post-fixation transfer using saved keyframe visual controls.

This module is deliberately independent of the fixation mapper and video/model
runtimes. It fits one deterministic robust affine per completed fixation, then
applies that transform only to saccade/unknown samples in that fixation's
half-open post-offset interval.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import itertools
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Mapping,
    Sequence,
)

import numpy as np


SCHEMA = "hmet-postfixation-mapping/v1"
CONTROL_SCHEMA = "hmet-postfixation-visual-controls/v1"
RESULT_FILENAME = "gaze_transfer_results_postfixation.csv"
MANIFEST_FILENAME = "post_fixation_mapping_manifest.json"


@dataclass(frozen=True)
class PostFixationMappingResult:
    result_csv: Path
    manifest_json: Path
    sample_count: int
    mapped_poststage_count: int
    transform_count: int
    dropped_pre_first_count: int


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _integer(value: Any) -> int | None:
    number = _finite(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y", "t"}


def _first(row: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if row.get(name) not in (None, ""):
            return row[name]
    return None


def _read_records(source: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if hasattr(source, "to_dict") and not isinstance(source, (str, Path)):
        try:
            return [dict(row) for row in source.to_dict(orient="records")], {"kind": "dataframe"}
        except TypeError:
            pass
    if not isinstance(source, (str, Path)):
        return [dict(row) for row in source], {"kind": "memory"}
    path = Path(source).expanduser().resolve()
    if path.suffix.casefold() in {".parquet", ".pq"}:
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:  # pragma: no cover - depends on caller's data adapter
            raise ValueError("Reading canonical Parquet input requires pyarrow.") from exc
        records = pq.read_table(path).to_pylist()
    else:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            records = [dict(row) for row in csv.DictReader(handle)]
    return records, {"path": str(path), "sha256": _sha256(path)}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_controls(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema") != CONTROL_SCHEMA:
        raise ValueError(f"Unsupported control export schema: {payload.get('schema')!r}.")
    snapshots = payload.get("control_snapshots")
    if not isinstance(snapshots, list):
        raise ValueError("Control export has no control_snapshots list.")
    return [dict(item) for item in snapshots], {"path": str(path), "sha256": _sha256(path)}


def _load_frame_map(source: Any) -> tuple[dict[int, dict[str, Any]], dict[str, Any]]:
    records, provenance = _read_records(source)
    result: dict[int, dict[str, Any]] = {}
    for index, row in enumerate(records, start=2):
        scene_frame = _integer(_first(row, "scene_frame", "scene_frame_index"))
        action_frame = _integer(_first(row, "action_frame", "action_frame_index"))
        if scene_frame is None:
            raise ValueError(f"Frame map row {index} has no integer scene_frame.")
        if scene_frame in result:
            raise ValueError(f"Frame map has duplicate scene_frame {scene_frame}.")
        status = str(row.get("mapping_status") or "MAPPED").strip().upper()
        action_time = _finite(_first(row, "action_time_sec", "action_projected_time_sec"))
        result[scene_frame] = {
            "scene_frame": scene_frame,
            "scene_time_sec": _finite(row.get("scene_time_sec")),
            "action_frame": action_frame,
            "action_time_sec": action_time,
            "mapping_status": status,
        }
    if not result:
        raise ValueError("Pinned frame map is empty.")
    return result, provenance


def _sample_id(row: Mapping[str, Any]) -> int:
    value = _integer(row.get("sample_id"))
    if value is None:
        raise ValueError("Canonical sample is missing an integer sample_id.")
    return value


def _event_boundaries(event: Mapping[str, Any]) -> tuple[int | None, int | None]:
    start = _integer(_first(event, "start_sample_id", "source_start_sample_id", "sample_start_id"))
    end = _integer(_first(event, "end_sample_id", "source_end_sample_id", "sample_end_id"))
    return start, end


def _event_time(event: Mapping[str, Any], kind: str) -> int | None:
    if kind == "onset":
        names = ("source_onset_us", "scene_onset_us", "onset_us")
    else:
        names = ("source_offset_us", "scene_offset_us", "offset_us")
    return _integer(_first(event, *names))


def _event_identity(event: Mapping[str, Any]) -> str:
    return str(_first(event, "event_id", "source_event_id", "source_id") or "").strip()


def _identity_keys(event: Mapping[str, Any]) -> set[str]:
    return {
        str(event.get(name) or "").strip()
        for name in ("event_id", "source_event_id", "source_id", "event_source_id")
        if str(event.get(name) or "").strip()
    }


def _merge_projection_and_vendor_events(
    projection_rows: Sequence[Mapping[str, Any]], vendor_rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    vendor_by_key: dict[str, Mapping[str, Any]] = {}
    for row in vendor_rows:
        for key in _identity_keys(row):
            vendor_by_key.setdefault(key, row)
    merged: list[dict[str, Any]] = []
    for projected in projection_rows:
        vendor = next((vendor_by_key[key] for key in _identity_keys(projected) if key in vendor_by_key), {})
        row = dict(projected)
        for name in ("start_sample_id", "end_sample_id", "source_start_sample_id", "source_end_sample_id"):
            if _first(vendor, name) is not None:
                row[name] = vendor[name]
        if not str(row.get("event_type") or "").strip() and vendor.get("event_type"):
            row["event_type"] = vendor["event_type"]
        if not _event_identity(row):
            row["event_id"] = _event_identity(vendor)
        if not _first(row, "source_id", "event_source_id", "source_event_id"):
            for name in ("source_id", "event_source_id", "source_event_id"):
                if vendor.get(name) not in (None, ""):
                    row[name] = vendor[name]
                    break
        merged.append(row)
    return merged


def _classify_samples(
    samples: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]]
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    by_id: dict[int, dict[str, Any]] = {}
    for raw in samples:
        row = dict(raw)
        sample_id = _sample_id(row)
        if sample_id in by_id:
            raise ValueError(f"Canonical samples contain duplicate sample_id {sample_id}.")
        declared = str(_first(row, "vendor_event_type", "event_type") or "unknown").strip().casefold()
        if declared not in {"fixation", "saccade", "blink", "unknown"}:
            declared = "unknown"
        by_id[sample_id] = {
            "raw": row,
            "event_type": declared,
            "event_id": str(_first(row, "event_id", "vendor_event_id") or ""),
            "membership_status": "CANONICAL_LABEL",
        }

    normalized_events: list[dict[str, Any]] = []
    memberships: dict[int, list[dict[str, Any]]] = {}
    sorted_sample_ids = sorted(by_id)
    for event in events:
        event_type = str(event.get("event_type") or "unknown").strip().casefold()
        if event_type not in {"fixation", "saccade", "blink", "unknown"}:
            event_type = "unknown"
        start_id, end_id = _event_boundaries(event)
        record = {
            "raw": dict(event),
            "event_type": event_type,
            "event_id": _event_identity(event),
            "source_id": str(_first(event, "source_id", "event_source_id", "source_event_id") or ""),
            "source_kind": str(_first(event, "source_kind", "event_source_kind") or ""),
            "start_sample_id": start_id,
            "end_sample_id": end_id,
            "source_onset_us": _event_time(event, "onset"),
            "source_offset_us": _event_time(event, "offset"),
        }
        normalized_events.append(record)
        if start_id is None or end_id is None:
            continue
        if end_id < start_id:
            raise ValueError(f"Event {record['event_id']!r} has reversed sample boundaries.")
        first_index = bisect.bisect_left(sorted_sample_ids, start_id)
        after_last_index = bisect.bisect_right(sorted_sample_ids, end_id)
        for sample_id in sorted_sample_ids[first_index:after_last_index]:
            memberships.setdefault(sample_id, []).append(record)

    for sample_id, assigned in memberships.items():
        types = {item["event_type"] for item in assigned}
        if len(types) == 1:
            selected = assigned[0]
            by_id[sample_id].update(
                event_type=selected["event_type"],
                event_id=selected["event_id"],
                membership_status="EXACT_SAMPLE_ID_RANGE",
                event_record=selected,
            )
        else:
            by_id[sample_id].update(
                event_type="unknown",
                event_id="",
                membership_status="AMBIGUOUS_EXACT_SAMPLE_ID_RANGE",
                event_record=None,
            )
    return by_id, normalized_events


def _weighted_affine_fit(
    source: np.ndarray, target: np.ndarray, confidence: np.ndarray
) -> tuple[np.ndarray | None, str]:
    design = np.column_stack((source, np.ones(len(source), dtype=np.float64)))
    if len(source) < 3 or np.linalg.matrix_rank(design) < 3:
        return None, "collinear_or_insufficient_scene_support"
    spread = np.linalg.svd(source - np.mean(source, axis=0), compute_uv=False)
    if len(spread) < 2 or spread[0] <= 1e-9 or spread[1] / spread[0] < 1e-4:
        return None, "poor_scene_control_conditioning"
    weights = np.sqrt(np.clip(confidence, 1e-6, 1.0))
    try:
        coefficients, *_ = np.linalg.lstsq(design * weights[:, None], target * weights[:, None], rcond=None)
    except np.linalg.LinAlgError:
        return None, "affine_least_squares_failed"
    matrix = coefficients.T
    if not np.isfinite(matrix).all():
        return None, "non_finite_affine_coefficients"
    if not math.isfinite(float(np.linalg.cond(design * weights[:, None]))) or float(np.linalg.cond(design * weights[:, None])) > 1e8:
        return None, "ill_conditioned_affine_design"
    if abs(float(np.linalg.det(matrix[:, :2]))) < 1e-9:
        return None, "degenerate_affine_transform"
    return matrix, ""


def _best_affine_hypothesis(
    scene: np.ndarray,
    action: np.ndarray,
    scores: np.ndarray,
    triples: Sequence[tuple[int, int, int]],
    *,
    threshold: float,
    min_inliers: int,
) -> tuple[tuple[int, float, float], np.ndarray, np.ndarray] | None:
    """Score every 3-point affine hypothesis at once.

    Equivalent to fitting each triple with ``_weighted_affine_fit`` (three
    points determine the affine exactly, so the weights only enter the
    conditioning check) and keeping the first hypothesis with the best
    (inlier count, -median residual, confidence sum).
    """
    if not triples:
        return None
    index = np.asarray(triples, dtype=int)
    src = scene[index]  # (H, 3, 2)
    dst = action[index]  # (H, 3, 2)
    weights = np.sqrt(np.clip(scores[index], 1e-6, 1.0))  # (H, 3)
    design = np.concatenate((src, np.ones(src.shape[:2] + (1,))), axis=2)  # (H, 3, 3)
    valid = np.abs(np.linalg.det(design)) > 1e-9
    centered = src - src.mean(axis=1, keepdims=True)
    spread = np.linalg.svd(centered, compute_uv=False)  # (H, 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        valid &= (spread[:, 0] > 1e-9) & (spread[:, 1] / spread[:, 0] >= 1e-4)
    if not valid.any():
        return None
    weighted = design * weights[:, :, None]
    with np.errstate(all="ignore"):
        condition = np.linalg.cond(weighted)
    valid &= np.isfinite(condition) & (condition <= 1e8)
    if not valid.any():
        return None
    candidates = np.flatnonzero(valid)
    coefficients = np.linalg.solve(design[candidates], dst[candidates])  # (C, 3, 2)
    matrices = np.transpose(coefficients, (0, 2, 1))  # (C, 2, 3)
    finite = np.isfinite(matrices).all(axis=(1, 2))
    finite &= np.abs(np.linalg.det(matrices[:, :, :2])) >= 1e-9
    if not finite.any():
        return None
    candidates, matrices = candidates[finite], matrices[finite]
    homogeneous = np.column_stack((scene, np.ones(len(scene))))
    predicted = np.einsum("nk,cjk->cnj", homogeneous, matrices)  # (C, N, 2)
    residuals = np.linalg.norm(predicted - action[None, :, :], axis=2)  # (C, N)
    inliers = residuals <= threshold
    counts = inliers.sum(axis=1)
    enough = counts >= max(3, int(min_inliers))
    if not enough.any():
        return None
    with np.errstate(all="ignore"):
        medians = np.nanmedian(np.where(inliers, residuals, np.nan), axis=1)
    confidence_sums = (np.clip(scores, 0.0, 1.0)[None, :] * inliers).sum(axis=1)
    order = np.flatnonzero(enough)
    # Highest count, then lowest median, then highest confidence; ties keep
    # the earliest hypothesis, as the sequential scan did.
    keys = np.lexsort((order, -confidence_sums[order], medians[order], -counts[order]))
    chosen = order[keys[0]]
    rank = (int(counts[chosen]), -float(medians[chosen]), float(confidence_sums[chosen]))
    return rank, inliers[chosen], residuals[chosen]


def fit_robust_affine(
    scene_xy: Sequence[Sequence[float]],
    action_xy: Sequence[Sequence[float]],
    confidence: Sequence[float] | None = None,
    *,
    residual_threshold_px: float = 5.0,
    min_inliers: int = 4,
    max_hypotheses: int = 512,
) -> dict[str, Any]:
    """Fit a deterministic full 2-D affine, rejecting outliers and degeneracy."""
    scene = np.asarray(scene_xy, dtype=np.float64).reshape(-1, 2)
    action = np.asarray(action_xy, dtype=np.float64).reshape(-1, 2)
    scores = (
        np.ones(len(scene), dtype=np.float64)
        if confidence is None
        else np.asarray(confidence, dtype=np.float64).reshape(-1)
    )
    if len(scene) != len(action) or len(scene) != len(scores):
        raise ValueError("Scene controls, action controls, and confidence must have equal lengths.")
    finite = np.isfinite(scene).all(axis=1) & np.isfinite(action).all(axis=1) & np.isfinite(scores)
    scene, action, scores = scene[finite], action[finite], scores[finite]
    support_count = len(scene)
    base = {
        "model": "full_affine_2d",
        "support_count": support_count,
        "inlier_count": 0,
        "inlier_ratio": 0.0,
        "median_residual_px": None,
        "rmse_residual_px": None,
        "max_inlier_residual_px": None,
        "coefficients": None,
        "status": "UNSUPPORTED",
        "failure_reason": "insufficient_finite_control_support",
    }
    threshold = float(residual_threshold_px)
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("residual_threshold_px must be finite and positive.")
    if support_count < max(3, int(min_inliers)):
        return base
    if np.linalg.matrix_rank(np.column_stack((scene, np.ones(support_count)))) < 3:
        base["failure_reason"] = "collinear_or_insufficient_scene_support"
        return base

    # Enumerate deterministic control triples. Large sets use an evenly spread
    # subset of sorted indices, keeping runtime bounded without RNG state.
    pick_count = min(support_count, 24)
    picked = np.unique(np.linspace(0, support_count - 1, pick_count, dtype=int))
    triples = list(itertools.combinations((int(i) for i in picked), 3))
    if len(triples) > max_hypotheses:
        stride = int(math.ceil(len(triples) / max_hypotheses))
        triples = triples[::stride][:max_hypotheses]
    best = _best_affine_hypothesis(
        scene, action, scores, triples, threshold=threshold, min_inliers=int(min_inliers)
    )
    if best is None:
        base["failure_reason"] = "no_robust_affine_hypothesis"
        return base

    _rank, inliers, _residuals = best
    matrix, reason = _weighted_affine_fit(scene[inliers], action[inliers], scores[inliers])
    if matrix is None:
        base["failure_reason"] = reason
        return base
    design = np.column_stack((scene, np.ones(support_count)))
    residuals = np.linalg.norm(design @ matrix.T - action, axis=1)
    refined = residuals <= threshold
    if int(refined.sum()) >= max(3, int(min_inliers)) and not np.array_equal(refined, inliers):
        refined_matrix, refined_reason = _weighted_affine_fit(scene[refined], action[refined], scores[refined])
        if refined_matrix is None:
            base["failure_reason"] = refined_reason
            return base
        matrix = refined_matrix
        inliers = refined
        residuals = np.linalg.norm(design @ matrix.T - action, axis=1)
        inliers = residuals <= threshold
    inlier_residuals = residuals[inliers]
    inlier_count = int(inliers.sum())
    if inlier_count < max(3, int(min_inliers)):
        base["failure_reason"] = "insufficient_affine_inliers_after_refit"
        return base
    base.update(
        {
            "support_count": support_count,
            "inlier_count": inlier_count,
            "inlier_ratio": float(inlier_count / support_count),
            "median_residual_px": float(np.median(inlier_residuals)),
            "rmse_residual_px": float(np.sqrt(np.mean(inlier_residuals**2))),
            "max_inlier_residual_px": float(np.max(inlier_residuals)),
            "coefficients": matrix.tolist(),
            "inlier_mask": inliers.tolist(),
            "status": "FIT",
            "failure_reason": "",
        }
    )
    return base


def _apply_affine(coefficients: Sequence[Sequence[float]], x: float, y: float) -> tuple[float, float]:
    matrix = np.asarray(coefficients, dtype=np.float64).reshape(2, 3)
    point = matrix @ np.asarray([x, y, 1.0], dtype=np.float64)
    return float(point[0]), float(point[1])


def _convex_hull(points: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    ordered = sorted(set((float(point[0]), float(point[1])) for point in points))
    if len(ordered) <= 2:
        return ordered

    def cross(origin: tuple[float, float], left: tuple[float, float], right: tuple[float, float]) -> float:
        return (left[0] - origin[0]) * (right[1] - origin[1]) - (left[1] - origin[1]) * (right[0] - origin[0])

    lower: list[tuple[float, float]] = []
    for point in ordered:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], point) <= 0.0:
            lower.pop()
        lower.append(point)
    upper: list[tuple[float, float]] = []
    for point in reversed(ordered):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], point) <= 0.0:
            upper.pop()
        upper.append(point)
    return lower[:-1] + upper[:-1]


def _inside_convex_hull(point: tuple[float, float], hull: Sequence[Sequence[float]]) -> bool:
    if len(hull) < 3:
        return False
    signs = []
    for index, start in enumerate(hull):
        end = hull[(index + 1) % len(hull)]
        cross = (float(end[0]) - float(start[0])) * (point[1] - float(start[1])) - (
            float(end[1]) - float(start[1])
        ) * (point[0] - float(start[0]))
        if abs(cross) > 1e-7:
            signs.append(cross > 0.0)
    return not signs or all(value == signs[0] for value in signs)


def _fixation_id_for_event(
    event: Mapping[str, Any],
    classified: Mapping[int, Mapping[str, Any]],
    mapped_by_sample: Mapping[int, Mapping[str, Any]],
    snapshots: Mapping[int, Mapping[str, Any]],
    *,
    sorted_sample_ids: Sequence[int] | None = None,
    fixation_ids_by_event: Mapping[str, set[int]] | None = None,
) -> int | None:
    start_id, end_id = event.get("start_sample_id"), event.get("end_sample_id")
    matched: set[int] = set()
    if start_id is not None and end_id is not None:
        if sorted_sample_ids is None:
            sorted_sample_ids = sorted(classified)
        lo = bisect.bisect_left(sorted_sample_ids, int(start_id))
        hi = bisect.bisect_right(sorted_sample_ids, int(end_id))
        for sample_id in sorted_sample_ids[lo:hi]:
            mapped = mapped_by_sample.get(sample_id)
            mapped_fixation_id = _integer(mapped.get("fixation_id")) if mapped else None
            if mapped_fixation_id is not None and mapped_fixation_id > 0:
                matched.add(mapped_fixation_id)
            classification = classified.get(sample_id)
            if classification:
                snap_fixation_id = _integer(snapshots.get(sample_id, {}).get("fixation_id"))
                if snap_fixation_id is not None and snap_fixation_id > 0:
                    matched.add(snap_fixation_id)
    if len(matched) == 1:
        return next(iter(matched))
    event_id = str(event.get("event_id") or "")
    if fixation_ids_by_event is None:
        fixation_ids_by_event = _fixation_ids_by_event(mapped_by_sample)
    event_fix_ids = set(fixation_ids_by_event.get(event_id, set()))
    event_fix_ids.discard(None)
    return next(iter(event_fix_ids)) if len(event_fix_ids) == 1 else None


def _fixation_ids_by_event(
    mapped_by_sample: Mapping[int, Mapping[str, Any]],
) -> dict[str, set[int]]:
    index: dict[str, set[int]] = {}
    for row in mapped_by_sample.values():
        fixation_id = _integer(row.get("fixation_id"))
        if fixation_id is None:
            continue
        index.setdefault(str(row.get("event_id") or ""), set()).add(fixation_id)
    return index


# ---------------------------------------------------------------------------
# Complete sample coverage: temporal-neighbour fill
# ---------------------------------------------------------------------------
FILL_MAPPING_SOURCE = "TEMPORAL_NEIGHBOR_FILL"


def _similarity_fit(scene: np.ndarray, action: np.ndarray) -> np.ndarray | None:
    """Least-squares 2-D similarity ``action = [[a, -b], [b, a]] @ scene + t``."""
    if len(scene) < 2:
        return None
    rows = np.zeros((2 * len(scene), 4), dtype=np.float64)
    rows[0::2, 0] = scene[:, 0]
    rows[0::2, 1] = -scene[:, 1]
    rows[0::2, 2] = 1.0
    rows[1::2, 0] = scene[:, 1]
    rows[1::2, 1] = scene[:, 0]
    rows[1::2, 3] = 1.0
    target = action.reshape(-1)
    try:
        params, *_ = np.linalg.lstsq(rows, target, rcond=None)
    except np.linalg.LinAlgError:
        return None
    a, b, tx, ty = (float(value) for value in params)
    if not all(math.isfinite(value) for value in (a, b, tx, ty)) or math.hypot(a, b) <= 1e-6:
        return None
    return np.asarray([[a, -b, tx], [b, a, ty]], dtype=np.float64)


def _robust_similarity(scene: np.ndarray, action: np.ndarray) -> np.ndarray | None:
    model = _similarity_fit(scene, action)
    if model is None or len(scene) < 5:
        return model
    for _ in range(2):  # trim the worst residuals twice
        predicted = scene @ model[:, :2].T + model[:, 2]
        residual = np.linalg.norm(predicted - action, axis=1)
        keep = residual <= np.quantile(residual, 0.8)
        if int(keep.sum()) < 3:
            break
        refit = _similarity_fit(scene[keep], action[keep])
        if refit is None:
            break
        model = refit
    return model


def fill_unmapped_from_temporal_neighbors(
    rows: list[dict[str, Any]],
    *,
    window_samples: int = 24,
    max_gap_sec: float = 5.0,
    min_spread_px: float = 40.0,
    max_residual_px: float = 60.0,
    base_confidence: float = 0.3,
) -> dict[str, int]:
    """Give every valid gaze sample an action coordinate.

    Rows that already hold a finite action coordinate are donors. A row with a
    valid scene gaze but no coordinate receives one from the nearest donors in
    time: a local similarity fit when they span enough of the scene, otherwise
    the donors' median offset under the run-level similarity. Filled rows are
    always low-confidence review candidates, never evidence-backed.
    """
    count = len(rows)
    stats = {"filled": 0, "filled_similarity": 0, "filled_translation": 0, "unfillable": 0}
    if count == 0:
        return stats
    times = np.full(count, np.nan)
    scene = np.full((count, 2), np.nan)
    action = np.full((count, 2), np.nan)
    gaze_ok = np.zeros(count, dtype=bool)
    frame_ok = np.zeros(count, dtype=bool)
    for index, row in enumerate(rows):
        time_sec = _finite(row.get("scene_time_sec"))
        if time_sec is None:
            session = _finite(row.get("t_session_us"))
            time_sec = session / 1_000_000.0 if session is not None else None
        if time_sec is not None:
            times[index] = time_sec
        sx, sy = _finite(row.get("scene_gaze_x")), _finite(row.get("scene_gaze_y"))
        if sx is not None and sy is not None:
            scene[index] = (sx, sy)
        ax, ay = _finite(row.get("action_gaze_x")), _finite(row.get("action_gaze_y"))
        if ax is not None and ay is not None:
            action[index] = (ax, ay)
        gaze_ok[index] = (
            _bool_value(row.get("gaze_valid", True))
            and sx is not None
            and sy is not None
            and time_sec is not None
        )
        action_frame = _integer(row.get("action_frame"))
        frame_ok[index] = action_frame is not None and action_frame >= 0 and not _bool_value(
            row.get("outside_action_frame", False)
        )
    has_action = np.isfinite(action).all(axis=1)
    donor_mask = has_action & gaze_ok
    target_mask = gaze_ok & ~has_action & frame_ok
    stats["unfillable"] = int((gaze_ok & ~has_action & ~frame_ok).sum())
    if not target_mask.any():
        return stats
    donor_idx = np.flatnonzero(donor_mask)
    if donor_idx.size == 0:
        stats["unfillable"] += int(target_mask.sum())
        return stats
    order = np.argsort(times[donor_idx], kind="stable")
    donor_idx = donor_idx[order]
    donor_t = times[donor_idx]
    donor_scene = scene[donor_idx]
    donor_action = action[donor_idx]
    global_model = _robust_similarity(donor_scene, donor_action)
    if global_model is None:
        scale = 1.0
        global_model = np.asarray([[scale, 0.0, 0.0], [0.0, scale, 0.0]], dtype=np.float64)
    half = max(1, int(window_samples) // 2)
    fits: dict[int, tuple[str, np.ndarray, int]] = {}

    def local_fit(position: int) -> tuple[str, np.ndarray, int]:
        cached = fits.get(position)
        if cached is not None:
            return cached
        lo = max(0, position - half)
        hi = min(donor_idx.size, position + half)
        local_scene = donor_scene[lo:hi]
        local_action = donor_action[lo:hi]
        spread = float(np.ptp(local_scene, axis=0).max()) if len(local_scene) else 0.0
        model = None
        method = "translation"
        if len(local_scene) >= 3 and spread >= min_spread_px:
            candidate = _robust_similarity(local_scene, local_action)
            if candidate is not None:
                predicted = local_scene @ candidate[:, :2].T + candidate[:, 2]
                residual = float(np.median(np.linalg.norm(predicted - local_action, axis=1)))
                if residual <= max_residual_px:
                    model, method = candidate, "similarity"
        if model is None:
            linear = global_model[:, :2]
            offset = np.median(local_action - local_scene @ linear.T, axis=0)
            model = np.column_stack((linear, offset))
        result = (method, model, int(len(local_scene)))
        fits[position] = result
        return result

    for index in np.flatnonzero(target_mask):
        t = times[index]
        position = int(np.searchsorted(donor_t, t))
        before = donor_t[position - 1] if position > 0 else -math.inf
        after = donor_t[position] if position < donor_t.size else math.inf
        nearest_dt = float(min(abs(t - before), abs(after - t)))
        if not math.isfinite(nearest_dt) or nearest_dt > max_gap_sec:
            stats["unfillable"] += 1
            continue
        method, model, donor_count = local_fit(position)
        x, y = (model[:, :2] @ scene[index] + model[:, 2]).tolist()
        if not (math.isfinite(x) and math.isfinite(y)):
            stats["unfillable"] += 1
            continue
        row = rows[index]
        previous_reason = str(row.get("mapping_reason") or row.get("mapping_transform_failure_reason") or "")
        confidence = float(base_confidence * math.exp(-nearest_dt))
        row.update(
            {
                "action_gaze_x": x,
                "action_gaze_y": y,
                "action_gaze_x_raw": x,
                "action_gaze_y_raw": y,
                "transfer_source": "temporal_neighbor_fill",
                "mapping_source": FILL_MAPPING_SOURCE,
                "mapping_status": "MANUAL_REVIEW_REQUIRED",
                "mapping_reason": "temporal_neighbor_fill",
                "mapping_method": f"temporal_neighbor_{method}",
                "mapping_transform_source": "temporal_neighbor_samples",
                "mapping_transform_model": f"{method}_2d",
                "mapping_transform_failure_reason": previous_reason,
                "confidence_level": "VERY_LOW",
                "mapping_confidence": confidence,
                "manual_review_required": True,
                "evidence_backed": False,
                "candidate_available": True,
                "valid": False,
                "coordinate_space": "action_camera_pixel",
                "fill_method": method,
                "fill_donor_count": donor_count,
                "fill_nearest_donor_dt_sec": nearest_dt,
                "fill_previous_reason": previous_reason,
            }
        )
        stats["filled"] += 1
        stats[f"filled_{method}"] += 1
    return stats


def _finite_or_none(value: Any) -> float | None:
    number = _finite(value)
    return number


def _row_for_post_sample(
    sample: Mapping[str, Any],
    event_info: Mapping[str, Any],
    *,
    analysis_source_id: str = "",
    parent_fixation_id: int | None,
    frame_info: Mapping[str, Any] | None,
    status: str,
    reason: str,
    action_xy: tuple[float, float] | None,
    transform_id: str,
    transform_record: Mapping[str, Any] | None = None,
    action_frame_count: int | None = None,
) -> dict[str, Any]:
    sample_id = _sample_id(sample)
    scene_frame = _integer(_first(sample, "scene_frame_index", "scene_frame"))
    source_time = _integer(_first(sample, "t_session_us", "event_timestamp"))
    event_record = event_info.get("event_record") or {}
    event_raw = event_record.get("raw") if isinstance(event_record, Mapping) else {}
    event_raw = event_raw if isinstance(event_raw, Mapping) else {}
    scene_x = _finite(_first(sample, "gaze_x_px", "scene_gaze_x", "gaze_x"))
    scene_y = _finite(_first(sample, "gaze_y_px", "scene_gaze_y", "gaze_y"))
    action_frame = _integer(frame_info.get("action_frame")) if frame_info else None
    action_time = _finite(frame_info.get("action_time_sec")) if frame_info else None
    gaze_valid = _bool_value(_first(sample, "gaze_valid"))
    x, y = action_xy if action_xy is not None else (None, None)
    return {
        "sample_id": sample_id,
        "analysis_source_id": str(sample.get("analysis_source_id") or analysis_source_id or ""),
        "timestamp": _integer(_first(sample, "timestamp_us", "timestamp")),
        "source_row_number": _first(sample, "source_row_number"),
        "source_timestamp_ms": _first(sample, "source_timestamp_ms"),
        "timestamp_occurrence": _first(sample, "timestamp_occurrence"),
        "t_session_us": source_time,
        "scene_time_sec": _finite(frame_info.get("scene_time_sec")) if frame_info else _finite(sample.get("scene_time_sec")),
        "action_time_sec": action_time,
        "event_timestamp": source_time,
        "event_type": str(event_info.get("event_type") or "unknown"),
        "event_id": str(event_info.get("event_id") or ""),
        "vendor_event_type": _first(sample, "vendor_event_type"),
        "source_event_type": _first(event_raw, "event_type", "source_event_type", "vendor_event_type"),
        "event_source_kind": str(_first(sample, "event_source_kind") or event_info.get("source_kind") or _first(event_raw, "source_kind", "event_source_kind") or ""),
        "event_source_id": str(_first(sample, "event_source_id") or event_info.get("source_id") or _first(event_raw, "source_id", "event_source_id", "source_event_id") or ""),
        "source_onset_us": _first(event_raw, "source_onset_us", "onset_us"),
        "source_offset_us": _first(event_raw, "source_offset_us", "offset_us"),
        "source_duration_us": _first(event_raw, "source_duration_us", "duration_us"),
        "duration_us": _first(event_raw, "source_duration_us", "duration_us"),
        "scene_frame": scene_frame,
        "action_frame": action_frame,
        "fixation_id": 0,
        "parent_transform_fixation_id": parent_fixation_id,
        "mapping_transform_source_sample_id": (
            _integer(transform_record.get("source_sample_id")) if transform_record else None
        ),
        "mapping_transform_offset_age_sec": (
            _finite(transform_record.get("offset_age_sec")) if transform_record else None
        ),
        "scene_gaze_x": scene_x,
        "scene_gaze_y": scene_y,
        "action_gaze_x": x,
        "action_gaze_y": y,
        "action_gaze_x_raw": x,
        "action_gaze_y_raw": y,
        "gaze_valid": gaze_valid,
        "valid": False,
        "mapping_source": "POST_FIXATION_AFFINE" if x is not None and y is not None else "UNMAPPED",
        "mapping_status": status,
        "mapping_reason": reason,
        "mapping_method": "post_fixation_full_affine_2d",
        "mapping_transform_id": transform_id,
        "mapping_transform_model": "full_affine_2d",
        "mapping_transform_source": "saved_keyframe_visual_controls",
        "mapping_transform_failure_reason": "" if status == "MAPPED" else reason,
        "manual_review_required": x is not None and y is not None,
        "evidence_backed": False,
        "candidate_available": x is not None and y is not None,
        "confidence_level": "LOW" if x is not None and y is not None else "UNAVAILABLE",
        "coordinate_space": "action_camera_pixel" if x is not None and y is not None else "",
        "membership_status": str(event_info.get("membership_status") or ""),
        "outside_control_support": "outside_control_support" in str(reason),
        "frame_map_status": str(frame_info.get("mapping_status") or "") if frame_info else "MISSING",
        "outside_action_frame": bool(
            frame_info is None
            or frame_info.get("mapping_status") != "MAPPED"
            or action_frame is None
            or action_frame < 0
            or (action_frame_count is not None and action_frame >= action_frame_count)
            or reason in {"pinned_frame_map_out_of_range", "action_frame_out_of_range"}
        ),
    }


def postprocess_completed_run(
    *,
    run_dir: str | Path,
    canonical_samples: Any,
    event_projection: Any,
    vendor_events: Any,
    frame_sync_map: Any,
    output_dir: str | Path,
    action_frame_count: int | None = None,
    residual_threshold_px: float = 5.0,
    min_inliers: int = 4,
    keep_pre_first_fixation_samples: bool = False,
    fill_unmapped_samples: bool = False,
) -> PostFixationMappingResult:
    """Create a separate combined sample CSV and audit manifest.

    Existing run artifacts are read only. The output directory must be outside
    the run directory tree and must not already contain the target artifacts.
    """
    root = Path(run_dir).expanduser().resolve()
    output = Path(output_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Completed run directory does not exist: {root}")
    if output == root or root in output.parents:
        raise ValueError("Post-fixation output must be in a separate directory outside the run tree.")
    result_path = output / RESULT_FILENAME
    manifest_path = output / MANIFEST_FILENAME
    output.mkdir(parents=True, exist_ok=True)
    if result_path.exists() or manifest_path.exists():
        raise FileExistsError("Post-fixation output artifacts already exist; choose a new output directory.")

    mapped_path = root / "gaze_transfer_results.csv"
    controls_path = root / "post_fixation_visual_controls.json"
    if not mapped_path.is_file() or not controls_path.is_file():
        raise ValueError("Completed run is missing gaze_transfer_results.csv or post_fixation_visual_controls.json.")
    mapped_rows, mapped_input = _read_records(mapped_path)
    analysis_source_id = next(
        (
            str(row.get("analysis_source_id") or "").strip()
            for row in mapped_rows
            if str(row.get("analysis_source_id") or "").strip()
        ),
        "",
    )
    snapshots_list, controls_input = _load_controls(controls_path)
    samples, samples_input = _read_records(canonical_samples)
    event_rows, events_input = _read_records(event_projection)
    vendor_event_rows, vendor_events_input = _read_records(vendor_events)
    frame_map, frame_map_input = _load_frame_map(frame_sync_map)
    provenance_path = root / "mapping_provenance.json"
    run_provenance: dict[str, Any] = {}
    provenance_input: dict[str, Any] = {"path": str(provenance_path), "sha256": None}
    if provenance_path.is_file():
        run_provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        provenance_input["sha256"] = _sha256(provenance_path)
    scene_dimensions = run_provenance.get("scene_video") or {}
    action_dimensions = run_provenance.get("action_video") or {}
    scene_width = _integer(scene_dimensions.get("width"))
    scene_height = _integer(scene_dimensions.get("height"))
    action_width = _integer(action_dimensions.get("width"))
    action_height = _integer(action_dimensions.get("height"))
    if action_frame_count is None:
        action_frame_count = _integer(action_dimensions.get("frame_count"))
    pinned_map = ((run_provenance.get("temporal_map") or {}).get("frame_sync_map") or {})
    expected_map_sha = str(pinned_map.get("sha256") or "").strip().casefold()
    actual_map_sha = str(frame_map_input.get("sha256") or "").strip().casefold()
    if expected_map_sha and expected_map_sha != actual_map_sha:
        raise ValueError("Supplied frame map does not match the completed run's pinned frame-map SHA-256.")

    merged_event_rows = _merge_projection_and_vendor_events(event_rows, vendor_event_rows)
    classified, events = _classify_samples(samples, merged_event_rows)
    projection_by_identity: dict[str, dict[str, Any]] = {}
    for event in events:
        for key in _identity_keys(event["raw"]):
            projection_by_identity.setdefault(key, event)
    for info in classified.values():
        if info.get("event_record") is not None:
            continue
        sample_event_id = str(info.get("event_id") or "").strip()
        if sample_event_id and sample_event_id in projection_by_identity:
            info["event_record"] = projection_by_identity[sample_event_id]
    sample_by_id = {sample_id: info["raw"] for sample_id, info in classified.items()}
    ordered_ids = sorted(classified)
    if not ordered_ids:
        raise ValueError("Canonical gaze input contains no samples.")
    fixation_events = [event for event in events if event["event_type"] == "fixation"]
    fixation_events.sort(
        key=lambda event: (
            event["source_onset_us"] if event["source_onset_us"] is not None else math.inf,
            event["start_sample_id"] if event["start_sample_id"] is not None else math.inf,
            event["event_id"],
        )
    )
    if not fixation_events:
        raise ValueError("Event projection contains no fixation events with exact sample boundaries.")
    first_fix_start = fixation_events[0]["start_sample_id"]
    if first_fix_start is None:
        raise ValueError("First fixation event has no exact start_sample_id.")
    retained_ids = (
        list(ordered_ids)
        if keep_pre_first_fixation_samples
        else [sample_id for sample_id in ordered_ids if sample_id >= first_fix_start]
    )
    dropped_pre_first = len(ordered_ids) - len(retained_ids)

    mapped_by_sample: dict[int, dict[str, Any]] = {}
    for row in mapped_rows:
        sample_id = _integer(row.get("sample_id"))
        if sample_id is None:
            continue
        if sample_id in mapped_by_sample:
            raise ValueError(f"Completed fixation results contain duplicate sample_id {sample_id}.")
        mapped_by_sample[sample_id] = dict(row)
    snapshots_by_fixation: dict[int, dict[str, Any]] = {}
    snapshots_by_source_sample: dict[int, dict[str, Any]] = {}
    transform_records: dict[int, dict[str, Any]] = {}
    for snapshot in snapshots_list:
        fixation_id = _integer(snapshot.get("fixation_id"))
        source_sample = _integer(snapshot.get("source_sample_id"))
        if fixation_id is None or fixation_id <= 0 or source_sample is None:
            continue
        if fixation_id in snapshots_by_fixation:
            raise ValueError(f"Control export has multiple representative snapshots for fixation {fixation_id}.")
        snapshots_by_fixation[fixation_id] = snapshot
        snapshots_by_source_sample[source_sample] = snapshot
        fit = fit_robust_affine(
            snapshot.get("scene_xy") or [],
            snapshot.get("action_xy") or [],
            snapshot.get("confidence") or [],
            residual_threshold_px=residual_threshold_px,
            min_inliers=min_inliers,
        )
        source_sample_id = source_sample
        source_sample_record = sample_by_id.get(source_sample_id)
        source_session_us = _integer(_first(source_sample_record or {}, "t_session_us", "event_timestamp"))
        source_time = source_session_us / 1_000_000.0 if source_session_us is not None else _finite(snapshot.get("source_time_sec"))
        scene_basis_time = _finite(snapshot.get("source_time_sec"))
        inlier_mask = fit.get("inlier_mask") or []
        support_hull = _convex_hull(
            [point for point, inlier in zip(snapshot.get("scene_xy") or [], inlier_mask) if inlier]
        )
        transform_records[fixation_id] = {
            "fixation_id": fixation_id,
            "model": fit["model"],
            "coefficients": fit["coefficients"],
            "status": fit["status"],
            "failure_reason": fit["failure_reason"],
            "support_count": fit["support_count"],
            "inlier_count": fit["inlier_count"],
            "inlier_ratio": fit["inlier_ratio"],
            "median_residual_px": fit["median_residual_px"],
            "rmse_residual_px": fit["rmse_residual_px"],
            "max_inlier_residual_px": fit["max_inlier_residual_px"],
            "scene_support_hull_xy": support_hull,
            "source_sample_id": source_sample_id,
            "source_scene_frame": _integer(snapshot.get("source_scene_frame")),
            "source_action_frame": _integer(snapshot.get("source_action_frame")),
            "source_time_sec": source_time,
            "source_time_us": source_session_us if source_session_us is not None else (int(round(source_time * 1_000_000)) if source_time is not None else None),
            "source_scene_time_sec": scene_basis_time,
            "control_state_transform_id": str(snapshot.get("control_state_transform_id") or ""),
            "seed_sample_id": _integer(snapshot.get("seed_sample_id")),
            "applied": False,
            "applied_sample_count": 0,
            "manual_review_sample_count": 0,
            "offset_age_sec": None,
            "interval_start_us": None,
            "interval_end_exclusive_us": None,
        }
        action_diagonal = (
            math.hypot(action_width, action_height)
            if action_width is not None and action_height is not None
            else None
        )
        transform_records[fixation_id]["rmse_residual_normalized"] = (
            fit["rmse_residual_px"] / action_diagonal
            if fit["rmse_residual_px"] is not None and action_diagonal
            else None
        )
        transform_records[fixation_id]["median_residual_normalized"] = (
            fit["median_residual_px"] / action_diagonal
            if fit["median_residual_px"] is not None and action_diagonal
            else None
        )

    unresolved_transform_records: list[dict[str, Any]] = []
    fixation_ids_by_event = _fixation_ids_by_event(mapped_by_sample)
    for event in fixation_events:
        fixation_id = _fixation_id_for_event(
            event,
            classified,
            mapped_by_sample,
            snapshots_by_source_sample,
            sorted_sample_ids=ordered_ids,
            fixation_ids_by_event=fixation_ids_by_event,
        )
        event["parent_transform_fixation_id"] = fixation_id
        if fixation_id is None:
            unresolved_transform_records.append(
                {
                    "fixation_id": None,
                    "event_id": event.get("event_id"),
                    "model": "full_affine_2d",
                    "coefficients": None,
                    "status": "NO_SNAPSHOT",
                    "failure_reason": "fixation_identity_unresolved",
                    "support_count": 0,
                    "inlier_count": 0,
                    "inlier_ratio": 0.0,
                    "source_sample_start_id": event.get("start_sample_id"),
                    "source_sample_end_id": event.get("end_sample_id"),
                    "applied": False,
                    "applied_sample_count": 0,
                    "manual_review_sample_count": 0,
                }
            )
        elif fixation_id not in transform_records:
            transform_records[fixation_id] = {
                "fixation_id": fixation_id,
                "event_id": event.get("event_id"),
                "model": "full_affine_2d",
                "coefficients": None,
                "status": "NO_SNAPSHOT",
                "failure_reason": "no_accepted_control_snapshot",
                "support_count": 0,
                "inlier_count": 0,
                "inlier_ratio": 0.0,
                "median_residual_px": None,
                "rmse_residual_px": None,
                "max_inlier_residual_px": None,
                "scene_support_hull_xy": [],
                "source_sample_id": None,
                "source_scene_frame": None,
                "source_action_frame": None,
                "source_time_sec": None,
                "source_time_us": None,
                "source_scene_time_sec": None,
                "control_state_transform_id": "",
                "seed_sample_id": None,
                "applied": False,
                "applied_sample_count": 0,
                "manual_review_sample_count": 0,
                "offset_age_sec": None,
                "interval_start_us": event.get("source_offset_us"),
                "interval_end_exclusive_us": None,
                "rmse_residual_normalized": None,
                "median_residual_normalized": None,
            }

    sample_times = {
        sample_id: _integer(_first(classified[sample_id]["raw"], "t_session_us", "timestamp_us"))
        for sample_id in retained_ids
    }
    valid_sample_times = [value for value in sample_times.values() if value is not None]
    recording_end_us = max(valid_sample_times) if valid_sample_times else None

    # Establish one interval per fixation. The interval owns only the transform
    # for that fixation; a missing fit never falls back to an earlier fixation.
    intervals: list[dict[str, Any]] = []
    for index, event in enumerate(fixation_events):
        next_event = fixation_events[index + 1] if index + 1 < len(fixation_events) else None
        offset_us = event["source_offset_us"]
        next_onset_us = next_event["source_onset_us"] if next_event else None
        start_sample_id = event["end_sample_id"]
        next_start_id = next_event["start_sample_id"] if next_event else None
        fixation_id = event.get("parent_transform_fixation_id")
        transform = transform_records.get(fixation_id) if fixation_id is not None else None
        interval = {
            "event": event,
            "fixation_id": fixation_id,
            "transform": transform,
            "has_next_event": next_event is not None,
            "offset_us": offset_us,
            "next_onset_us": next_onset_us,
            "end_sample_id": start_sample_id,
            "next_start_sample_id": next_start_id,
            "recording_end_us": recording_end_us,
        }
        intervals.append(interval)
        if transform is not None:
            transform["interval_start_us"] = offset_us
            transform["interval_end_exclusive_us"] = next_onset_us
            source_us = transform.get("source_time_us")
            if offset_us is not None and source_us is not None:
                transform["offset_age_sec"] = float((offset_us - source_us) / 1_000_000.0)

    # Intervals are ordered by fixation onset; look the owning interval up by
    # time instead of scanning every interval for every sample.
    interval_offsets = [
        interval["offset_us"] if interval["offset_us"] is not None else -math.inf
        for interval in intervals
    ]
    offsets_sorted = all(
        left <= right for left, right in zip(interval_offsets, interval_offsets[1:])
    )

    def _interval_matches(interval: Mapping[str, Any], sample_id: int, sample_time: int | None) -> bool:
        offset_us = interval["offset_us"]
        next_onset_us = interval["next_onset_us"]
        if sample_time is not None and offset_us is not None:
            if not interval["has_next_event"]:
                right_ok = interval["recording_end_us"] is not None and sample_time <= interval["recording_end_us"]
            elif next_onset_us is not None:
                right_ok = sample_time < next_onset_us
            else:
                right_ok = interval["next_start_sample_id"] is not None and sample_id < interval["next_start_sample_id"]
            return bool(sample_time >= offset_us and right_ok)
        if interval["end_sample_id"] is not None:
            right_sample_ok = sample_id < interval["next_start_sample_id"] if interval["next_start_sample_id"] is not None else True
            return bool(sample_id > interval["end_sample_id"] and right_sample_ok)
        return False

    def _find_interval(sample_id: int, sample_time: int | None) -> dict[str, Any] | None:
        if sample_time is None or not offsets_sorted:
            return next(
                (item for item in intervals if _interval_matches(item, sample_id, sample_time)),
                None,
            )
        position = bisect.bisect_right(interval_offsets, sample_time)
        # Earliest matching interval wins, as in a linear scan; overlapping
        # fixations can only make a few neighbours eligible.
        for candidate in range(max(0, position - 3), position):
            if _interval_matches(intervals[candidate], sample_id, sample_time):
                return intervals[candidate]
        # Intervals without timing fall back to the sample-ID rule.
        for candidate in range(position, min(len(intervals), position + 1)):
            if intervals[candidate]["offset_us"] is None and _interval_matches(intervals[candidate], sample_id, sample_time):
                return intervals[candidate]
        return None

    mapped_count = 0
    combined_rows: list[dict[str, Any]] = []
    for sample_id in retained_ids:
        info = classified[sample_id]
        sample = info["raw"]
        event_type = str(info["event_type"])
        if event_type == "fixation":
            original = mapped_by_sample.get(sample_id)
            if original is not None:
                # Keep every original field and value from the fixation mapper.
                row = dict(original)
            else:
                row = _row_for_post_sample(
                    sample, info, analysis_source_id=analysis_source_id,
                    parent_fixation_id=None, frame_info=None,
                    status="UNMAPPED", reason="fixation_sample_missing_from_completed_run",
                    action_xy=None, transform_id="",
                )
            combined_rows.append(row)
            continue

        sample_time = sample_times.get(sample_id)
        assigned_interval = _find_interval(sample_id, sample_time)

        scene_frame = _integer(_first(sample, "scene_frame_index", "scene_frame"))
        frame_info = frame_map.get(scene_frame) if scene_frame is not None else None
        if event_type not in {"saccade", "unknown"}:
            row = _row_for_post_sample(
                sample, info, analysis_source_id=analysis_source_id,
                parent_fixation_id=None, frame_info=frame_info,
                status="UNMAPPED", reason="event_type_excluded_from_poststage",
                action_xy=None, transform_id="",
            )
            combined_rows.append(row)
            continue
        if assigned_interval is None:
            row = _row_for_post_sample(
                sample, info, analysis_source_id=analysis_source_id,
                parent_fixation_id=None, frame_info=frame_info,
                status="UNMAPPED", reason="outside_post_fixation_interval",
                action_xy=None, transform_id="",
            )
            combined_rows.append(row)
            continue

        parent_fixation_id = assigned_interval["fixation_id"]
        transform = assigned_interval["transform"]
        reason = ""
        status = "UNMAPPED"
        action_xy = None
        transform_id = f"post-fixation:fixation:{parent_fixation_id}" if parent_fixation_id else ""
        if not _bool_value(sample.get("gaze_valid")):
            reason = "invalid_gaze_sample"
        elif _finite(_first(sample, "gaze_x_px", "scene_gaze_x", "gaze_x")) is None or _finite(_first(sample, "gaze_y_px", "scene_gaze_y", "gaze_y")) is None:
            reason = "invalid_gaze_coordinate"
        elif transform is None:
            reason = "parent_fixation_identity_unresolved" if parent_fixation_id is None else "parent_fixation_transform_missing"
        elif transform.get("status") != "FIT" or transform.get("coefficients") is None:
            reason = str(transform.get("failure_reason") or "parent_fixation_transform_unsupported")
        else:
            if frame_info is None:
                reason = "pinned_frame_map_missing_scene_frame"
            elif frame_info.get("mapping_status") != "MAPPED":
                reason = f"pinned_frame_map_{str(frame_info.get('mapping_status') or 'unmapped').casefold()}"
            elif frame_info.get("action_frame") is None or int(frame_info["action_frame"]) < 0:
                reason = "pinned_frame_map_out_of_range"
            elif action_frame_count is not None and int(frame_info["action_frame"]) >= int(action_frame_count):
                reason = "action_frame_out_of_range"
            else:
                gx = float(_first(sample, "gaze_x_px", "scene_gaze_x", "gaze_x"))
                gy = float(_first(sample, "gaze_y_px", "scene_gaze_y", "gaze_y"))
                action_xy = _apply_affine(transform["coefficients"], gx, gy)
                status = "MAPPED"
                review_reasons = ["post_fixation_transform_extrapolation"]
                if (
                    scene_width is not None
                    and scene_height is not None
                    and not (0.0 <= gx < scene_width and 0.0 <= gy < scene_height)
                ):
                    review_reasons.append("outside_scene_bounds")
                if not _inside_convex_hull((gx, gy), transform.get("scene_support_hull_xy") or []):
                    review_reasons.append("outside_control_support")
                if (
                    action_width is not None
                    and action_height is not None
                    and not (0.0 <= action_xy[0] < action_width and 0.0 <= action_xy[1] < action_height)
                ):
                    review_reasons.append("outside_action_bounds")
                reason = ";".join(review_reasons)
                transform["applied"] = True
                transform["applied_sample_count"] = int(transform["applied_sample_count"]) + 1
                transform["manual_review_sample_count"] = int(transform.get("manual_review_sample_count", 0)) + 1
                mapped_count += 1
        if reason and action_xy is None:
            status = "UNMAPPED"
        row = _row_for_post_sample(
            sample, info, analysis_source_id=analysis_source_id,
            parent_fixation_id=parent_fixation_id, frame_info=frame_info,
            status=status, reason=reason, action_xy=action_xy, transform_id=transform_id,
            transform_record=transform, action_frame_count=action_frame_count,
        )
        combined_rows.append(row)

    fill_stats = (
        fill_unmapped_from_temporal_neighbors(combined_rows)
        if fill_unmapped_samples
        else {"filled": 0, "filled_similarity": 0, "filled_translation": 0, "unfillable": 0}
    )

    # The complete output is sample-preserving from the first exact fixation
    # start ID onward, with stable ID order and no synthetic rows.
    actual_ids = [_integer(row.get("sample_id")) for row in combined_rows]
    if actual_ids != retained_ids:
        raise AssertionError("Combined output does not preserve the retained canonical sample IDs/order.")
    output_fields: list[str] = []
    seen_fields: set[str] = set()
    for row in itertools.chain(mapped_rows, combined_rows):
        for key in row:
            if key not in seen_fields:
                seen_fields.add(key)
                output_fields.append(key)
    output_fields.extend(
        key for key in ("parent_transform_fixation_id", "membership_status") if key not in output_fields
    )
    with result_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=output_fields, extrasaction="ignore")
        writer.writeheader()
        for row in combined_rows:
            writer.writerow({key: row.get(key, "") for key in output_fields})

    manifest = {
        "schema": SCHEMA,
        "generated_by": "headgaze_v01.application.post_fixation_mapping",
        "stage_order": ["completed_keyframe_mast3r_fixation_mapping", "separate_post_fixation_affine_mapping"],
        "fixation_mapping_modified": False,
        "model_calls_in_poststage": {"mast3r": 0, "lk": 0, "cotracker": 0},
        "model_choice": "deterministic_robust_full_affine_2d",
        "scene_dimensions_px": {"width": scene_width, "height": scene_height},
        "action_dimensions_px": {"width": action_width, "height": action_height},
        "residual_threshold_px": float(residual_threshold_px),
        "minimum_inliers": int(min_inliers),
        "inputs": {
            "fixation_results": mapped_input,
            "visual_controls": controls_input,
            "canonical_samples": samples_input,
            "event_projection": events_input,
            "vendor_events": vendor_events_input,
            "pinned_frame_sync_map": frame_map_input,
            "mapping_provenance": provenance_input,
        },
        "output": {
            "result_csv": RESULT_FILENAME,
            "result_sha256": _sha256(result_path),
            "sample_count": len(combined_rows),
            "mapped_poststage_sample_count": mapped_count,
            "dropped_pre_first_fixation_sample_count": dropped_pre_first,
            "temporal_neighbor_filled_sample_count": int(fill_stats["filled"]),
            "temporal_neighbor_fill_similarity_count": int(fill_stats["filled_similarity"]),
            "temporal_neighbor_fill_translation_count": int(fill_stats["filled_translation"]),
            "valid_gaze_without_coordinate_count": int(fill_stats["unfillable"]),
            "fixation_rows_preserved_from_source_count": sum(
                1 for row in combined_rows if str(row.get("event_type") or "").casefold() == "fixation" and _integer(row.get("sample_id")) in mapped_by_sample
            ),
        },
        "transform_records": [transform_records[key] for key in sorted(transform_records)]
        + unresolved_transform_records,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return PostFixationMappingResult(
        result_csv=result_path,
        manifest_json=manifest_path,
        sample_count=len(combined_rows),
        mapped_poststage_count=mapped_count,
        transform_count=len(transform_records) + len(unresolved_transform_records),
        dropped_pre_first_count=dropped_pre_first,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--canonical-samples", required=True, type=Path)
    parser.add_argument("--event-projection", required=True, type=Path)
    parser.add_argument("--vendor-events", required=True, type=Path, help="Exact event membership table with start_sample_id/end_sample_id.")
    parser.add_argument("--frame-sync-map", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--action-frame-count", type=int)
    parser.add_argument("--residual-threshold-px", type=float, default=5.0)
    parser.add_argument("--min-inliers", type=int, default=4)
    args = parser.parse_args(argv)
    result = postprocess_completed_run(
        run_dir=args.run_dir,
        canonical_samples=args.canonical_samples,
        event_projection=args.event_projection,
        vendor_events=args.vendor_events,
        frame_sync_map=args.frame_sync_map,
        output_dir=args.output_dir,
        action_frame_count=args.action_frame_count,
        residual_threshold_px=args.residual_threshold_px,
        min_inliers=args.min_inliers,
    )
    print(json.dumps({
        "result_csv": str(result.result_csv),
        "manifest_json": str(result.manifest_json),
        "sample_count": result.sample_count,
        "mapped_poststage_count": result.mapped_poststage_count,
        "transform_count": result.transform_count,
        "dropped_pre_first_count": result.dropped_pre_first_count,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by command-line users
    raise SystemExit(main())
