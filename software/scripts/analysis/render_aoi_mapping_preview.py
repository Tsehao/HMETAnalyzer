#!/usr/bin/env python3
"""Render a tracking result as a frame-indexed AOI mask preview video.

This is intentionally a small backend verification utility.  It reads the
persisted Parquet result produced by ``AoiTrackingService`` and never reruns
the tracker, so the video is a direct inspection of the stored masks.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
SOFTWARE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SCRIPTS_ROOT))
import dev_env

dev_env.configure_environment()

SOURCE_ROOT = SOFTWARE_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

import cv2
import numpy as np
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.rle import decode_mask


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--masks", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--aoi-id", required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--run-json", type=Path)
    parser.add_argument("--start-frame", type=int)
    parser.add_argument("--end-frame", type=int)
    parser.add_argument("--anchor-frame", type=int)
    return parser.parse_args()


def _resolve_output_path(requested: Path) -> Path:
    """Route CLI output through the managed reports directory."""
    return dev_env.managed_output_file(requested, category="reports")


def _load_run_metadata(args: argparse.Namespace) -> dict[str, Any]:
    if args.run_json is None:
        return {}
    with args.run_json.open("r", encoding="utf-8") as file:
        return json.load(file)


def _load_masks(
    masks_path: Path,
    *,
    aoi_id: str,
    run_id: str | None,
) -> dict[int, dict[str, Any]]:
    table = pq.read_table(masks_path)
    rows = table.to_pylist()
    selected: dict[int, dict[str, Any]] = {}
    for row in rows:
        if row.get("aoi_id") != aoi_id:
            continue
        if run_id is not None and row.get("run_id") != run_id:
            continue
        frame_idx = int(row["frame_idx"])
        # The active revision is the one that should be shown.  If a legacy
        # result contains duplicates, prefer the highest active revision.
        if frame_idx not in selected or bool(row.get("is_active")):
            selected[frame_idx] = row
    return selected


def _open_writer(output_path: Path, fps: float, size: tuple[int, int]) -> cv2.VideoWriter:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    for codec in ("mp4v", "avc1"):
        writer = cv2.VideoWriter(
            str(output_path),
            cv2.VideoWriter_fourcc(*codec),
            fps,
            size,
        )
        if writer.isOpened():
            return writer
        writer.release()
    raise RuntimeError(f"Unable to create video writer for {output_path}")


def _draw_mask(frame: np.ndarray, row: dict[str, Any]) -> None:
    mask = decode_mask(str(row.get("rle_counts") or ""))
    if mask.shape != frame.shape[:2] or not np.any(mask):
        return

    # Orange is deliberately distinct from the green gaze/cursor overlays in
    # the application, making the segmentation boundary easy to inspect.
    color = np.array([0, 165, 255], dtype=np.uint8)  # BGR
    overlay = frame.copy()
    overlay[mask > 0] = color
    frame[:] = cv2.addWeighted(frame, 0.65, overlay, 0.35, 0)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(frame, contours, -1, (0, 120, 255), 2)

    bbox = (
        row.get("bbox_x"),
        row.get("bbox_y"),
        row.get("bbox_w"),
        row.get("bbox_h"),
    )
    if all(value is not None for value in bbox):
        x, y, width, height = (int(value) for value in bbox)
        cv2.rectangle(frame, (x, y), (x + width, y + height), (0, 215, 255), 1)


def render_preview(
    *,
    video_path: Path,
    masks_path: Path,
    output_path: Path,
    aoi_id: str,
    run_id: str | None,
    start_frame: int,
    end_frame: int,
    anchor_frame: int | None,
) -> dict[str, Any]:
    masks = _load_masks(masks_path, aoi_id=aoi_id, run_id=run_id)
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise RuntimeError(f"Unable to open scene video: {video_path}")

    fps = float(capture.get(cv2.CAP_PROP_FPS) or 30.0)
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if width <= 0 or height <= 0:
        capture.release()
        raise RuntimeError(f"Unable to determine video dimensions: {video_path}")

    capture.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    writer = _open_writer(output_path, fps, (width, height))
    written = 0
    mask_frames = 0
    try:
        frame_idx = start_frame
        while frame_idx <= end_frame:
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            row = masks.get(frame_idx)
            if row is not None:
                _draw_mask(frame, row)
                mask_frames += 1

            status = "visible" if row is not None else "not visible"
            cv2.rectangle(frame, (0, 0), (width, 72), (0, 0, 0), thickness=-1)
            cv2.putText(
                frame,
                f"{aoi_id} | frame {frame_idx} | mask {status}",
                (18, 28),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.72,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
            )
            run_label = run_id or "all runs"
            anchor_label = str(anchor_frame) if anchor_frame is not None else "unknown"
            cv2.putText(
                frame,
                f"run {run_label} | anchor {anchor_label} | range {start_frame}-{end_frame}",
                (18, 57),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.58,
                (220, 220, 220),
                1,
                cv2.LINE_AA,
            )
            writer.write(frame)
            written += 1
            frame_idx += 1
    finally:
        writer.release()
        capture.release()

    return {
        "output": str(output_path),
        "aoi_id": aoi_id,
        "run_id": run_id,
        "start_frame": start_frame,
        "end_frame": end_frame,
        "frames_written": written,
        "frames_with_mask": mask_frames,
        "fps": fps,
        "width": width,
        "height": height,
    }


def main() -> None:
    args = _parse_args()
    args.output = _resolve_output_path(args.output)
    metadata = _load_run_metadata(args)
    run_id = args.run_id or metadata.get("run_id")
    start_frame = args.start_frame
    if start_frame is None:
        start_frame = int(metadata.get("start_frame", 0))
    end_frame = args.end_frame
    if end_frame is None:
        end_frame = int(metadata.get("end_frame", start_frame))
    anchor_frame = args.anchor_frame
    if anchor_frame is None and "anchor_frame" in metadata:
        anchor_frame = int(metadata["anchor_frame"])

    summary = render_preview(
        video_path=args.video,
        masks_path=args.masks,
        output_path=args.output,
        aoi_id=args.aoi_id,
        run_id=run_id,
        start_frame=start_frame,
        end_frame=end_frame,
        anchor_frame=anchor_frame,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
