"""Sample loading, fixation identity derivation and action-time mapping."""

from __future__ import annotations

import math
from pathlib import Path
from typing import (
    Any,
    Optional,
    Sequence,
)
import numpy as np
import pandas as pd

from headgaze_v01.application.sync_frame_map import (
    FrameSyncMap,
    FrameSyncMapError,
    validate_required_scene_frames,
)

from headgaze_v01.application.gaze_transfer._shared import parse_bool_series
from headgaze_v01.application.gaze_transfer.frame_reader import load_video_timestamps
from headgaze_v01.application.gaze_transfer.logging_io import CsvLogger
from headgaze_v01.application.gaze_transfer.models import (
    Config,
    VideoMeta,
)


def nearest_indices(values: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return nearest reference index and absolute distance for each value."""
    values = np.asarray(values, dtype=np.float64)
    reference = np.asarray(reference, dtype=np.float64)
    right = np.searchsorted(reference, values, side="left")
    right = np.clip(right, 0, len(reference) - 1)
    left = np.clip(right - 1, 0, len(reference) - 1)
    use_left = np.abs(values - reference[left]) <= np.abs(values - reference[right])
    idx = np.where(use_left, left, right)
    return idx.astype(np.int64), np.abs(values - reference[idx])


def infer_gaze_coord_mode(x: np.ndarray, y: np.ndarray, requested: str) -> str:
    if requested in {"pixel", "normalized"}:
        return requested
    finite = np.isfinite(x) & np.isfinite(y)
    if not finite.any():
        raise ValueError("No finite gaze coordinates available for auto coordinate-mode detection")
    if np.nanmin(x[finite]) >= -0.5 and np.nanmax(x[finite]) <= 1.5 and np.nanmin(y[finite]) >= -0.5 and np.nanmax(y[finite]) <= 1.5:
        return "normalized"
    return "pixel"


def infer_timestamp_scale(timestamp: np.ndarray) -> float:
    """Return raw timestamp units per second for epoch-like timestamps."""
    finite = np.asarray(timestamp, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if not len(finite):
        return 1_000.0
    magnitude = float(np.nanmedian(np.abs(finite)))
    if magnitude >= 1e14:
        return 1_000_000.0  # Unix microseconds
    if magnitude >= 1e11:
        return 1_000.0  # Unix milliseconds (SYNC-4)
    return 1.0  # relative seconds or already-second timestamps


def derive_fixation_ids(event_names: pd.Series) -> np.ndarray:
    fixation_ids = np.full(len(event_names), -1, dtype=np.int64)
    current = 0
    in_fixation = False
    for i, name in enumerate(event_names.fillna("Unknown").astype(str)):
        is_fixation = name.strip().lower() == "fixation"
        if is_fixation and not in_fixation:
            current += 1
        if is_fixation:
            fixation_ids[i] = current
        in_fixation = is_fixation
    return fixation_ids


def derive_fixation_ids_from_event_identity(
    event_names: pd.Series,
    event_ids: Sequence[Any],
) -> np.ndarray:
    """Group canonical fixation samples by their selected source event ID.

    Adjacent source fixations remain distinct even when both have the same
    event type. Samples without source membership are not assigned a made-up
    fixation identity.
    """
    fixation_ids = np.full(len(event_names), -1, dtype=np.int64)
    event_to_fixation: dict[str, int] = {}
    next_fixation_id = 0
    labels = event_names.fillna("Unknown").astype(str).to_numpy()
    for index, (label, raw_event_id) in enumerate(zip(labels, event_ids)):
        event_id = str(raw_event_id or "").strip()
        if label.strip().casefold() != "fixation" or not event_id:
            continue
        fixation_id = event_to_fixation.get(event_id)
        if fixation_id is None:
            next_fixation_id += 1
            fixation_id = next_fixation_id
            event_to_fixation[event_id] = fixation_id
        fixation_ids[index] = fixation_id
    return fixation_ids


def load_samples(
    input_dir: Path,
    scene_meta: VideoMeta,
    video_timestamp_path: Path | None,
    gaze_path: Path | None,
    event_path: Path | None,
    config: Config,
    logger: CsvLogger,
    *,
    canonical_input: Optional[dict[str, Any]] = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    canonical_input = canonical_input or config.canonical_input
    if canonical_input is not None:
        return _load_canonical_samples(
            input_dir,
            scene_meta,
            canonical_input,
            config,
            logger,
        )

    if video_timestamp_path is None or gaze_path is None or event_path is None:
        raise ValueError("Legacy transfer input requires gaze, event and video timestamp CSV files.")
    gaze = pd.read_csv(gaze_path)
    events = pd.read_csv(event_path)
    if len(gaze) != len(events):
        raise ValueError(f"Gaze/event row count mismatch: {len(gaze)} vs {len(events)}")

    gaze_x_col = "gaze_pos_x" if "gaze_pos_x" in gaze.columns else "Gaze Position X"
    gaze_y_col = "gaze_pos_y" if "gaze_pos_y" in gaze.columns else "Gaze Position Y"
    if gaze_x_col not in gaze.columns or gaze_y_col not in gaze.columns:
        raise ValueError(f"Could not find gaze x/y columns in {gaze_path}")
    event_col = "Event Name" if "Event Name" in events.columns else "event_type"
    if event_col not in events.columns:
        raise ValueError(f"Could not find event type column in {event_path}")

    timestamp = pd.to_numeric(gaze["timestamp"], errors="coerce").to_numpy(dtype=np.float64)
    event_timestamp = pd.to_numeric(events.get("Timestamp", gaze["timestamp"]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_x = pd.to_numeric(gaze[gaze_x_col], errors="coerce").to_numpy(dtype=np.float64)
    gaze_y = pd.to_numeric(gaze[gaze_y_col], errors="coerce").to_numpy(dtype=np.float64)
    gaze_valid = parse_bool_series(gaze["gaze_valid"]) if "gaze_valid" in gaze.columns else parse_bool_series(events["Gaze Valid"])
    event_names = events[event_col].fillna("Unknown").astype(str)

    video_timestamp, video_frames = load_video_timestamps(video_timestamp_path)
    timestamp_scale = infer_timestamp_scale(timestamp)
    nearest, timestamp_delta = nearest_indices(timestamp, video_timestamp)
    scene_frames = video_frames[nearest]
    scene_time_sec = (timestamp - video_timestamp[0]) / timestamp_scale
    scene_time_sec = np.where(np.isfinite(scene_time_sec), scene_time_sec, (scene_frames / scene_meta.fps))

    mode = infer_gaze_coord_mode(gaze_x, gaze_y, config.gaze_coord_mode)
    if mode == "normalized":
        gaze_x = gaze_x * scene_meta.width
        gaze_y = gaze_y * scene_meta.height

    fixation_ids = derive_fixation_ids(event_names)
    action_frames_float = (scene_time_sec + config.action_time_offset_sec) * config_action_fps(config, scene_meta)
    # The caller replaces this provisional FPS-based value with the actual
    # action FPS after action metadata is available.
    samples = pd.DataFrame(
        {
            "sample_id": np.arange(len(gaze), dtype=np.int64),
            "timestamp": timestamp.astype(np.int64),
            "event_timestamp": event_timestamp.astype(np.int64),
            "event_type": event_names.to_numpy(),
            "fixation_id": fixation_ids,
            "gaze_valid": gaze_valid.to_numpy(dtype=bool),
            "gaze_x": gaze_x,
            "gaze_y": gaze_y,
            "scene_frame": scene_frames.astype(np.int64),
            "scene_timestamp_delta_ms": timestamp_delta / timestamp_scale * 1_000.0,
            "scene_time_sec": scene_time_sec,
            "action_frame": np.round(action_frames_float).astype(np.int64),
        }
    )
    samples["valid_input"] = (
        samples["event_type"].str.strip().str.lower().eq("fixation")
        & samples["gaze_valid"]
        & np.isfinite(samples["gaze_x"])
        & np.isfinite(samples["gaze_y"])
        & (samples["scene_frame"] >= 0)
        & (samples["scene_frame"] < scene_meta.frame_count)
    )
    logger.log(
        "load_inputs",
        "Loaded gaze, event and scene-video timestamp tables",
        input_file=str(input_dir),
        gaze_rows=len(gaze),
        event_rows=len(events),
        fixation_runs=int(fixation_ids.max()) if fixation_ids.size else 0,
        fixation_rows=int((fixation_ids > 0).sum()),
        valid_fixation_rows=int(samples["valid_input"].sum()),
        gaze_coord_mode=mode,
        timestamp_delta_median_ms=float(np.nanmedian(timestamp_delta / timestamp_scale * 1_000.0)),
    )
    return samples, {
        "gaze_rows": len(gaze),
        "event_rows": len(events),
        "fixation_runs": int(fixation_ids.max()) if fixation_ids.size else 0,
        "fixation_rows": int((fixation_ids > 0).sum()),
        "valid_fixation_rows": int(samples["valid_input"].sum()),
        "gaze_coord_mode": mode,
        "video_timestamp_start": int(video_timestamp[0]),
        "video_timestamp_end": int(video_timestamp[-1]),
        "video_timestamp_rows": int(len(video_timestamp)),
        "timestamp_scale_raw_per_sec": float(timestamp_scale),
        "timestamp_delta_median_ms": float(np.nanmedian(timestamp_delta / timestamp_scale * 1_000.0)),
        "timestamp_delta_max_ms": float(np.nanmax(timestamp_delta / timestamp_scale * 1_000.0)),
    }


def _load_canonical_samples(
    input_dir: Path,
    scene_meta: VideoMeta,
    canonical_input: dict[str, Any],
    config: Config,
    logger: CsvLogger,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Adapt validated canonical sample rows to the frozen transfer dataframe."""
    rows = list(canonical_input.get("sample_rows") or [])
    if not rows:
        raise ValueError("Canonical transfer input contains no sample rows.")
    sample_ids = [int(row["sample_id"]) for row in rows]
    if len(sample_ids) != len(set(sample_ids)):
        raise ValueError("Canonical transfer input contains duplicate sample_id values.")

    sample_ids_array = np.asarray(sample_ids, dtype=np.int64)
    timestamp = np.asarray([int(row["timestamp_us"]) for row in rows], dtype=np.int64)
    source_t_session_us = np.asarray([int(row["t_session_us"]) for row in rows], dtype=np.int64)
    scene_frames = np.asarray([int(row["scene_frame_index"]) for row in rows], dtype=np.int64)
    event_names = pd.Series([str(row.get("event_type") or "unknown") for row in rows])
    event_ids = [row.get("event_id") for row in rows]
    gaze_x = pd.to_numeric(pd.Series([row.get("gaze_x_px") for row in rows]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_y = pd.to_numeric(pd.Series([row.get("gaze_y_px") for row in rows]), errors="coerce").to_numpy(dtype=np.float64)
    gaze_valid = np.asarray([row.get("gaze_valid") is True for row in rows], dtype=bool)
    fps = float(canonical_input["scene_fps"])
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("Canonical transfer input requires finite positive scene_fps.")
    if np.any(scene_frames < 0) or np.any(scene_frames >= scene_meta.frame_count):
        raise ValueError("Canonical scene_frame_index is outside the scene video frame range.")

    event_types = event_names.to_numpy()
    fixation_ids = derive_fixation_ids_from_event_identity(event_names, event_ids)
    scene_time_sec = timestamp.astype(np.float64) / 1_000_000.0
    action_frames_float = (scene_time_sec + config.action_time_offset_sec) * scene_meta.fps
    samples = pd.DataFrame(
        {
            "sample_id": sample_ids_array,
            # `timestamp` is the MP4 scene axis used by the accepted affine.
            "timestamp": timestamp,
            # Keep the original acquisition/session time separately for
            # provenance and source event audit.
            "event_timestamp": source_t_session_us,
            "t_session_us": source_t_session_us,
            "event_type": event_types,
            "event_id": [str(value) if value else "" for value in event_ids],
            "event_source_kind": [str(row.get("event_source_kind") or "") for row in rows],
            "event_source_id": [str(row.get("event_source_id") or "") for row in rows],
            "fixation_id": fixation_ids,
            "gaze_valid": gaze_valid,
            "gaze_x": gaze_x,
            "gaze_y": gaze_y,
            "scene_frame": scene_frames,
            "scene_timestamp_delta_ms": np.full(len(rows), np.nan, dtype=np.float64),
            "scene_time_sec": scene_time_sec,
            "action_frame": np.round(action_frames_float).astype(np.int64),
        }
    )
    samples["valid_input"] = (
        samples["event_type"].str.strip().str.casefold().eq("fixation")
        & samples["fixation_id"].gt(0)
        & samples["gaze_valid"]
        & np.isfinite(samples["gaze_x"])
        & np.isfinite(samples["gaze_y"])
        & (samples["scene_frame"] >= 0)
        & (samples["scene_frame"] < scene_meta.frame_count)
    )
    logger.log(
        "load_inputs",
        "Loaded V01 canonical gaze samples and selected event membership",
        input_file=str(canonical_input.get("canonical_gaze_path") or input_dir),
        gaze_rows=len(rows),
        event_rows=len({str(event_id) for event_id in event_ids if event_id}),
        fixation_runs=int(fixation_ids.max()) if fixation_ids.size else 0,
        fixation_rows=int((fixation_ids > 0).sum()),
        valid_fixation_rows=int(samples["valid_input"].sum()),
        gaze_coord_mode="pixel",
        timestamp_scale_raw_per_sec=1_000_000.0,
        scene_time_basis="scene_frame_index / scene_video_fps",
    )
    finite_session = source_t_session_us.size > 0
    return samples, {
        "gaze_rows": len(rows),
        "event_rows": len({str(event_id) for event_id in event_ids if event_id}),
        "fixation_runs": int(fixation_ids.max()) if fixation_ids.size else 0,
        "fixation_rows": int((fixation_ids > 0).sum()),
        "valid_fixation_rows": int(samples["valid_input"].sum()),
        "gaze_coord_mode": "pixel",
        "video_timestamp_start": 0,
        "video_timestamp_end": int(timestamp.max()) if timestamp.size else 0,
        "video_timestamp_rows": int(timestamp.size),
        "timestamp_scale_raw_per_sec": 1_000_000.0,
        "timestamp_delta_median_ms": None,
        "timestamp_delta_max_ms": None,
        "canonical_input_contract": str(canonical_input.get("contract") or "unknown"),
        "source_t_session_range_us": [int(source_t_session_us.min()), int(source_t_session_us.max())]
        if finite_session
        else None,
    }


def config_action_fps(config: Config, scene_meta: VideoMeta) -> float:
    # This function is intentionally only a placeholder for the initial load;
    # the actual action FPS is applied immediately after action metadata loads.
    return scene_meta.fps


def update_action_frame_mapping(
    samples: pd.DataFrame,
    scene_timestamp_start: int,
    action_meta: VideoMeta,
    offset_sec: float,
    timestamp_scale: float,
) -> None:
    scene_time_sec = (samples["timestamp"].to_numpy(dtype=np.float64) - scene_timestamp_start) / timestamp_scale
    samples["scene_time_sec"] = scene_time_sec
    action_time_sec = scene_time_sec + float(offset_sec)
    samples["action_time_sec"] = action_time_sec
    samples["action_frame"] = np.round(action_time_sec * action_meta.fps).astype(np.int64)


def update_action_frame_mapping_affine(
    samples: pd.DataFrame,
    scene_timestamp_start: int,
    action_meta: VideoMeta,
    alpha: float,
    beta_sec: float,
    timestamp_scale: float,
    config: Optional[Config] = None,
) -> None:
    """Map scene samples through the accepted motion-DTW time map.

    This is intentionally separate from :func:`update_action_frame_mapping`:
    the latter is a legacy fixed-offset compatibility path for the original
    offline SYNC-4 experiment and must not be used by the application API.
    """
    if not math.isfinite(float(alpha)) or float(alpha) <= 0:
        raise ValueError("alpha must be a finite positive temporal scale")
    if not math.isfinite(float(beta_sec)):
        raise ValueError("beta_sec must be finite")
    scene_time_sec = (
        samples["timestamp"].to_numpy(dtype=np.float64) - scene_timestamp_start
    ) / timestamp_scale
    samples["scene_time_sec"] = scene_time_sec

    # This compatibility function intentionally applies only the accepted
    # affine coefficients. A nearby frame table is never discovered here.
    action_time_sec = float(alpha) * scene_time_sec + float(beta_sec)
    samples["action_time_sec"] = action_time_sec
    samples["action_frame"] = np.round(action_time_sec * action_meta.fps).astype(np.int64)


def update_action_frame_mapping_from_frame_sync_map(
    samples: pd.DataFrame,
    frame_sync_map: FrameSyncMap,
) -> None:
    """Apply exact scene-frame rows, retaining both table times verbatim."""
    if "scene_frame" not in samples.columns:
        raise FrameSyncMapError(
            "Declared frame_sync_map cannot be applied because gaze samples have no scene_frame field."
        )
    scene_frames = samples["scene_frame"].to_numpy()
    validate_required_scene_frames(frame_sync_map, scene_frames)
    mapped_rows = [frame_sync_map.lookup(int(frame)) for frame in scene_frames]
    samples["scene_time_sec"] = [row.scene_time_sec for row in mapped_rows]
    samples["action_time_sec"] = [row.action_time_sec for row in mapped_rows]
    samples["action_frame"] = np.asarray(
        [row.action_frame for row in mapped_rows], dtype=np.int64
    )
