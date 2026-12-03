"""Shared mapping-mode helpers and result scaffolding for fixation mappers."""

from __future__ import annotations

import math
from typing import (
    Any,
    Optional,
)
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer._shared import safe_float
from headgaze_v01.application.gaze_transfer.models import (
    AnchorCandidate,
    Config,
)


def base_result(row: pd.Series) -> dict[str, Any]:
    result = {
        "sample_id": int(row["sample_id"]),
        "timestamp": int(row["timestamp"]),
        # Preserve the accepted time projection in the root result table.
        # Downstream artifact publication must not reconstruct timestamps from
        # frame numbers (which would lose the source clock and drift).
        "scene_time_sec": safe_float(row.get("scene_time_sec")),
        "action_time_sec": safe_float(row.get("action_time_sec")),
        "event_timestamp": int(row["event_timestamp"]) if pd.notna(row.get("event_timestamp")) else None,
        "t_session_us": int(row["t_session_us"]) if pd.notna(row.get("t_session_us")) else None,
        "event_type": str(row["event_type"]),
        "event_id": str(row.get("event_id") or ""),
        "event_source_kind": str(row.get("event_source_kind") or ""),
        "event_source_id": str(row.get("event_source_id") or ""),
        "source_row_number": int(row["source_row_number"]) if pd.notna(row.get("source_row_number")) else None,
        "source_timestamp_ms": int(row["source_timestamp_ms"]) if pd.notna(row.get("source_timestamp_ms")) else None,
        "timestamp_occurrence": int(row["timestamp_occurrence"]) if pd.notna(row.get("timestamp_occurrence")) else None,
        "scene_frame": int(row["scene_frame"]),
        "action_frame": int(row["action_frame"]),
        "fixation_id": int(row["fixation_id"]),
        "scene_gaze_x": safe_float(row["gaze_x"]),
        "scene_gaze_y": safe_float(row["gaze_y"]),
        "action_gaze_x": float("nan"),
        "action_gaze_y": float("nan"),
        "action_gaze_x_raw": float("nan"),
        "action_gaze_y_raw": float("nan"),
        "transfer_source": "invalid",
        "mapping_source": "UNMAPPED",
        "mapping_status": "UNMAPPED",
        "mapping_reason": "",
        "confidence_level": "UNAVAILABLE",
        "mapping_confidence": float("nan"),
        "manual_review_required": False,
        "evidence_backed": False,
        "candidate_available": False,
        "analysis_source_id": "",
        "mapping_method": "invalid",
        "mapping_mode": "",
        "mapping_transform_id": "",
        "mapping_transform_source": "unavailable",
        "mapping_transform_model": "",
        "mapping_transform_refresh_reason": "",
        "mapping_transform_reused": False,
        "mapping_transform_support_count": 0,
        "mapping_transform_inlier_count": 0,
        "mapping_transform_inlier_ratio": float("nan"),
        "mapping_transform_residual_norm": float("nan"),
        "mapping_transform_held_out_residual_norm": float("nan"),
        "mapping_transform_track_step_px": float("nan"),
        "mapping_transform_track_direction": "",
        "mapping_transform_failure_reason": "",
        "match_confidence": float("nan"),
        "anchor_score": float("nan"),
        "anchor_candidate_count": 0,
        "selected_anchor_count": 0,
        "anchor_role": "none",
        "anchor_scene_frame": -1,
        "anchor_action_frame": -1,
        "anchor_quality_status": "none",
        "scene_sharpness": float("nan"),
        "action_sharpness": float("nan"),
        "scene_frame_diff": float("nan"),
        "action_frame_diff": float("nan"),
        "frame_quality_ok": False,
        "frame_quality_reason": "",
        "head_motion_feature_count": 0,
        "head_motion_inlier_ratio": float("nan"),
        "head_motion_flow_median_px": float("nan"),
        "head_motion_flow_p95_px": float("nan"),
        "head_motion_global_shift_px": float("nan"),
        "head_motion_rotation_deg": float("nan"),
        "head_motion_ok": False,
        "head_motion_reason": "",
        "track_confidence": float("nan"),
        "track_confidence_raw": float("nan"),
        "forward_track_confidence": float("nan"),
        "backward_track_confidence": float("nan"),
        "forward_action_gaze_x": float("nan"),
        "forward_action_gaze_y": float("nan"),
        "backward_action_gaze_x": float("nan"),
        "backward_action_gaze_y": float("nan"),
        "track_step_px": float("nan"),
        "forward_backward_error_px": float("nan"),
        "forward_backward_consistent": False,
        "tracking_quality": "not_run",
        "tracking_rejection_reason": "",
        "repair_method": "",
        "repair_reason": "",
        "gap_type": "",
        "gap_length_samples": 0,
        "outlier_repaired": False,
        "keyframe_jump_px": float("nan"),
        "keyframe_status": "none",
        "local_match_count": 0,
        "local_inlier_count": 0,
        "local_residual_norm": float("nan"),
        "nearest_match_distance": float("nan"),
        "local_match_radius_used": float("nan"),
        "anchor_id": -1,
        "gaze_valid": bool(row["gaze_valid"]),
        "valid": False,
    }
    return result


def _compat_transfer_source(mapping_source: str) -> str:
    if mapping_source.startswith("SAMPLEWISE_MAST3R"):
        return "mast3r"
    if mapping_source.startswith("VISUAL_CONTROL_COTRACKER"):
        return "cotracker"
    if mapping_source.startswith("FIXATION_MAST3R_DIRECT"):
        return "mast3r"
    if mapping_source.startswith("FIXATION_COTRACKER"):
        return "cotracker"
    if mapping_source.startswith("FIXATION_") and mapping_source.endswith("REPAIR"):
        return "repair"
    if mapping_source.startswith("FIXATION_FORCED_"):
        return "low_confidence_fallback"
    if mapping_source.startswith("FIXATION_FALLBACK_"):
        return "low_confidence_fallback"
    return "invalid"


