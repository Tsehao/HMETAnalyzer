from __future__ import annotations

import csv
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Optional

import numpy as np

from headgaze_v01.adapters.mindlink_mapping import (
    MERGED_GAZE_FILENAME,
    MERGED_VIDEO_FILENAME,
    MindLinkSegmentEntry,
    discover_mindlink_segments,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.infrastructure.media_probe import (
    FrameCountPolicy,
    probe_media_file,
    probe_video_frame_pts_us,
)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DEFAULT_FPS = 30.0
_FRAME0_GLITCH_WINDOW_S = 5.0


def resolve_ffmpeg_executable() -> Optional[str]:
    """Locate ffmpeg in PATH or bundled under software/bin/."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    bin_dir = Path(__file__).resolve().parents[3] / "bin"
    for name in ("ffmpeg.exe", "ffmpeg"):
        candidate = bin_dir / name
        if candidate.is_file():
            return str(candidate)
    return None


def _format_concat_entry(path: Path) -> str:
    posix = path.resolve(strict=True).as_posix().replace("'", "'\\''")
    return f"file '{posix}'"


def _is_fresh_merged_video(
    merged_path: Path, segment_paths: list[Path]
) -> bool:
    try:
        if merged_path.is_symlink() or not merged_path.is_file():
            return False
        merged_stat = merged_path.stat()
        if merged_stat.st_size <= 0:
            return False
        newest_src_mtime = max(p.stat().st_mtime_ns for p in segment_paths)
        if merged_stat.st_mtime_ns < newest_src_mtime:
            return False
    except OSError:
        return False

    merged_info = probe_media_file(
        merged_path, frame_count_policy=FrameCountPolicy.METADATA_ONLY
    )
    if merged_info.total_frames is None or merged_info.total_frames <= 0:
        return False
    segment_infos = [
        probe_media_file(p, frame_count_policy=FrameCountPolicy.METADATA_ONLY)
        for p in segment_paths
    ]
    if all(info.total_frames is not None and info.total_frames > 0 for info in segment_infos):
        expected_total = sum(int(info.total_frames or 0) for info in segment_infos)
        return merged_info.total_frames == expected_total
    return True


def ensure_mindlink_merged_video(
    source_dir: Path, video_files: tuple[str, ...]
) -> Path:
    """Return the single or losslessly concatenated source scene video path.

    For single-segment recordings, returns ``source_dir / video_files[0]``
    without creating any new file.  For multi-segment recordings, losslessly
    concatenates segments into ``source_dir / session_merged.mp4`` via FFmpeg
    stream copy (reusing an up-to-date merged file if present).
    """
    if not video_files:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"No MindLink session-*.mp4 files found in '{source_dir}'",
        )
    segment_paths = [source_dir / name for name in video_files]
    for seg_path in segment_paths:
        if not seg_path.is_file() or seg_path.is_symlink():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"MindLink video segment missing or invalid: '{seg_path}'",
            )
    if len(segment_paths) == 1:
        return segment_paths[0]

    merged_path = source_dir / MERGED_VIDEO_FILENAME
    if _is_fresh_merged_video(merged_path, segment_paths):
        return merged_path

    ffmpeg = resolve_ffmpeg_executable()
    if not ffmpeg:
        raise HeadGazeError(
            ErrorCode.IMPORT_JOB_FAILED,
            "FFmpeg executable is required to losslessly merge multi-segment MindLink videos.",
            suggested_action="Ensure ffmpeg is available in PATH or software/bin/.",
        )

    tmp_path = source_dir / f".{MERGED_VIDEO_FILENAME}.{uuid.uuid4().hex[:8]}.tmp.mp4"
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            concat_list = Path(tmp_dir) / "concat_list.txt"
            concat_list.write_text(
                "\n".join(_format_concat_entry(p) for p in segment_paths) + "\n",
                encoding="utf-8",
            )
            cmd = [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list),
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(tmp_path),
            ]
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=600,
                creationflags=_NO_WINDOW,
            )
        if completed.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            stderr_msg = (completed.stderr or "").strip()
            raise HeadGazeError(
                ErrorCode.IMPORT_JOB_FAILED,
                f"Failed to merge MindLink video segments into '{merged_path.name}': {stderr_msg or f'ffmpeg exited {completed.returncode}'}",
            )
        os.replace(tmp_path, merged_path)
        return merged_path
    except HeadGazeError:
        raise
    except Exception as error:
        raise HeadGazeError(
            ErrorCode.IMPORT_JOB_FAILED,
            f"Failed to merge MindLink video segments: {error}",
        ) from error
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _merge_gaze_csv_segments(
    source_dir: Path, gaze_files: tuple[str, ...]
) -> Path:
    target = source_dir / MERGED_GAZE_FILENAME
    tmp_target = source_dir / f".{MERGED_GAZE_FILENAME}.{uuid.uuid4().hex[:8]}.tmp"

    first_path = source_dir / gaze_files[0]
    with first_path.open("r", encoding="utf-8-sig", newline="") as fh:
        first_reader = csv.reader(fh)
        first_header = next(first_reader, None)
    if not first_header:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            f"MindLink gaze file '{gaze_files[0]}' has no header row",
        )

    try:
        with tmp_target.open("w", encoding="utf-8", newline="") as out_fh:
            writer = csv.writer(out_fh)
            writer.writerow(first_header)
            for idx, name in enumerate(gaze_files):
                seg_path = source_dir / name
                with seg_path.open("r", encoding="utf-8-sig", newline="") as in_fh:
                    seg_reader = csv.reader(in_fh)
                    seg_header = next(seg_reader, None)
                    if seg_header is None:
                        continue
                    if seg_header == first_header:
                        # Stream remaining lines verbatim for fast multi-hundred-thousand row merges.
                        out_fh.flush()
                        for line in in_fh:
                            if not line.endswith("\n"):
                                out_fh.write(line + "\n")
                            else:
                                out_fh.write(line)
                    else:
                        in_fh.seek(0)
                        dict_reader = csv.DictReader(in_fh)
                        for row in dict_reader:
                            writer.writerow([row.get(col, "") for col in first_header])
        os.replace(tmp_target, target)
        return target
    finally:
        if tmp_target.exists():
            try:
                tmp_target.unlink(missing_ok=True)
            except OSError:
                pass


def _parse_finite_float(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    text = value.strip()
    if not text or text.casefold() in {"nan", "null", "inf", "-inf"}:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _parse_int_strict(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    text = value.strip()
    if not text or text.casefold() in {"nan", "null"}:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            flt = float(text)
        except ValueError:
            return None
        return int(flt) if math.isfinite(flt) else None


def _read_gaze_frame_anchors(
    gaze_path: Optional[Path],
) -> tuple[Optional[float], list[tuple[float, int]]]:
    """Extract first gaze timestamp (s) and clean (Timestamp_s, Frame_Index) pairs."""
    if gaze_path is None or not gaze_path.is_file():
        return None, []
    first_ts_s: Optional[float] = None
    raw_pairs: list[tuple[float, int]] = []
    with gaze_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            ts_s = _parse_finite_float(row.get("Timestamp"))
            if ts_s is None:
                continue
            if first_ts_s is None or ts_s < first_ts_s:
                first_ts_s = ts_s
            frame_idx = _parse_int_strict(row.get("Frame_Index"))
            if frame_idx is not None and frame_idx >= 0:
                raw_pairs.append((ts_s, frame_idx))
    if first_ts_s is None or not raw_pairs:
        return first_ts_s, []

    # Guard against trailing recorder flush glitch where Frame_Index resets to 0.
    filtered = [
        (ts_s, frame_idx)
        for ts_s, frame_idx in raw_pairs
        if not (frame_idx == 0 and (ts_s - first_ts_s) > _FRAME0_GLITCH_WINDOW_S)
    ]
    return first_ts_s, filtered


def _build_segment_timestamps_ms(
    seg_video: Path,
    gaze_path: Optional[Path],
    video_entry: MindLinkSegmentEntry,
    gaze_entry: Optional[MindLinkSegmentEntry],
    prev_end_ms: Optional[int],
    warnings: list[str],
) -> tuple[list[int], int]:
    """Generate monotonic frame timestamps (ms) for one MindLink video segment."""
    media_info = probe_media_file(seg_video)
    fps = float(media_info.fps) if media_info.fps and media_info.fps > 0 else _DEFAULT_FPS
    pts_us = probe_video_frame_pts_us(seg_video)

    first_ts_s, pairs = _read_gaze_frame_anchors(gaze_path)

    n_frames: Optional[int] = None
    rel_pts_ms: list[int]
    if pts_us and (media_info.total_frames is None or len(pts_us) == media_info.total_frames):
        n_frames = len(pts_us)
        origin_pts = pts_us[0]
        rel_pts_ms = [(p - origin_pts) // 1000 for p in pts_us]
    elif media_info.total_frames and media_info.total_frames > 0:
        n_frames = int(media_info.total_frames)
        rel_pts_ms = [int(round(i * 1000.0 / fps)) for i in range(n_frames)]
    else:
        max_f = max((f for _t, f in pairs), default=0)
        n_frames = max(1, max_f + 1)
        rel_pts_ms = [int(round(i * 1000.0 / fps)) for i in range(n_frames)]
        warnings.append(
            f"MINDLINK_VIDEO_PROBE_FALLBACK: could not probe exact frames for '{seg_video.name}'; "
            f"estimated {n_frames} frames at {fps:.2f} fps."
        )

    anchor_ms: Optional[int] = None
    if pairs:
        seen_frames = {f for _t, f in pairs}
        min_frame = min(seen_frames)
        # Subsequent segments (e.g., gaze_data-1.csv) may use 1-based Frame_Index.
        frame_offset = 1 if (0 not in seen_frames and min_frame >= 1) else 0
        offsets_ms = [
            ts_s * 1000.0 - rel_pts_ms[frame_idx - frame_offset]
            for ts_s, frame_idx in pairs
            if 0 <= (frame_idx - frame_offset) < n_frames
        ]
        if offsets_ms:
            anchor_ms = int(round(float(np.median(offsets_ms))))

    if anchor_ms is None:
        if (
            first_ts_s is not None
            and video_entry.start_time_ms is not None
            and gaze_entry is not None
            and gaze_entry.start_time_ms is not None
        ):
            anchor_ms = int(round(first_ts_s * 1000.0)) + (
                video_entry.start_time_ms - gaze_entry.start_time_ms
            )
        elif prev_end_ms is not None:
            anchor_ms = prev_end_ms + max(1, int(round(1000.0 / fps)))
        elif first_ts_s is not None:
            anchor_ms = int(round(first_ts_s * 1000.0))
        else:
            anchor_ms = 0

    timestamps: list[int] = []
    prev_ts = prev_end_ms
    for rel in rel_pts_ms:
        ts_ms = anchor_ms + rel
        if prev_ts is not None and ts_ms < prev_ts:
            ts_ms = prev_ts
        timestamps.append(ts_ms)
        prev_ts = ts_ms

    return timestamps, n_frames


def stage_mindlink_canonical_files(staging_source_dir: Path) -> list[str]:
    """Create canonical video_timestamp.csv (and merged gaze CSV) in staging."""
    warnings: list[str] = []
    inventory = discover_mindlink_segments(staging_source_dir, allow_symlinks=True)
    if not inventory.video_entries:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"No MindLink session-*.mp4 files found in '{staging_source_dir}'",
        )
    if not inventory.gaze_entries:
        raise HeadGazeError(
            ErrorCode.SOURCE_NOT_FOUND,
            f"No MindLink gaze_data-*.csv files found in '{staging_source_dir}'",
        )

    if len(inventory.gaze_files) > 1:
        _merge_gaze_csv_segments(staging_source_dir, inventory.gaze_files)

    gaze_by_index = {entry.index: entry for entry in inventory.gaze_entries}
    all_timestamps_ms: list[int] = []
    prev_end_ms: Optional[int] = None

    for pos, video_entry in enumerate(inventory.video_entries):
        gaze_entry = gaze_by_index.get(video_entry.index)
        if gaze_entry is None and pos < len(inventory.gaze_entries):
            gaze_entry = inventory.gaze_entries[pos]
        seg_video = staging_source_dir / video_entry.file_name
        gaze_path = (
            staging_source_dir / gaze_entry.file_name
            if gaze_entry is not None
            else None
        )
        seg_ts, _n_frames = _build_segment_timestamps_ms(
            seg_video,
            gaze_path,
            video_entry,
            gaze_entry,
            prev_end_ms,
            warnings,
        )
        if seg_ts:
            all_timestamps_ms.extend(seg_ts)
            prev_end_ms = seg_ts[-1]

    if not all_timestamps_ms:
        raise HeadGazeError(
            ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
            "Failed to generate any frame timestamps for MindLink recording.",
        )

    video_ts_target = staging_source_dir / "video_timestamp.csv"
    tmp_ts_target = staging_source_dir / f".video_timestamp.{uuid.uuid4().hex[:8]}.tmp.csv"
    try:
        with tmp_ts_target.open("w", encoding="utf-8", newline="") as out_fh:
            writer = csv.writer(out_fh)
            writer.writerow(["timestamp", "frame_index"])
            for frame_idx, ts_ms in enumerate(all_timestamps_ms):
                writer.writerow([ts_ms, frame_idx])
        os.replace(tmp_ts_target, video_ts_target)
    finally:
        if tmp_ts_target.exists():
            try:
                tmp_ts_target.unlink(missing_ok=True)
            except OSError:
                pass

    return warnings
