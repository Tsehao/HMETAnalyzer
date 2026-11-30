"""Optional derived video export for canonical fixation mapping artifacts.

The canonical Parquet files remain the fact store.  This module only creates
an explicitly requested playback convenience file and never modifies or
replaces the source video.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from headgaze_v01.application.aoi.rle import decode_mask


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _finite_float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if np.isfinite(result) else None


def _read_current_frame_masks(
    propagation_frames_path: Path,
    masks_path: Path,
) -> dict[int, list[dict[str, Any]]]:
    """Build a frame-indexed mask lookup without retaining a previous frame."""

    state_table = pq.read_table(propagation_frames_path)
    mask_table = pq.read_table(masks_path)
    state_rows = state_table.to_pylist()
    mask_by_ref = {
        str(row.get("mask_ref") or "").strip(): row
        for row in mask_table.to_pylist()
        if str(row.get("mask_ref") or "").strip()
    }
    frame_masks: dict[int, list[dict[str, Any]]] = {}
    for state in state_rows:
        try:
            frame_index = int(state.get("frame_idx"))
        except (TypeError, ValueError):
            continue
        if str(state.get("overlay_state") or "UNAVAILABLE").upper() == "UNAVAILABLE":
            continue
        if not bool(state.get("mask_available", False)):
            continue
        reference = str(state.get("mask_ref") or "").strip()
        mask = mask_by_ref.get(reference)
        if mask is None:
            continue
        rle = str(mask.get("rle_counts") or "").strip()
        try:
            width = int(mask.get("mask_width") or 0)
            height = int(mask.get("mask_height") or 0)
        except (TypeError, ValueError):
            continue
        if not rle or width <= 0 or height <= 0:
            continue
        # State owns visibility and confidence.  Keep the row local to this
        # frame so a missing/unavailable frame can never hold the prior mask.
        frame_masks.setdefault(frame_index, []).append(
            {
                "rle_counts": rle,
                "mask_width": width,
                "mask_height": height,
                "propagation_confidence": _finite_float(
                    state.get("propagation_confidence")
                ),
            }
        )
    return frame_masks


def export_canonical_overlay_video(
    source_video: Path,
    propagation_frames_path: Path | None,
    masks_path: Path | None,
    output_path: Path,
    *,
    mask_enabled: bool = True,
    expected_source_sha256: str | None = None,
) -> dict[str, Any]:
    """Create a derived video from one source video and canonical masks.

    ``mask_enabled=False`` intentionally does not inspect either canonical
    artifact.  Both modes write to a temporary sibling and atomically move it
    to the requested derived destination after the source integrity check.
    """

    source_video = Path(source_video).resolve()
    output_path = Path(output_path).resolve()
    if source_video == output_path:
        raise ValueError("A derived overlay export cannot overwrite the source video")
    if not source_video.is_file():
        raise FileNotFoundError(f"Source video is missing: {source_video}")
    source_hash_before = _sha256(source_video)
    if expected_source_sha256 and source_hash_before != str(expected_source_sha256):
        raise ValueError("Source video hash does not match the mapping lineage")

    frame_masks: dict[int, list[dict[str, Any]]] = {}
    if mask_enabled:
        if propagation_frames_path is None or masks_path is None:
            raise ValueError("Canonical propagation and mask paths are required when mask_enabled")
        propagation_frames_path = Path(propagation_frames_path).resolve()
        masks_path = Path(masks_path).resolve()
        if not propagation_frames_path.is_file() or not masks_path.is_file():
            raise FileNotFoundError("Canonical propagation/mask artifact is missing")
        frame_masks = _read_current_frame_masks(propagation_frames_path, masks_path)

    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - depends on optional runtime
        raise RuntimeError("OpenCV is required for derived overlay video export") from exc

    capture = cv2.VideoCapture(str(source_video))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError(f"Unable to open source video: {source_video}")
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    fps = fps if fps > 0.0 else 30.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    if width <= 0 or height <= 0:
        capture.release()
        raise RuntimeError("Source video has no readable dimensions")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the real video suffix so OpenCV selects a container/codec even
    # though the write is staged outside the final derived filename.
    temporary = output_path.with_name(
        f".{output_path.stem}.tmp{output_path.suffix or '.mp4'}"
    )
    if temporary.exists():
        temporary.unlink()
    writer = cv2.VideoWriter(
        str(temporary),
        cv2.VideoWriter_fourcc(*"mp4v"),
        fps,
        (width, height),
    )
    if not writer.isOpened():
        capture.release()
        raise RuntimeError(f"Unable to create derived overlay video: {temporary}")

    frame_count = 0
    masked_frame_count = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            current_masks = frame_masks.get(frame_count, ()) if mask_enabled else ()
            if current_masks:
                overlay = frame.copy()
                current_has_mask = False
                for row in current_masks:
                    try:
                        decoded = np.asarray(decode_mask(row["rle_counts"]), dtype=np.uint8)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if decoded.ndim != 2 or not np.any(decoded):
                        continue
                    if decoded.shape != (height, width):
                        decoded = cv2.resize(
                            decoded,
                            (width, height),
                            interpolation=cv2.INTER_NEAREST,
                        )
                    visible = decoded > 0
                    if not np.any(visible):
                        continue
                    color = np.zeros_like(frame)
                    color[:] = (0, 210, 120)
                    overlay[visible] = color[visible]
                    current_has_mask = True
                if current_has_mask:
                    frame = cv2.addWeighted(frame, 0.62, overlay, 0.38, 0.0)
                    masked_frame_count += 1
            writer.write(frame)
            frame_count += 1
    finally:
        capture.release()
        writer.release()

    if not temporary.is_file():
        raise RuntimeError("Derived overlay writer produced no output")
    source_hash_after = _sha256(source_video)
    if source_hash_after != source_hash_before:
        temporary.unlink(missing_ok=True)
        raise RuntimeError("Source video changed during derived overlay export")
    os.replace(temporary, output_path)
    return {
        "output_path": str(output_path),
        "source_video_sha256": source_hash_after,
        "frame_count": frame_count,
        "masked_frame_count": masked_frame_count,
        "mask_enabled": bool(mask_enabled),
    }