def _is_low_confidence_mapping(mapping_source: str) -> bool:
    """Return whether a coordinate is available but requires user review."""
    return mapping_source.startswith((
        "FIXATION_FORCED_",
        "FIXATION_FALLBACK_",
        "SAMPLEWISE_MAST3R_LOW_CONFIDENCE",
        "VISUAL_CONTROL_COTRACKER_LOW_CONFIDENCE",
    ))


def _bounded_confidence(value: Any, fallback: float = 0.0) -> float:
    """Convert a model-like score into the explicit [0, 1] mapping field."""
    number = safe_float(value)
    if not math.isfinite(number):
        number = float(fallback)
    return float(np.clip(number, 0.0, 1.0))


def cotracker_required_for_mode(config: Config) -> bool:
    """Return whether the selected mapping mode can consume CoTracker."""
    mode = str(getattr(config, "mapping_mode", "legacy_anchor_tracking"))
    return bool(config.enable_cotracker and mode in {"legacy_anchor_tracking", "visual_control_cotracker"})


def validate_mapping_mode_config(config: Config) -> None:
    """Reject invalid mode combinations before loading models or videos."""
    allowed_modes = {
        "samplewise_mast3r",
        "keyframe_mast3r",
        "cross_fixation_keyframe_mast3r",
        "visual_control_cotracker",
        "legacy_anchor_tracking",
    }
    mode = str(config.mapping_mode)
    if mode not in allowed_modes:
        raise ValueError(f"mapping_mode must be one of {sorted(allowed_modes)}, got {mode!r}")
    if mode == "visual_control_cotracker" and not bool(config.enable_cotracker):
        raise ValueError(
            "visual_control_cotracker mode requires CoTracker; enable it or select samplewise_mast3r"
        )
    precision = str(getattr(config, "mast3r_precision", "fp32"))
    if precision not in {"fp16", "fp32"}:
        raise ValueError(f"mast3r_precision must be 'fp16' or 'fp32', got {precision!r}")
    if int(config.mast3r_size) < 64 or int(config.mast3r_size) % 16:
        raise ValueError(f"mast3r_size must be a multiple of 16 and at least 64, got {config.mast3r_size!r}")
    sharpness_mode = str(config.keyframe_sharpness_threshold_mode)
    if sharpness_mode not in {"relative", "absolute"}:
        raise ValueError(
            f"keyframe_sharpness_threshold_mode must be 'relative' or 'absolute', got {sharpness_mode!r}"
        )
    percentile = float(config.keyframe_sharpness_relative_percentile)
    if not (0.0 <= percentile <= 100.0):
        raise ValueError(f"keyframe_sharpness_relative_percentile must be in [0, 100], got {percentile!r}")


def mapping_algorithm_name(mapping_mode: str, mapping_phase: str) -> str:
    phase = str(mapping_phase)
    algorithms = {
        "samplewise_mast3r": f"fixation-samplewise-v1-{phase}",
        "keyframe_mast3r": f"fixation-keyframe-mast3r-v1-{phase}",
        "cross_fixation_keyframe_mast3r": f"fixation-cross-keyframe-mast3r-v1-{phase}",
        "visual_control_cotracker": f"fixation-samplewise-visual-control-cotracker-v1-{phase}",
        "legacy_anchor_tracking": f"fixation-centric-v2-{phase}",
    }
    try:
        return algorithms[str(mapping_mode)]
    except KeyError as exc:
        raise ValueError(f"Unsupported gaze mapping mode: {mapping_mode!r}") from exc


def _apply_candidate_quality(result: dict[str, Any], candidate: Optional[AnchorCandidate]) -> None:
    if candidate is None:
        return
    result.update(
        {
            "scene_sharpness": candidate.scene_quality.sharpness,
            "action_sharpness": candidate.action_quality.sharpness,
            "scene_frame_diff": candidate.scene_quality.frame_diff,
            "action_frame_diff": candidate.action_quality.frame_diff,
            "frame_quality_ok": bool(candidate.pair_quality_ok),
            "frame_quality_reason": candidate.reason,
            "head_motion_feature_count": candidate.head_motion.feature_count,
            "head_motion_inlier_ratio": candidate.head_motion.inlier_ratio,
            "head_motion_flow_median_px": candidate.head_motion.flow_median_px,
            "head_motion_flow_p95_px": candidate.head_motion.flow_p95_px,
            "head_motion_global_shift_px": candidate.head_motion.global_shift_px,
            "head_motion_rotation_deg": candidate.head_motion.rotation_deg,
            "head_motion_ok": bool(candidate.head_motion.valid),
            "head_motion_reason": candidate.head_motion.reason,
            "anchor_score": candidate.anchor_score,
        }
    )


def _samplewise_transform_window(
    anchor_frame: int,
    fps: float,
    frame_count: int,
    window_sec: float,
) -> tuple[int, int]:
    """Return a bounded frame interval that contains one control keyframe."""
    span = max(2, int(round(max(float(fps), 1.0) * max(float(window_sec), 0.05))))
    span = min(span, max(int(frame_count), 2))
    start = max(0, min(int(anchor_frame) - span // 2, int(frame_count) - span))
    end = min(int(frame_count) - 1, start + span - 1)
    if anchor_frame < start or anchor_frame > end:
        start = max(0, min(int(anchor_frame), int(frame_count) - 2))
        end = min(int(frame_count) - 1, start + span - 1)
        start = max(0, end - span + 1)
    return int(start), int(end)
