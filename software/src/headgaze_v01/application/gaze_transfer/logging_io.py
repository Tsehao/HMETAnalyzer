"""CSV, timing, report and summary writers for the gaze-transfer pipeline."""

from __future__ import annotations

import csv
import json
import logging
import math
import os
import subprocess
import sys
from collections import (
    Counter,
    defaultdict,
)
from pathlib import Path
from typing import (
    Any,
    Iterable,
    Optional,
)
import cv2
import numpy as np
import pandas as pd
import torch

from headgaze_v01.application.sync_frame_map import FrameSyncMap

from headgaze_v01.application.gaze_transfer._shared import (
    safe_float,
    utc_now,
)
from headgaze_v01.application.gaze_transfer.fixation_mapping import (
    _is_low_confidence_mapping,
    mapping_algorithm_name,
)
from headgaze_v01.application.gaze_transfer.frame_quality import _sharpness_calibration_report_lines
from headgaze_v01.application.gaze_transfer.models import (
    Anchor,
    Config,
    FixationMappingState,
    VideoMeta,
)


# Suppress console windows for child processes under frozen windowed builds.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Script name recorded by CsvLogger; equals the value Path(__file__).name had in the
# original gaze_transfer_pipeline.py module, which is the only file this code ever ran from.
_SCRIPT_NAME = "gaze_transfer_pipeline.py"

# The app routes ``headgaze_v01.*`` records to pipeline.log (errors also to error.log).
# The packaged app has no console, and the CSV logs below are written only at the end
# of a run, so without this a crash or a failure on another computer left no trace.
_APP_LOGGER = logging.getLogger("headgaze_v01.gaze_transfer")


class CsvLogger:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.entries: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []

    def log(self, step: str, message: str, status: str = "ok", **fields: Any) -> None:
        entry = {
            "timestamp": utc_now(),
            "script_name": _SCRIPT_NAME,
            "analysis_step": step,
            "status": status,
            "message": message,
        }
        entry.update(fields)
        self.entries.append(entry)
        print(f"[{status}] {step}: {message}")
        level = logging.ERROR if status == "error" else (
            logging.WARNING if status in {"warning", "failed", "fallback"} else logging.INFO
        )
        detail = fields.get("traceback") if status == "error" else None
        _APP_LOGGER.log(
            level,
            "[gaze_transfer] [%s] %s: %s%s",
            status,
            step,
            message,
            (os.linesep + str(detail)) if detail else "",
        )

    def error(self, step: str, message: str, **fields: Any) -> None:
        entry = {
            "timestamp": utc_now(),
            "script_name": _SCRIPT_NAME,
            "analysis_step": step,
            "status": "error",
            "message": message,
        }
        entry.update(fields)
        self.errors.append(entry)
        self.log(step, message, status="error", **fields)

    def write(self) -> None:
        logs_dir = self.output_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        write_csv(logs_dir / "processing_log.csv", self.entries)
        write_csv(logs_dir / "error_log.csv", self.errors)


# ---------------------------------------------------------------------------
# Output tables and report
# ---------------------------------------------------------------------------


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: normalize_csv_value(row.get(key)) for key in fieldnames})


