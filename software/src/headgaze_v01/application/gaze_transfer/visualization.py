"""Debug keyframe, annotation and QA rendering helpers."""

from __future__ import annotations

import math
from collections import (
    Counter,
    defaultdict,
)
from pathlib import Path
from typing import (
    Any,
    Callable,
    Iterable,
    Optional,
)
import cv2
import numpy as np
import pandas as pd

from headgaze_v01.application.gaze_transfer._shared import safe_float
from headgaze_v01.application.gaze_transfer.frame_reader import VideoFrameReader
from headgaze_v01.application.gaze_transfer.logging_io import (
    CsvLogger,
    write_csv,
)
from headgaze_v01.application.gaze_transfer.models import (
    CorrespondenceSet,
    LocalTransfer,
    PipelineCancelled,
    VideoMeta,
)


# ---------------------------------------------------------------------------
# Debug and rendering
# ---------------------------------------------------------------------------


def resize_for_display(frame: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    height, width = frame.shape[:2]
    if max_side <= 0 or max(height, width) <= max_side:
        return frame.copy(), 1.0
    scale = max_side / max(height, width)
    out = cv2.resize(frame, (int(round(width * scale)), int(round(height * scale))), interpolation=cv2.INTER_AREA)
    return out, scale


def draw_point(frame: np.ndarray, xy: Iterable[float], color: tuple[int, int, int], radius: int = 10, label: str = "") -> None:
    x, y = [safe_float(v) for v in xy]
    if not math.isfinite(x) or not math.isfinite(y):
        return
    point = (int(round(x)), int(round(y)))
    cv2.circle(frame, point, radius + 3, (0, 0, 0), thickness=5, lineType=cv2.LINE_AA)
    cv2.circle(frame, point, radius, color, thickness=3, lineType=cv2.LINE_AA)
    if label:
        cv2.putText(frame, label, (point[0] + 12, point[1] - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(frame, label, (point[0] + 12, point[1] - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.65, color, 2, cv2.LINE_AA)


def save_keyframe_debug(
    debug_dir: Path,
    sequence_number: int,
    scene_frame: np.ndarray,
    action_frame: np.ndarray,
    gaze_xy: np.ndarray,
    transfer: LocalTransfer,
    correspondences: Optional[CorrespondenceSet],
) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    stem = f"keyframe_{sequence_number:04d}"
    scene_display, scene_scale = resize_for_display(scene_frame, 900)
    action_display, action_scale = resize_for_display(action_frame, 900)
    draw_point(scene_display, np.asarray(gaze_xy) * scene_scale, (0, 165, 255), radius=12, label="scene gaze")
    if transfer.valid:
        draw_point(action_display, transfer.action_xy * action_scale, (0, 220, 0), radius=12, label=f"{transfer.method} {transfer.match_confidence:.2f}")
    cv2.imwrite(str(debug_dir / f"{stem}_scene.jpg"), scene_display, [cv2.IMWRITE_JPEG_QUALITY, 90])
    cv2.imwrite(str(debug_dir / f"{stem}_action.jpg"), action_display, [cv2.IMWRITE_JPEG_QUALITY, 90])

    scene_panel = scene_display.copy()
    action_panel = action_display.copy()
    height = max(scene_panel.shape[0], action_panel.shape[0])
    canvas = np.zeros((height, scene_panel.shape[1] + action_panel.shape[1], 3), dtype=np.uint8)
    canvas[: scene_panel.shape[0], : scene_panel.shape[1]] = scene_panel
    canvas[: action_panel.shape[0], scene_panel.shape[1] :] = action_panel
    if correspondences is not None and len(correspondences.scene_xy):
        scores = correspondences.confidence_norm
        chosen = np.argsort(-scores)[: min(80, len(scores))]
        for i in chosen:
            p1 = correspondences.scene_xy[i] * scene_scale
            p2 = correspondences.action_xy[i] * action_scale + np.array([scene_panel.shape[1], 0], dtype=np.float32)
            color = (int(255 * (1 - scores[i])), int(255 * scores[i]), 80)
            cv2.line(canvas, tuple(np.round(p1).astype(int)), tuple(np.round(p2).astype(int)), color, 1, cv2.LINE_AA)
        draw_point(canvas, np.asarray(gaze_xy) * scene_scale, (0, 165, 255), radius=12, label="scene gaze")
        if transfer.valid:
            draw_point(canvas, transfer.action_xy * action_scale + np.array([scene_panel.shape[1], 0]), (0, 220, 0), radius=12, label="transfer")
    cv2.putText(canvas, f"local={transfer.local_match_count} inliers={transfer.local_inlier_count}", (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.imwrite(str(debug_dir / f"{stem}_matches.jpg"), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])


def build_frame_annotations(
    samples: pd.DataFrame,
    *,
    display_points: Optional[list[dict[str, Any]] | tuple[dict[str, Any], ...]] = None,
) -> tuple[dict[int, list[dict[str, Any]]], dict[int, list[dict[str, Any]]]]:
    scene_annotations: dict[int, list[dict[str, Any]]] = defaultdict(list)
    action_annotations: dict[int, list[dict[str, Any]]] = defaultdict(list)
    fixation_ids = pd.to_numeric(
        samples.get("fixation_id", pd.Series(0, index=samples.index)),
        errors="coerce",
    ).fillna(0).astype(int)
    event_types = (
        samples["event_type"].fillna("unknown").astype(str).str.strip().str.casefold()
        if "event_type" in samples
        else pd.Series("unknown", index=samples.index)
    )
    annotation_groups = [
        f"fixation:{fixation_id}"
        if fixation_id > 0
        else f"event:{event_type if event_type else 'unknown'}"
        for fixation_id, event_type in zip(fixation_ids, event_types)
    ]
    annotation_samples = samples.copy(deep=False)
    annotation_samples["_annotation_group"] = annotation_groups

    def _annotation_identity(group_name: str) -> tuple[int, str]:
        if group_name.startswith("fixation:"):
            return int(group_name.split(":", 1)[1]), "fixation"
        return 0, group_name.split(":", 1)[1]

    candidate_mask = samples["valid"].astype(bool)
    if "candidate_available" in samples:
        candidate_mask |= samples["candidate_available"].astype(bool)
    valid = samples[candidate_mask & np.isfinite(samples["action_gaze_x"]) & np.isfinite(samples["action_gaze_y"])]
    for frame, group in annotation_samples.groupby("scene_frame"):
        for group_name, fix_group in group.groupby("_annotation_group"):
            fixation_id, event_type = _annotation_identity(str(group_name))
            gaze_x = float(np.nanmedian(fix_group["scene_gaze_x"]))
            gaze_y = float(np.nanmedian(fix_group["scene_gaze_y"]))
            if math.isfinite(gaze_x) and math.isfinite(gaze_y):
                scene_annotations[int(frame)].append(
                    {
                        "fixation_id": fixation_id,
                        "event_type": event_type,
                        "xy": (gaze_x, gaze_y),
                    }
                )
    for frame, group in valid.merge(
        annotation_samples[["_annotation_group"]],
        left_index=True,
        right_index=True,
    ).groupby("action_frame"):
        for group_name, fix_group in group.groupby("_annotation_group"):
            fixation_id, event_type = _annotation_identity(str(group_name))
            x = float(np.nanmedian(fix_group["action_gaze_x"]))
            y = float(np.nanmedian(fix_group["action_gaze_y"]))
            if math.isfinite(x) and math.isfinite(y):
                source_values = (
                    fix_group["transfer_source"].fillna("").astype(str).str.strip()
                    if "transfer_source" in fix_group
                    else pd.Series("", index=fix_group.index)
                )
                if "mapping_source" in fix_group:
                    source_values = source_values.where(
                        source_values != "",
                        fix_group["mapping_source"].fillna("").astype(str).str.strip(),
                    )
                source_values = source_values.where(source_values != "", "unknown")
                source = str(Counter(source_values).most_common(1)[0][0])
                match_values = pd.to_numeric(fix_group["match_confidence"], errors="coerce")
                track_values = pd.to_numeric(fix_group["track_confidence"], errors="coerce")
                match_conf = float(np.nanmedian(match_values)) if np.isfinite(match_values).any() else float("nan")
                track_conf = float(np.nanmedian(track_values)) if np.isfinite(track_values).any() else float("nan")
                action_annotations[int(frame)].append(
                    {
                        "fixation_id": fixation_id,
                        "event_type": event_type,
                        "xy": (x, y),
                        "source": source,
                        "confidence_level": str(Counter(fix_group["confidence_level"]).most_common(1)[0][0]) if "confidence_level" in fix_group else "UNAVAILABLE",
                        "manual_review_required": bool(fix_group.get("manual_review_required", pd.Series(False, index=fix_group.index)).any()),
                        "mapping_reason": str(Counter(fix_group["mapping_reason"]).most_common(1)[0][0]) if "mapping_reason" in fix_group else "",
                        "match_confidence": match_conf,
                        "track_confidence": track_conf,
                    }
                )
    # Display-only rows come from the separate fixation_display_points.csv
    # export, never from the analytical sample table. They share this builder
    # with the ordinary transfer annotations so a rendered display export
    # uses precisely the same bounded interpolation as playback.
    for point in display_points or ():
        def _flag(name: str) -> bool:
            value = point.get(name)
            if isinstance(value, str):
                return value.strip().casefold() not in {"", "0", "false", "no", "n", "f"}
            return bool(value)

        if not (
            _flag("is_synthetic")
            and _flag("display_only")
            and _flag("exclude_from_statistics")
        ):
            continue
        try:
            frame = int(point["action_frame_index"])
            x = float(point["action_gaze_x"])
            y = float(point["action_gaze_y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        action_annotations[frame].append(
            {
                "fixation_id": point.get("transfer_fixation_id") or "display",
                "xy": (x, y),
                "source": "display_only",
                "confidence_level": "DISPLAY ONLY",
                "match_confidence": float("nan"),
                "track_confidence": float("nan"),
                "display_only": True,
                "display_method": str(point.get("display_method") or ""),
            }
        )
    return scene_annotations, action_annotations


def render_video(
    input_path: Path,
    output_path: Path,
    fps: float,
    annotations: dict[int, list[dict[str, Any]]],
    render_max_side: int,
    kind: str,
    logger: CsvLogger,
    progress_callback: Optional[Callable[[float], None]] = None,
    cancellation_callback: Optional[Callable[[], bool]] = None,
) -> None:
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        logger.error("render_video", f"Could not open input for rendering: {input_path}", input_file=str(input_path))
        return
    ok, first = cap.read()
    if not ok:
        cap.release()
        logger.error("render_video", f"Could not read first frame: {input_path}", input_file=str(input_path))
        return
    first_display, scale = resize_for_display(first, render_max_side)
    writer = cv2.VideoWriter(
        str(output_path),
        cv2.VideoWriter_fourcc(*"mp4v"),
        fps,
        (first_display.shape[1], first_display.shape[0]),
    )
    if not writer.isOpened():
        cap.release()
        logger.error("render_video", f"Could not open output writer: {output_path}", output_file=str(output_path))
        return

    frame_index = 0
    frame = first
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    progress_step = max(1, total_frames // 100) if total_frames > 0 else 10
    try:
        while True:
            if cancellation_callback is not None and cancellation_callback():
                raise PipelineCancelled(f"Gaze transfer cancelled during render_{kind}.")
            display, scale = resize_for_display(frame, render_max_side)
            for ann in annotations.get(frame_index, []):
                if kind == "scene":
                    color = (0, 165, 255)
                    label = (
                        f"F{ann['fixation_id']}"
                        if ann["fixation_id"] > 0
                        else str(ann.get("event_type") or "unknown").upper()
                    )
                    radius = 12
                elif ann.get("display_only"):
                    color = (190, 40, 210)
                    label = (
                        f"F{ann['fixation_id']} DISPLAY "
                        f"{ann.get('display_method', '')}"
                    ).strip()
                    radius = 11
                else:
                    source = ann.get("source", "mast3r")
                    review_only = bool(ann.get("manual_review_required", False))
                    color = (0, 180, 255) if review_only else ((0, 220, 0) if source == "cotracker" else (255, 160, 0))
                    confidence_level = ann.get("confidence_level", "")
                    event_type = str(ann.get("event_type") or "fixation")
                    prefix = (
                        f"F{ann['fixation_id']}"
                        if ann["fixation_id"] > 0
                        else event_type.upper()
                    )
                    label = f"{prefix} {'REVIEW ' if review_only else ''}{source} {confidence_level} m={ann.get('match_confidence', float('nan')):.2f} t={ann.get('track_confidence', float('nan')):.2f}"
                    radius = 10 if source == "cotracker" else 14
                draw_point(display, np.asarray(ann["xy"]) * scale, color, radius=radius, label=label)
            cv2.putText(display, f"frame={frame_index}  {kind}", (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(display, f"frame={frame_index}  {kind}", (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)
            writer.write(display)
            frame_index += 1
            if progress_callback is not None and (
                frame_index == 1 or frame_index % progress_step == 0
            ):
                progress_callback(
                    min(1.0, frame_index / max(total_frames, frame_index, 1))
                )
            ok, frame = cap.read()
            if not ok:
                break
    finally:
        writer.release()
        cap.release()
    if progress_callback is not None:
        progress_callback(1.0)
    logger.log(
        "render_video",
        f"Rendered {kind} overlay video",
        output_file=str(output_path),
        frames=frame_index,
        width=int(first_display.shape[1]),
        height=int(first_display.shape[0]),
    )


def choose_qa_fixations(samples: pd.DataFrame, count: int = 20) -> list[int]:
    ids = sorted(int(x) for x in samples.loc[samples["fixation_id"] > 0, "fixation_id"].unique())
    if len(ids) <= count:
        return ids
    positions = np.linspace(0, len(ids) - 1, count).round().astype(int)
    return [ids[int(i)] for i in positions]


def make_qa_contact_sheet(
    samples: pd.DataFrame,
    scene_meta: VideoMeta,
    action_meta: VideoMeta,
    output_dir: Path,
    logger: CsvLogger,
    cancellation_callback: Optional[Callable[[], bool]] = None,
) -> list[int]:
    qa_dir = output_dir / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    fixation_ids = choose_qa_fixations(samples, 20)
    tiles: list[np.ndarray] = []
    review_rows: list[dict[str, Any]] = []
    tile_width, tile_height = 580, 330
    panel_width = 280
    panel_max_side = min(panel_width, tile_height - 54)
    scene_reader = VideoFrameReader(scene_meta.path)
    action_reader = VideoFrameReader(action_meta.path)
    try:
        for fixation_id in fixation_ids:
            if cancellation_callback is not None and cancellation_callback():
                raise PipelineCancelled("Gaze transfer cancelled during QA output.")
            group = samples[samples["fixation_id"] == fixation_id].sort_values("timestamp")
            candidate_mask = group["valid"].astype(bool)
            if "candidate_available" in group:
                candidate_mask |= group["candidate_available"].astype(bool)
            valid_group = group[candidate_mask & np.isfinite(group["action_gaze_x"]) & np.isfinite(group["action_gaze_y"])]
            row = valid_group.iloc[len(valid_group) // 2] if len(valid_group) else group.iloc[len(group) // 2]
            scene_frame_index = int(row["scene_frame"])
            action_frame_index = int(row["action_frame"])
            scene_frame = scene_reader.read(scene_frame_index)
            action_frame = (
                action_reader.read(action_frame_index)
                if 0 <= action_frame_index < action_meta.frame_count
                else None
            )
            tile = np.full((tile_height, tile_width, 3), 30, dtype=np.uint8)
            if scene_frame is not None:
                scene_display, scene_scale = resize_for_display(scene_frame, panel_max_side)
                x0 = (panel_width - scene_display.shape[1]) // 2
                y0 = 54 + (tile_height - 54 - scene_display.shape[0]) // 2
                tile[y0 : y0 + scene_display.shape[0], x0 : x0 + scene_display.shape[1]] = scene_display
                draw_point(tile, np.asarray([row["scene_gaze_x"], row["scene_gaze_y"]]) * scene_scale + np.array([x0, y0]), (0, 165, 255), radius=7)
            if action_frame is not None:
                action_display, action_scale = resize_for_display(action_frame, panel_max_side)
                x0 = panel_width + (panel_width - action_display.shape[1]) // 2
                y0 = 54 + (tile_height - 54 - action_display.shape[0]) // 2
                tile[y0 : y0 + action_display.shape[0], x0 : x0 + action_display.shape[1]] = action_display
                if math.isfinite(safe_float(row.get("action_gaze_x", float("nan")))) and math.isfinite(safe_float(row.get("action_gaze_y", float("nan")))):
                    action_color = (0, 180, 255) if bool(row.get("manual_review_required", False)) else (0, 220, 0)
                    draw_point(tile, np.asarray([row["action_gaze_x"], row["action_gaze_y"]]) * action_scale + np.array([x0, y0]), action_color, radius=7)
            cv2.putText(tile, f"F{fixation_id}  S{scene_frame_index} -> A{action_frame_index}", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.putText(tile, "scene gaze", (10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 165, 255), 1, cv2.LINE_AA)
            cv2.putText(tile, "action transfer", (panel_width + 10, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 220, 0), 1, cv2.LINE_AA)
            cv2.imwrite(str(qa_dir / f"fixation_F{fixation_id:02d}.jpg"), tile, [cv2.IMWRITE_JPEG_QUALITY, 95])
            tiles.append(tile)
            review_rows.append(
                {
                    "fixation_id": fixation_id,
                    "scene_frame": scene_frame_index,
                    "action_frame": action_frame_index,
                    "scene_gaze_x": safe_float(row["scene_gaze_x"]),
                    "scene_gaze_y": safe_float(row["scene_gaze_y"]),
                    "action_gaze_x": safe_float(row.get("action_gaze_x", float("nan"))),
                    "action_gaze_y": safe_float(row.get("action_gaze_y", float("nan"))),
                    "valid": bool(row.get("valid", False)),
                    "match_confidence": safe_float(row.get("match_confidence", float("nan"))),
                    "track_confidence": safe_float(row.get("track_confidence", float("nan"))),
                    "manual_object_label": "",
                    "manual_notes": "",
                }
            )
    finally:
        scene_reader.close()
        action_reader.close()
    columns = 4
    rows = int(math.ceil(len(tiles) / columns)) if tiles else 1
    sheet = np.full((rows * tile_height, columns * tile_width, 3), 0, dtype=np.uint8)
    for i, tile in enumerate(tiles):
        r, c = divmod(i, columns)
        sheet[r * tile_height : (r + 1) * tile_height, c * tile_width : (c + 1) * tile_width] = tile
    cv2.imwrite(str(qa_dir / "fixation_qa_contact_sheet.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
    write_csv(qa_dir / "manual_review_template.csv", review_rows)
    logger.log("qa", "Created fixation QA contact sheet and manual review template", output_file=str(qa_dir))
    return fixation_ids