def normalize_csv_value(value: Any) -> Any:
    if isinstance(value, (np.floating, float)):
        return "" if not math.isfinite(float(value)) else float(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _summarize_execution_timing(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_stage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_stage[str(row.get("stage", "unknown"))].append(row)

    summary: dict[str, dict[str, Any]] = {}
    for stage, stage_rows in sorted(by_stage.items()):
        elapsed = np.asarray(
            [float(row.get("elapsed_seconds", 0.0)) for row in stage_rows],
            dtype=np.float64,
        )
        process_ids = sorted(
            {int(row["process_id"]) for row in stage_rows if row.get("process_id") is not None}
        )
        thread_names = sorted(
            {str(row["thread_name"]) for row in stage_rows if row.get("thread_name")}
        )
        summary[stage] = {
            "count": int(len(stage_rows)),
            "total_seconds": round(float(elapsed.sum()), 6),
            "mean_seconds": round(float(elapsed.mean()), 6),
            "median_seconds": round(float(np.median(elapsed)), 6),
            "p95_seconds": round(float(np.percentile(elapsed, 95)), 6),
            "process_ids": process_ids,
            "process_count": int(len(process_ids)),
            "thread_names": thread_names,
        }
    return summary


def _write_execution_timing(output_dir: Path, run_stats: dict[str, Any]) -> None:
    rows = run_stats.pop("execution_timing_events", [])
    run_stats["execution_timing_summary"] = _summarize_execution_timing(rows)
    write_csv(output_dir / "execution_timing.csv", rows)


def _flush_execution_timing(output_dir: Path, run_stats: dict[str, Any]) -> None:
    if "execution_timing_summary" not in run_stats:
        _write_execution_timing(output_dir, run_stats)


def get_git_revision(path: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )
        return result.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def smooth_results(samples: pd.DataFrame, window: int) -> None:
    samples["action_gaze_x_raw"] = samples["action_gaze_x"]
    samples["action_gaze_y_raw"] = samples["action_gaze_y"]
    samples["action_gaze_x"] = np.nan
    samples["action_gaze_y"] = np.nan
    for fixation_id, index in samples.groupby("fixation_id").groups.items():
        if fixation_id <= 0:
            continue
        group = samples.loc[index].sort_values("timestamp")
        x = pd.to_numeric(group["action_gaze_x_raw"], errors="coerce")
        y = pd.to_numeric(group["action_gaze_y_raw"], errors="coerce")
        smoothed_x = x.rolling(window=max(1, int(window)), center=True, min_periods=1).median()
        smoothed_y = y.rolling(window=max(1, int(window)), center=True, min_periods=1).median()
        evidence_index = group.index[
            group["valid"]
            & np.isfinite(group["action_gaze_x_raw"])
            & np.isfinite(group["action_gaze_y_raw"])
        ]
        samples.loc[evidence_index, "action_gaze_x"] = smoothed_x.loc[evidence_index]
        samples.loc[evidence_index, "action_gaze_y"] = smoothed_y.loc[evidence_index]
        # A forced review candidate must stay visible but must not be silently
        # smoothed into an evidence-backed trajectory.
        review_index = group.index[
            group.get("candidate_available", False)
            & ~group["valid"]
            & np.isfinite(group["action_gaze_x_raw"])
            & np.isfinite(group["action_gaze_y_raw"])
        ]
        samples.loc[review_index, "action_gaze_x"] = samples.loc[review_index, "action_gaze_x_raw"]
        samples.loc[review_index, "action_gaze_y"] = samples.loc[review_index, "action_gaze_y_raw"]


def build_fixation_summary(samples: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for fixation_id, group in samples[samples["fixation_id"] > 0].groupby("fixation_id"):
        input_mask = (
            group["gaze_valid"]
            & np.isfinite(group["scene_gaze_x"])
            & np.isfinite(group["scene_gaze_y"])
            if "gaze_valid" in group
            else pd.Series(True, index=group.index)
        )
        candidate_mask = (
            group["candidate_available"]
            if "candidate_available" in group
            else group["valid"]
        )
        candidate = group[
            input_mask
            & candidate_mask
            & np.isfinite(group["action_gaze_x"])
            & np.isfinite(group["action_gaze_y"])
        ]
        valid = group[group["valid"] & np.isfinite(group["action_gaze_x"]) & np.isfinite(group["action_gaze_y"])]
        evidence_mask = candidate["evidence_backed"] if "evidence_backed" in candidate else pd.Series(False, index=candidate.index)
        low_confidence_mask = candidate["manual_review_required"] if "manual_review_required" in candidate else pd.Series(False, index=candidate.index)
        evidence = candidate[evidence_mask] if len(candidate) else candidate
        low_confidence = candidate[low_confidence_mask] if len(candidate) else candidate
        confidence_series = candidate["mapping_confidence"] if "mapping_confidence" in candidate else pd.Series(dtype=float)
        confidence_values = pd.to_numeric(confidence_series, errors="coerce") if len(candidate) else pd.Series(dtype=float)
        confidence_values = confidence_values[np.isfinite(confidence_values)]
        confidence_levels = [
            str(value).strip().upper()
            for value in (candidate["confidence_level"] if "confidence_level" in candidate else pd.Series(dtype=object)).tolist()
            if str(value).strip()
        ]
        level_rank = {"VERY_LOW": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}
        confidence_level = min(confidence_levels, key=lambda value: level_rank.get(value, -1)) if confidence_levels else "UNAVAILABLE"
        reasons: list[str] = []
        for value in (candidate["mapping_reason"] if "mapping_reason" in candidate else pd.Series(dtype=object)).tolist():
            for token in (part.strip() for part in str(value or "").split(";") if part.strip()):
                if token not in reasons:
                    reasons.append(token)
        candidate_count = int(len(candidate))
        input_count = int(input_mask.sum())
        status = "UNMAPPED"
        if candidate_count:
            if len(low_confidence):
                status = (
                    "FULLY_MAPPED_LOW_CONFIDENCE"
                    if candidate_count >= input_count
                    else "PARTIALLY_MAPPED_LOW_CONFIDENCE"
                )
            else:
                status = "FULLY_MAPPED" if candidate_count >= input_count else "PARTIALLY_MAPPED"
        rows.append(
            {
                "fixation_id": int(fixation_id),
                "start_timestamp": int(group["timestamp"].min()),
                "end_timestamp": int(group["timestamp"].max()),
                "duration_ms": float((group["timestamp"].max() - group["timestamp"].min()) / 1000.0),
                "sample_count": int(len(group)),
                "valid_transfer_count": int(len(valid)),
                "valid_transfer_ratio": float(len(valid) / len(group)) if len(group) else float("nan"),
                "candidate_transfer_count": candidate_count,
                "candidate_transfer_ratio": float(candidate_count / input_count) if input_count else float("nan"),
                "evidence_transfer_count": int(len(evidence)),
                "evidence_transfer_ratio": float(len(evidence) / input_count) if input_count else float("nan"),
                "low_confidence_count": int(len(low_confidence)),
                "mapping_status": status,
                "mapping_confidence_median": float(confidence_values.median()) if len(confidence_values) else float("nan"),
                "confidence_level": confidence_level,
                "manual_review_required": bool(len(low_confidence)),
                "evidence_backed": bool(len(candidate) and len(evidence) == len(candidate)),
                "mapping_reason": ";".join(reasons),
                "scene_gaze_x_median": float(np.nanmedian(group["scene_gaze_x"])),
                "scene_gaze_y_median": float(np.nanmedian(group["scene_gaze_y"])),
                "action_gaze_x_median": float(np.nanmedian(valid["action_gaze_x"])) if len(valid) else float("nan"),
                "action_gaze_y_median": float(np.nanmedian(valid["action_gaze_y"])) if len(valid) else float("nan"),
                "match_confidence_median": float(np.nanmedian(valid["match_confidence"])) if len(valid) and np.isfinite(valid["match_confidence"]).any() else float("nan"),
                "track_confidence_median": float(np.nanmedian(valid["track_confidence"])) if len(valid) and np.isfinite(valid["track_confidence"]).any() else float("nan"),
                "dominant_transfer_source": Counter(valid["transfer_source"]).most_common(1)[0][0] if len(valid) else "invalid",
            }
        )
    return pd.DataFrame(rows)


def fixation_mapping_summary_row(
    results: list[dict[str, Any]],
    state: FixationMappingState,
    anchor_candidate_count: int,
    selected_anchor_count: int,
    anchor: Optional[Anchor],
    anchors: Optional[Iterable[Anchor]] = None,
) -> dict[str, Any]:
    """Serialize fixation completeness, anchor, repair, and QC counters."""
    valid_input = [bool(row.get("gaze_valid", False)) and math.isfinite(safe_float(row.get("scene_gaze_x"))) and math.isfinite(safe_float(row.get("scene_gaze_y"))) for row in results]
    mapped = state.action_xy
    candidate_mask = np.asarray(state.mapping_source, dtype=object) != "UNMAPPED"
    candidate_mask &= np.isfinite(mapped).all(axis=1)
    low_confidence_mask = np.asarray(
        [_is_low_confidence_mapping(str(value)) for value in state.mapping_source], dtype=bool
    )
    evidence_mask = candidate_mask & ~low_confidence_mask
    valid_gaze_count = int(sum(valid_input))
    mapped_count = int(np.sum(evidence_mask & np.asarray(valid_input, dtype=bool)))
    candidate_count = int(np.sum(candidate_mask & np.asarray(valid_input, dtype=bool)))
    candidate_coverage = float(candidate_count / valid_gaze_count) if valid_gaze_count else 0.0
    evidence_coverage = float(mapped_count / valid_gaze_count) if valid_gaze_count else 0.0
    mapped_xy = mapped[candidate_mask & np.asarray(valid_input, dtype=bool)]
    if len(mapped_xy):
        median_xy = np.nanmedian(mapped_xy, axis=0)
        dispersion = np.linalg.norm(mapped_xy - median_xy[None, :], axis=1)
        dispersion_median = float(np.nanmedian(dispersion))
        dispersion_p90 = float(np.nanpercentile(dispersion, 90))
    else:
        median_xy = np.array([np.nan, np.nan], dtype=np.float32)
        dispersion_median = float("nan")
        dispersion_p90 = float("nan")
    sources = [str(value) for value in state.mapping_source]
    selected_anchors = list(anchors) if anchors is not None else ([anchor] if anchor is not None else [])
    selected_scene_frames = ";".join(str(item.scene_frame) for item in selected_anchors)
    selected_action_frames = ";".join(str(item.action_frame) for item in selected_anchors)
    selected_anchor_ids = ";".join(str(item.anchor_id) for item in selected_anchors)
    source_counts = Counter(sources)
    secondary_mapped_count = int(sum(bool(row.get("valid", False)) and str(row.get("anchor_role", "")) == "secondary" for row in results))
    secondary_quality_override_count = int(sum(str(row.get("mapping_reason", "")) == "secondary_frame_quality_guarded" for row in results))
    unmapped_reasons = Counter(
        str(row.get("mapping_reason", "")) or str(row.get("mapping_status", "UNMAPPED"))
        for row in results
        if not bool(row.get("valid", False)) or not bool(row.get("candidate_available", False))
    )
    low_confidence_reasons = Counter(
        str(row.get("mapping_reason", "")) or "low_confidence_mapping"
        for row in results
        if bool(row.get("manual_review_required", False))
    )
    confidence_levels = Counter(str(row.get("confidence_level", "UNAVAILABLE")) for row in results)
    return {
        "fixation_id": int(state.fixation_id),
        "sample_count": int(len(results)),
        "valid_gaze_count": valid_gaze_count,
        "anchor_candidate_count": int(anchor_candidate_count),
        "selected_anchor_count": int(selected_anchor_count),
        "best_anchor_scene_frame": int(anchor.scene_frame) if anchor is not None else float("nan"),
        "best_anchor_action_frame": int(anchor.action_frame) if anchor is not None else float("nan"),
        "selected_anchor_scene_frames": selected_scene_frames,
        "selected_anchor_action_frames": selected_action_frames,
        "selected_anchor_ids": selected_anchor_ids,
        "secondary_anchor_scene_frame": int(selected_anchors[1].scene_frame) if len(selected_anchors) > 1 else float("nan"),
        "secondary_anchor_action_frame": int(selected_anchors[1].action_frame) if len(selected_anchors) > 1 else float("nan"),
        "secondary_mapped_count": secondary_mapped_count,
        "secondary_quality_override_count": secondary_quality_override_count,
        "direct_count": int(sum(source.endswith("MAST3R_DIRECT") or source.endswith("MAST3R_DIRECT_SECONDARY") for source in sources)),
        "forward_track_count": int(sum("COTRACKER_FORWARD" in source and "MERGED" not in source for source in sources)),
        "backward_track_count": int(sum("COTRACKER_BACKWARD" in source and "MERGED" not in source for source in sources)),
        "merged_track_count": int(sum("COTRACKER_MERGED" in source for source in sources)),
        "affine_repair_count": int(sum(source == "FIXATION_LOCAL_AFFINE_REPAIR" for source in sources)),
        "homography_repair_count": int(sum(source == "FIXATION_LOCAL_HOMOGRAPHY_REPAIR" for source in sources)),
        "offset_repair_count": int(sum(source in {"FIXATION_OFFSET_REPAIR", "FIXATION_EDGE_OFFSET_REPAIR"} for source in sources)),
        "edge_repair_count": int(sum(source == "FIXATION_EDGE_OFFSET_REPAIR" for source in sources)),
        "interpolation_count": int(sum(source == "FIXATION_INTERPOLATED" for source in sources)),
        "outlier_repair_count": int(sum(source == "FIXATION_OUTLIER_REPAIR" for source in sources)),
        "repair_count": int(np.asarray(state.repaired_mask, dtype=bool).sum()),
        "evidence_mapped_count": mapped_count,
        "candidate_mapped_count": candidate_count,
        "unmapped_count": int(max(0, valid_gaze_count - candidate_count)),
        # ``coverage`` is the effective synchronized-video coordinate coverage
        # now that low-confidence candidates are consumable.  Keep the
        # evidence-only coverage explicit for downstream QA and user review.
        "coverage": candidate_coverage,
        "candidate_coverage": candidate_coverage,
        "evidence_coverage": evidence_coverage,
        "low_confidence_count": int(sum(bool(row.get("manual_review_required", False)) for row in results)),
        "confidence_level_counts": json.dumps(dict(sorted(confidence_levels.items())), ensure_ascii=False),
        "action_gaze_median_x": float(median_xy[0]),
        "action_gaze_median_y": float(median_xy[1]),
        "action_dispersion_median_px": dispersion_median,
        "action_dispersion_p90_px": dispersion_p90,
        "status": str(state.status),
        "analysis_source_id": str(results[0].get("analysis_source_id", "")) if results else "",
        "source_counts": json.dumps(dict(sorted(source_counts.items())), ensure_ascii=False),
        "unmapped_reason_counts": json.dumps(dict(sorted(unmapped_reasons.items())), ensure_ascii=False),
        "low_confidence_reason_counts": json.dumps(dict(sorted(low_confidence_reasons.items())), ensure_ascii=False),
    }


def write_report(
    config: Config,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    input_stats: dict[str, Any],
    samples: pd.DataFrame,
    fixation_summary: pd.DataFrame,
    run_stats: dict[str, Any],
    selected_qa: list[int],
    logger: CsvLogger,
    frame_sync_map: FrameSyncMap | None = None,
) -> None:
    output_dir = config.output_dir
    valid = samples[samples["valid"]]
    match_conf = pd.to_numeric(valid["match_confidence"], errors="coerce") if len(valid) else pd.Series(dtype=float)
    track_conf = pd.to_numeric(valid["track_confidence"], errors="coerce") if len(valid) else pd.Series(dtype=float)
    temporal_map_report = (
        "- temporal map: `frame_sync_map exact scene_frame lookup; "
        f"sha256={frame_sync_map.sha256}; rows={len(frame_sync_map.rows)}`"
        if frame_sync_map is not None
        else "- temporal map: `action_time = "
        f"{config.action_time_scale if config.action_time_scale is not None else 1.0} * scene_time + "
        f"{config.action_time_intercept_sec if config.action_time_intercept_sec is not None else config.action_time_offset_sec} sec`"
    )
    lines = [
        "# Gaze Transfer Processing Report",
        "",
        f"Generated: {utc_now()}",
        "",
        "## Input",
        "",
        f"- input directory: `{config.input_dir}`",
        f"- scene video: `{scene_meta.path.name}` ({scene_meta.width}x{scene_meta.height}, {scene_meta.fps:.6f} fps, {scene_meta.frame_count} frames, {scene_meta.duration_sec:.3f} s)",
        f"- action video: `{action_meta.path.name}` ({action_meta.width}x{action_meta.height}, {action_meta.fps:.6f} fps, {action_meta.frame_count} frames, {action_meta.duration_sec:.3f} s)",
        f"- gaze samples: {input_stats.get('gaze_rows', 0)}; fixation samples: {input_stats.get('fixation_rows', 0)}; valid fixation samples: {input_stats.get('valid_fixation_rows', 0)}",
        f"- fixation runs: {input_stats.get('fixation_runs', 0)}",
        f"- coordinate mode: `{input_stats.get('gaze_coord_mode', 'unknown')}`",
        "",
        "## Parameters",
        "",
        temporal_map_report,
        f"- analysis source ID: `{config.analysis_source_id}`",
        f"- selected fixation IDs: `{', '.join(str(x) for x in sorted(config.fixation_ids)) if config.fixation_ids else 'all'}`",
        f"- algorithm: `{mapping_algorithm_name(config.mapping_mode, config.mapping_phase)}`",
        f"- spatial mapping mode: `{config.mapping_mode}`",
        f"- mapping phase: `{config.mapping_phase}`; max fixation anchors: `{config.max_fixation_anchor_count}`; min anchor separation: `{config.min_anchor_separation_samples}` samples",
        f"- MAX_ANCHOR_CANDIDATES: `{config.max_anchor_candidates}`",
        f"- MAX_INTERNAL_REPAIR_GAP_SAMPLES: `{config.max_internal_repair_gap_samples}`; MAX_INTERNAL_REPAIR_GAP_MS: `{config.max_internal_repair_gap_ms}`",
        f"- MAX_FIXATION_SCENE_GAZE_JUMP_NORM: `{config.max_fixation_scene_gaze_jump_norm}`",
        f"- KEYFRAME_MIN_SHARPNESS: `{config.keyframe_min_sharpness}`; KEYFRAME_MAX_FRAME_DIFF: `{config.keyframe_max_frame_diff}`",
        f"- KEYFRAME_SHARPNESS_THRESHOLD_MODE: `{config.keyframe_sharpness_threshold_mode}`; percentile `{config.keyframe_sharpness_relative_percentile}`; sample frames `{config.keyframe_sharpness_sample_frames}`; floor `{config.keyframe_sharpness_floor}`",
        *_sharpness_calibration_report_lines(run_stats),
        f"- MAX_KEYFRAME_JUMP_PX: `{config.max_keyframe_jump_px}`; MAX_TRACK_STEP_PX: `{config.max_track_step_px}`",
        f"- HEAD_MOTION_MAX_SHIFT_PX: `{config.head_motion_max_shift_px}`; HEAD_MOTION_MAX_FLOW_P95_PX: `{config.head_motion_max_flow_p95_px}`; HEAD_MOTION_MAX_ROTATION_DEG: `{config.head_motion_max_rotation_deg}`",
        f"- HEAD_MOTION_MIN_INLIER_RATIO: `{config.head_motion_min_inlier_ratio}`; COTRACKER_MAX_FB_ERROR_PX: `{config.cotracker_max_fb_error_px}`",
        f"- MASt3R input size: `{config.mast3r_size}` (the released checkpoint is trained around 512 px inputs)",
        f"- MASt3R precision: requested `{config.mast3r_precision}`, used `{run_stats.get('mast3r_precision_used', config.mast3r_precision)}` (FP16 runs encoder/decoder only, on CUDA)",
        f"- MASt3R descriptor subsample: `{config.mast3r_subsample}`",
        f"- MASt3R correspondence search device: `{run_stats.get('mast3r_correspondence_device', config.mast3r_match_device)}`",
        f"- LOCAL_MATCH_RADIUS: `{config.local_match_radius}` normalized scene coordinates",
        f"- LOCAL_MATCH_K: `{config.local_match_k}`; MIN_LOCAL_MATCHES: `{config.min_local_matches}`",
        f"- MIN_MAST3R_CONF: `{config.min_mast3r_conf}` after `1 - exp(-raw_desc_conf)` normalization",
        f"- COTRACKER_MIN_CONF: `{config.cotracker_min_conf}`",
        (
            f"- FALLBACK_MAPPING_CONFIDENCE: `{config.fallback_mapping_confidence}`; legacy fallback candidates require user review"
            if config.mapping_mode == "legacy_anchor_tracking"
            else "- New mapping modes fail closed when a transform is unavailable; they do not fabricate fallback coordinates."
        ),
        "- Analytical action gaze preserves the per-sample trajectory; no fixation-wide median smoothing is applied.",
        f"- CoTracker required by mode: `{run_stats.get('cotracker_required_by_mode', False)}`; available: `{run_stats.get('cotracker_available', False)}`",
        f"- CoTracker mixed precision: `{config.cotracker_mixed_precision}`",
        f"- SAM 2 enabled: `{config.enable_sam2}` (not required for gaze transfer; no SAM 2 package/checkpoint was supplied)",
        "",
        "## Processing",
        "",
        f"- fixation frame-quality pairs scanned: {run_stats.get('fixation_quality_scans', 0)}; ranked anchor candidates considered: {run_stats.get('anchor_candidate_count', 0)}; candidate attempts: {run_stats.get('anchor_candidates_attempted', 0)}; retries: {run_stats.get('anchor_retries', 0)}",
        f"- anchor attempts: {run_stats.get('mast3r_keyframe_attempts', 0)}; valid anchors: {run_stats.get('mast3r_keyframe_successes', 0)}; low-confidence/failed attempts: {run_stats.get('mast3r_keyframe_failures', 0)}; quality rejections: {run_stats.get('anchor_quality_rejections', 0)}",
        f"- reciprocal correspondences per attempted pair: median {run_stats.get('correspondence_median', float('nan')):.1f}; min {run_stats.get('correspondence_min', float('nan')):.0f}; max {run_stats.get('correspondence_max', float('nan')):.0f}",
        f"- valid fixation transfers: {int(samples['valid'].sum())} / {len(samples)} ({float(samples['valid'].mean() * 100) if len(samples) else 0:.1f}%)",
        f"- low-confidence review candidates: {int(samples['manual_review_required'].sum()) if 'manual_review_required' in samples else 0}; evidence-backed samples: {int(samples['evidence_backed'].sum()) if 'evidence_backed' in samples else 0}",
        f"- fixation status counts: {run_stats.get('fixation_status_counts', {})}",
        f"- repaired samples: {run_stats.get('repair_samples', 0)}",
        f"- secondary-anchor candidates: {run_stats.get('secondary_anchor_candidates', 0)}; guarded low-frame-quality samples accepted: {run_stats.get('secondary_quality_overrides', 0)}",
        f"- local affine repair samples: {run_stats.get('affine_repair_samples', 0)}; local homography repair samples: {run_stats.get('homography_repair_samples', 0)}; outlier repairs: {run_stats.get('outlier_repair_samples', 0)}",
        f"- median match confidence among valid transfers: {float(match_conf.median()) if len(match_conf.dropna()) else float('nan'):.3f}",
        f"- median track confidence among valid transfers: {float(track_conf.median()) if len(track_conf.dropna()) else float('nan'):.3f}",
        f"- independent CoTracker fixation passes: {run_stats.get('cotracker_attempts', 0)}; successful bidirectional merges: {run_stats.get('cotracker_successes', 0)}; propagated samples: {run_stats.get('cotracker_propagated_samples', 0)}; rejected samples: {run_stats.get('cotracker_rejected_samples', 0)}",
        f"- sample-wise samples/pairs: {run_stats.get('samplewise_samples', 0)} / {run_stats.get('samplewise_pair_count', 0)}; MASt3R pair matches attempted/succeeded/failed: {run_stats.get('samplewise_match_attempts', 0)} / {run_stats.get('samplewise_match_successes', 0)} / {run_stats.get('samplewise_match_failures', 0)}; unavailable samples: {run_stats.get('samplewise_unmapped_samples', 0)}",
        f"- keyframe mode seeds/matches/reused/flow-reused/refreshes/fallbacks: {run_stats.get('keyframe_seed_successes', 0)} / {run_stats.get('keyframe_mast3r_match_attempts', 0)} / {run_stats.get('keyframe_reused_samples', 0)} / {run_stats.get('keyframe_flow_reuse_samples', 0)} / {run_stats.get('keyframe_refresh_attempts', 0)} / {run_stats.get('keyframe_budget_samplewise_fallbacks', 0)}; validations passed/failed: {run_stats.get('keyframe_validation_successes', 0)} / {run_stats.get('keyframe_validation_failures', 0)}; LK frame steps: {run_stats.get('keyframe_lk_frame_steps', 0)}",
        f"- MASt3R weight residency: {run_stats.get('mast3r_weight_residency', 'unknown')}; capacity decision: {run_stats.get('mast3r_residency_decision', {})}; resident OOM fallbacks: {run_stats.get('mast3r_resident_fallback_count', 0)}; periodic/pressure/end cleanup calls: {run_stats.get('mast3r_resident_cleanup_count', 0)} ({run_stats.get('mast3r_resident_cleanup_seconds', 0.0)} s)",
        f"- MASt3R CPU view prefetch queued/consumed/on-demand/discarded/cancelled/failed/cache-miss: {run_stats.get('mast3r_view_prefetch_queued', 0)} / {run_stats.get('mast3r_view_prefetch_consumed', 0)} / {run_stats.get('mast3r_view_prefetch_on_demand', 0)} / {run_stats.get('mast3r_view_prefetch_discarded', 0)} / {run_stats.get('mast3r_view_prefetch_cancelled', 0)} / {run_stats.get('mast3r_view_prefetch_failed', 0)} / {run_stats.get('mast3r_view_prefetch_cache_miss', 0)}; wait/preparation/discard-wait seconds: {run_stats.get('mast3r_view_prefetch_wait_seconds', 0.0)} / {run_stats.get('mast3r_view_prefetch_prepare_seconds', 0.0)} / {run_stats.get('mast3r_view_prefetch_discard_wait_seconds', 0.0)}",
        f"- cross-fixation seeds/reused samples/LK frame steps: {run_stats.get('cross_fixation_seed_successes', 0)} / {run_stats.get('cross_fixation_reused_samples', 0)} / {run_stats.get('cross_fixation_lk_frame_steps', 0)}; cache attempts / paired propagation attempts / rejections: {run_stats.get('cross_fixation_seed_attempts', 0)} / {run_stats.get('cross_fixation_propagation_attempts', 0)} / {run_stats.get('cross_fixation_seed_rejections', 0)}; rejection reasons: {run_stats.get('cross_fixation_rejection_counts', {})}",
        *(
            [
                f"- global keyframes / budget deferrals / failure refreshes / motion invalidations / adaptive min interval: {run_stats.get('global_keyframe_count', 0)} / {run_stats.get('global_keyframe_budget_deferrals', 0)} / {run_stats.get('global_keyframe_failure_refreshes', 0)} / {run_stats.get('global_keyframe_motion_invalidations', 0)} / {float(run_stats.get('global_keyframe_min_interval_sec', float('nan'))):.3f} s"
            ]
            if str(config.mapping_mode) == "cross_fixation_keyframe_mast3r"
            else []
        ),
        f"- visual-control fits attempted/failed/updated: {run_stats.get('visual_control_fit_attempts', 0)} / {run_stats.get('visual_control_fit_failures', 0)} / {run_stats.get('visual_control_update_count', 0)}; refresh reasons: {run_stats.get('samplewise_refresh_reason_counts', {})}",
        f"- total wall seconds: {run_stats.get('run_wall_seconds', float('nan'))}; CUDA peak allocated/reserved bytes: {run_stats.get('gpu_peak_allocated_bytes', 'unavailable')} / {run_stats.get('gpu_peak_reserved_bytes', 'unavailable')}",
        "- Runtime admission, fallback, cleanup, and prefetch detail: `runtime_execution_metrics.json`",
        f"- QA fixation IDs: {', '.join(str(x) for x in selected_qa) if selected_qa else 'none'}",
        "",
        "## Pipeline",
        "",
        (
            "Scene gaze sample -> exact accepted paired frame -> MASt3R reciprocal correspondences cached only for that exact frame pair within the fixation -> independently fitted gaze-local transform for every real sample -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "samplewise_mast3r"
            else "Bounded prior-fixation MASt3R seed (origin age at most 1 second) -> paired-view adjacent LK with forward/backward, bounds and survival checks -> current gaze-local support and cross-view residual validation -> independent local fit per real sample -> exact-pair MASt3R refresh on any failed age, gap, flow, support or fit guard."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "Quality-ranked fixation-local MASt3R keyframe -> paired-view pyramidal LK with forward/backward and local cross-view checks -> independently fitted gaze-local transform per real sample -> bounded exact-pair MASt3R refresh on support, occlusion, geometry, residual or gaze-support failure -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "keyframe_mast3r"
            else "Scene gaze sample -> exact accepted paired frame -> gaze-local MASt3R visual controls -> bounded paired-view CoTracker -> guarded per-frame affine/homography update with MASt3R refresh on motion, support, visibility, geometry or error failures -> fail-closed status and per-fixation lineage."
            if config.mapping_mode == "visual_control_cotracker"
            else "Legacy fixation anchor -> bounded anchor-centred CoTracker and repair path; retained only for reproducibility."
        ),
        "",
        "## Interpretation and limitations",
        "",
        "- This is a validation run, not an inferential statistical analysis. The unit of analysis is the fixation/sample, and no independent action-camera gaze/object ground-truth label is supplied by the selected input lineage.",
        f"- The selected scene/action video assets are `{scene_meta.path.name}` and `{action_meta.path.name}`; the temporal-map source and exact frame-sync map identity are recorded above and in `mapping_provenance.json`.",
        "- No global homography, automatic synchronization, stereo calibration, 3-D reconstruction, semantic object classification, or unlimited interpolation was used.",
        (
            "- Legacy P2 local affine/homography repairs are bounded to one fixation and require support/QC guards."
            if config.mapping_mode == "legacy_anchor_tracking" and config.mapping_phase == "p2"
            else "- Sample-wise outputs use gaze-local transforms and retain per-sample status and transform lineage."
            if config.mapping_mode != "legacy_anchor_tracking"
            else "- Legacy P0 uses its bounded anchor-based mapping path."
        ),
        "- MASt3R descriptor confidence and CoTracker model confidence are model confidence-like screening signals, not calibrated probabilities. Direction-specific confidence, forward/backward disagreement, repair method and fixation status remain separate fields.",
        (
            "- New sample-wise modes do not invent fallback coordinates: if a local transform cannot produce an in-frame candidate, coordinates are unavailable and the failure reason is recorded. Finite but low-confidence candidates remain review-only and are rendered with a distinct review marker."
            if config.mapping_mode != "legacy_anchor_tracking"
            else "- Legacy mode retains its historical bounded low-confidence fallback for reproducibility."
        ),
        (
            "- Sample-wise MASt3R rematches each distinct exact scene/action frame pair within a fixation; it does not reuse a correspondence transform across different pairs."
            if config.mapping_mode == "samplewise_mast3r"
            else "- Cross-fixation mode retains the original MASt3R seed time and lineage across reuse; successful optical-flow updates do not reset the 1-second origin-age limit. A stale, unsupported, or poorly fitted state triggers exact-pair MASt3R."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "- Keyframe mode tries a bounded quality-ranked shortlist, then uses the earliest successful keyframe in that shortlist for sequential propagation. The ranking screens and bounds seed selection; it does not select a globally best future keyframe for every sample."
            if config.mapping_mode == "keyframe_mast3r"
            else "- Visual-control mode tries stable candidates in paired-view quality order and seeds from the highest-ranked candidate with sufficient gaze-local MASt3R controls, bounded by MAX_ANCHOR_CANDIDATES."
            if config.mapping_mode == "visual_control_cotracker"
            else "- Legacy anchor selection retains the historical bounded candidate ranking."
        ),
        (
            "- Visual-control updates remain gaze-local and refresh from per-sample MASt3R when support, motion, visibility, geometry, error or gaze-surface checks fail."
            if config.mapping_mode == "visual_control_cotracker"
            else "- Cross-fixation LK is bounded by the actual MASt3R seed time, the gap from the last accepted control state, and frame spans in both videos. Both streams are propagated one frame at a time and fail-closed when support, visibility, gaze-local fit, or cross-view residual checks fail."
            if config.mapping_mode == "cross_fixation_keyframe_mast3r"
            else "- Keyframe flow is checked locally in both views. Failed propagation triggers exact-pair MASt3R refresh; after the bounded refresh count, exact-pair matching continues so samples are not dropped to meet a runtime target. Low frame-quality samples remain review-only even when a candidate coordinate is finite."
            if config.mapping_mode == "keyframe_mast3r"
            else "- The visual-control refresh budget is bounded per fixation."
        ),
        "- Head motion is estimated from dominant RANSAC Lucas–Kanade scene-frame flow; it is a camera-motion proxy, not a direct IMU measurement.",
        "- The QA contact sheet and `qa/manual_review_template.csv` support manual review of whether each transferred point remains on the same semantic object.",
        "",
        "## Outputs",
        "",
        f"- full overlay videos: {'`scene_fixation_overlay.mp4` and `action_gaze_transfer.mp4` were rendered.' if config.render_videos else 'not rendered (`--no-render-videos`).'}",
        f"- QA/debug frames: {'fixation QA contact sheet and manual review template were generated.' if config.save_debug_frames else 'not generated (`--no-debug-frames`).'}",
        "- `gaze_transfer_results.csv`: sample-level transfer coordinates, independent direction fields, mapping source/status and repair provenance.",
        "- `fixation_summary.csv`: legacy-compatible fixation-level counts and medians.",
        f"- `fixation_mapping_summary.csv`: {config.mapping_phase.upper()} fixation completeness, anchor, direction, repair and dispersion report.",
        "- `mapping_provenance.json`: source ID, read-only input lineage, temporal map, model/backend and output snapshot.",
        "- `execution_timing.csv`: per-fixation totals and timed model/mapping stages, including process and thread IDs.",
        "- `qa/`: selected-fixation contact sheet, per-fixation debug frames, and manual review template when QA/debug output is enabled.",
        "- `logs/`: processing and error logs.",
        "",
        "## Package and runtime",
        "",
        f"- Python: `{sys.version.split()[0]}`; PyTorch: `{torch.__version__}`; OpenCV: `{cv2.__version__}`; device: `{run_stats.get('device', 'unknown')}`",
        f"- MASt3R revision: `{get_git_revision(config.input_dir.parent / 'github_package' / 'mast3r')}`",
        f"- CoTracker revision: `{get_git_revision(config.input_dir.parent / 'github_package' / 'co-tracker')}`",
        "",
        "## Notes",
        "",
        "Review `qa/fixation_qa_contact_sheet.jpg` and fill `qa/manual_review_template.csv` before making a claim about object-level transfer accuracy. In particular, a valid model correspondence is not by itself proof that the transferred point landed on the same semantic object.",
        "",
    ]
    timing_summary = run_stats.get("execution_timing_summary", {})
    lines.extend(
        [
            "## Execution timing baseline",
            "",
            "Durations are wall-clock seconds. Rows marked `event_kind=total` include nested stage timings, so do not sum them with their child stages. Process and thread IDs identify where each call ran.",
            "",
            "| stage | calls | total (s) | mean (s) | median (s) | p95 (s) | process IDs |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    if timing_summary:
        for stage, stats in sorted(timing_summary.items()):
            process_ids = ", ".join(str(value) for value in stats.get("process_ids", []))
            lines.append(
                f"| `{stage}` | {stats.get('count', 0)} | {stats.get('total_seconds', 0.0):.6f} | "
                f"{stats.get('mean_seconds', 0.0):.6f} | {stats.get('median_seconds', 0.0):.6f} | "
                f"{stats.get('p95_seconds', 0.0):.6f} | {process_ids} |"
            )
    else:
        lines.append("| timing data unavailable | 0 | 0 | 0 | 0 | 0 | |")
    (output_dir / "processing_report.md").write_text("\n".join(lines), encoding="utf-8")
    readme = "# Gaze transfer analysis outputs\n\nSee `processing_report.md` for parameters, limitations, execution timing summary and `execution_timing.csv` for per-call details. Raw source files were not modified.\n"
    (output_dir / "README_analysis.md").write_text(readme, encoding="utf-8")
    logger.log("report", "Wrote processing report and README", output_file=str(output_dir / "processing_report.md"))
