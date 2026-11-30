from __future__ import annotations

import csv
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time

# Suppress console windows for ffprobe children under frozen windowed builds.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_TIMELINE_PROBE_TIMEOUT_S = 900.0
_CANCEL_POLL_S = 0.25
_TIMELINE_CACHE_SCHEMA = 1
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class MediaInfo:
    width: Optional[int] = None
    height: Optional[int] = None
    duration_s: Optional[float] = None
    fps: Optional[float] = None
    total_frames: Optional[int] = None
    frame_count_source: Optional[str] = None
    codec: Optional[str] = None
    # MP4/MOV files may store camera orientation in a display matrix while
    # keeping the encoded raster dimensions unchanged.  FFmpeg's default
    # ``-autorotate`` applies that matrix to rawvideo output, so consumers
    # need the effective display dimensions rather than only width/height.
    rotation_deg: Optional[float] = None


@dataclass(frozen=True)
class VideoFrameTimestamps:
    """Decoded presentation timestamps, normalized to the first displayed frame."""

    frame_times_us: tuple[int, ...]
    frame_durations_us: tuple[int, ...]
    source: str
    origin_pts_us: int

    @property
    def duration_us(self) -> int:
        if not self.frame_times_us:
            return 0
        return self.frame_times_us[-1] + self.frame_durations_us[-1]


def probe_video_frame_timestamps(
    video_path: Path,
    *,
    expected_frame_count: int | None = None,
    prefer_packets: bool = False,
    is_cancelled: Callable[[], bool] | None = None,
    cache_dir: Path | None = None,
) -> VideoFrameTimestamps | None:
    """Read every frame's presentation timestamp with ffprobe.

    Frame indexes in this timeline are display-order indexes. If ffprobe does
    not return a complete, strictly increasing timeline, return ``None`` so a
    caller cannot silently treat an average FPS estimate as authoritative.
    ``is_cancelled`` stops a running probe. ``cache_dir`` reuses a timeline
    for the same file size, modification time and frame count.
    """
    video_path = Path(video_path)
    if not video_path.is_file():
        return None
    cache_path = _timeline_cache_path(video_path, expected_frame_count, cache_dir)
    if cache_path is not None:
        cached = _read_timeline_cache(cache_path, expected_frame_count)
        if cached is not None:
            return cached
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    # MP4/MOV normally store one timestamped video packet per displayed frame.
    # Demuxing those timestamps avoids decoding a long recording merely to
    # begin alignment. Require the known decoded frame count and unique PTS;
    # formats that do not satisfy this contract use the decoded-frame path.
    modes = ("packets", "frames") if prefer_packets and expected_frame_count else ("frames",)
    for mode in modes:
        packet_mode = mode == "packets"
        fields = (
            "packet=pts_time,duration_time,flags"
            if packet_mode
            else "frame=best_effort_timestamp_time,pts_time,pkt_duration_time"
        )
        command = [
            ffprobe, "-v", "error", "-select_streams", "v:0",
            f"-show_{mode}", "-show_entries", fields, "-of", "json", str(video_path),
        ]
        try:
            if is_cancelled is None:
                completed = subprocess.run(
                    command, capture_output=True, text=True, timeout=180,
                    creationflags=_NO_WINDOW,
                )
                returncode, stdout = completed.returncode, completed.stdout
            else:
                outcome = _run_cancellable(command, is_cancelled, _TIMELINE_PROBE_TIMEOUT_S)
                if outcome is None:
                    if is_cancelled():
                        return None
                    continue
                returncode, stdout = outcome
            if returncode != 0:
                continue
            payload = json.loads(stdout)
        except (OSError, subprocess.SubprocessError, TypeError, ValueError):
            continue
        entries = payload.get(mode) if isinstance(payload, dict) else None
        timeline = _presentation_timeline(
            entries, expected_frame_count=expected_frame_count, packet_mode=packet_mode
        )
        if timeline is not None:
            if cache_path is not None:
                _write_timeline_cache(cache_path, timeline)
            return timeline
    return None


def _run_cancellable(
    command: list[str], is_cancelled: Callable[[], bool], timeout_s: float,
) -> tuple[int, str] | None:
    """Run ffprobe, killing it on cancellation or timeout."""
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        creationflags=_NO_WINDOW,
    )
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            stdout, _stderr = process.communicate(timeout=_CANCEL_POLL_S)
            return process.returncode, stdout
        except subprocess.TimeoutExpired:
            if is_cancelled() or time.monotonic() >= deadline:
                process.kill()
                process.communicate()
                return None


def _timeline_cache_path(
    video_path: Path, expected_frame_count: int | None, cache_dir: Path | None,
) -> Path | None:
    if cache_dir is None or not expected_frame_count:
        return None
    try:
        resolved = video_path.resolve(strict=True)
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return None
    name = f"{resolved.stem}.{stat.st_size}.{stat.st_mtime_ns}.{int(expected_frame_count)}.timeline.csv"
    return Path(cache_dir) / name


def _read_timeline_cache(
    path: Path, expected_frame_count: int | None,
) -> VideoFrameTimestamps | None:
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            header = json.loads(stream.readline())
            rows = [tuple(int(value) for value in row) for row in csv.reader(stream)]
        source = str(header["source"])
        origin = int(header["origin_pts_us"])
        times = tuple(row[0] for row in rows)
        durations = tuple(row[1] for row in rows)
    except (OSError, ValueError, KeyError, IndexError, TypeError, csv.Error):
        return None
    if (
        header.get("schema") != _TIMELINE_CACHE_SCHEMA
        or len(times) != int(expected_frame_count or 0)
        or not times
        or times[0] != 0
        or any(later <= earlier for earlier, later in zip(times, times[1:]))
        or any(duration <= 0 for duration in durations)
    ):
        return None
    return VideoFrameTimestamps(times, durations, source, origin)


def _write_timeline_cache(path: Path, timeline: VideoFrameTimestamps) -> None:
    """Best-effort atomic cache write; cache I/O errors never fail a probe."""
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write(json.dumps({
                "schema": _TIMELINE_CACHE_SCHEMA,
                "source": timeline.source,
                "origin_pts_us": timeline.origin_pts_us,
            }) + "\n")
            stream.writelines(
                f"{frame_time},{duration}\n"
                for frame_time, duration in zip(timeline.frame_times_us, timeline.frame_durations_us)
            )
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError:
        pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _presentation_timeline(
    entries: object, *, expected_frame_count: int | None, packet_mode: bool,
) -> VideoFrameTimestamps | None:
    if not isinstance(entries, list) or not entries:
        return None
    raw: list[tuple[int, int | None, int]] = []
    for ordinal, frame in enumerate(entries):
        if not isinstance(frame, dict):
            return None
        # Discard-marked packets can correspond to preroll rather than a
        # displayed frame. Do not infer a frame map from such a stream.
        if packet_mode and "D" in str(frame.get("flags", "")):
            return None
        pts_value = frame.get("best_effort_timestamp_time")
        if pts_value in (None, ""):
            pts_value = frame.get("pts_time")
        try:
            pts_us = int(round(float(pts_value) * 1_000_000.0))
        except (TypeError, ValueError, OverflowError):
            return None
        duration_value = frame.get("duration_time" if packet_mode else "pkt_duration_time")
        try:
            duration_us = int(round(float(duration_value) * 1_000_000.0))
            if duration_us <= 0:
                duration_us = None
        except (TypeError, ValueError, OverflowError):
            duration_us = None
        raw.append((pts_us, duration_us, ordinal))
    # B-frame packets arrive in decode order. Frame indices always follow
    # presentation order, so sort the PTS/duration pairs before assigning them.
    raw.sort(key=lambda item: (item[0], item[2]))
    if expected_frame_count is not None and len(raw) != int(expected_frame_count):
        return None
    origin = raw[0][0]
    times = tuple(pts - origin for pts, _duration, _ordinal in raw)
    if any(later <= earlier for earlier, later in zip(times, times[1:])):
        return None
    deltas = [later - earlier for earlier, later in zip(times, times[1:])]
    positive_deltas = sorted(delta for delta in deltas if delta > 0)
    fallback_duration = positive_deltas[len(positive_deltas) // 2] if positive_deltas else 33_333
    durations: list[int] = []
    for index, (_pts, declared, _ordinal) in enumerate(raw):
        duration = declared or (deltas[index] if index < len(deltas) else 0) or fallback_duration
        durations.append(max(1, int(duration)))
    return VideoFrameTimestamps(
        frame_times_us=times, frame_durations_us=tuple(durations),
        source="ffprobe_packet_pts" if packet_mode else "ffprobe_best_effort_pts",
        origin_pts_us=origin,
    )


_PTS_MEMO_LIMIT = 8
_pts_memo: dict[tuple[str, int, int], tuple[int, ...]] = {}
_pts_memo_lock = threading.Lock()


def probe_video_frame_pts_us(
    video_path: Path,
    *,
    timeout: float = 600.0,
    cache_dir: Path | None = None,
) -> list[int] | None:
    """Return every video packet's presentation time in microseconds.

    ``packet=pts_time`` is read from the container without decoding pictures,
    so this stays cheap on long recordings where a frame-level probe would
    decode the whole file. Packets arrive in decode order; sorting restores
    presentation order, so the list index is the displayed frame index.
    Returns ``None`` when the timeline cannot be read.
    """
    try:
        resolved = Path(video_path).resolve(strict=True)
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return None
    if not resolved.is_file():
        return None
    size = int(stat.st_size)
    mtime_ns = int(stat.st_mtime_ns)
    key = (str(resolved), size, mtime_ns)
    disk_path = (
        Path(cache_dir) / f"{resolved.stem}.{size}.{mtime_ns}.pts_us.csv"
        if cache_dir is not None
        else None
    )

    with _pts_memo_lock:
        memoised = _pts_memo.get(key)
    if memoised is not None:
        if disk_path is not None and not disk_path.is_file():
            _write_pts_cache(disk_path, memoised)
        return list(memoised)

    if disk_path is not None:
        cached = _read_pts_cache(disk_path)
        if cached is not None:
            _remember_pts(key, cached)
            return list(cached)

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    command = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,dts_time",
        "-of", "csv=p=0", str(resolved),
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if completed.returncode != 0:
        return None
    values = _packet_pts_us(completed.stdout)
    if values is None:
        return None
    _remember_pts(key, values)
    if disk_path is not None:
        _write_pts_cache(disk_path, values)
    return list(values)


def _packet_pts_us(stdout: str) -> list[int] | None:
    values: list[int] = []
    for line in stdout.splitlines():
        fields = [field.strip() for field in line.split(",")]
        # A packet without PTS is placed by its DTS; packets with neither are skipped.
        seconds: float | None = None
        for field in fields[:2]:
            if not field or field.upper() == "N/A":
                continue
            try:
                candidate = float(field)
            except ValueError:
                continue
            if math.isfinite(candidate):
                seconds = candidate
                break
        if seconds is None:
            continue
        values.append(int(round(seconds * 1_000_000.0)))
    if not values:
        return None
    values.sort()
    return values


def _remember_pts(key: tuple[str, int, int], values: list[int] | tuple[int, ...]) -> None:
    with _pts_memo_lock:
        _pts_memo.pop(key, None)
        _pts_memo[key] = tuple(values)
        while len(_pts_memo) > _PTS_MEMO_LIMIT:
            _pts_memo.pop(next(iter(_pts_memo)))


def _read_pts_cache(path: Path) -> tuple[int, ...] | None:
    try:
        with path.open("r", encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream)
            if next(reader, None) != ["pts_us"]:
                return None
            values = tuple(int(row[0]) for row in reader)
    except (OSError, ValueError, IndexError, UnicodeDecodeError, csv.Error):
        return None
    if not values or any(later < earlier for earlier, later in zip(values, values[1:])):
        return None
    return values


def _write_pts_cache(path: Path, values: list[int] | tuple[int, ...]) -> None:
    """Best-effort atomic cache write; cache I/O errors never fail a probe."""
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write("pts_us\n")
            stream.writelines(f"{value}\n" for value in values)
        os.replace(tmp_name, path)
        tmp_name = None
    except OSError:
        pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


class FrameCountPolicy(str, Enum):
    """Controls whether probing may scan the whole video to count frames.

    ``EXACT`` preserves the historical behavior and is the default for
    compatibility. ``METADATA_ONLY`` reads container metadata and returns an
    unknown frame count when the container does not provide one.
    """

    EXACT = "exact"
    METADATA_ONLY = "metadata_only"


def display_dimensions(media_info: object) -> tuple[Optional[int], Optional[int]]:
    """Return the dimensions emitted by FFmpeg with autorotation enabled.

    ``probe_media_file`` is also monkeypatched by tests and integrations with
    lightweight objects, hence this helper intentionally uses ``getattr``
    instead of requiring a concrete :class:`MediaInfo` instance.
    """
    width = getattr(media_info, "width", None)
    height = getattr(media_info, "height", None)
    try:
        width = int(width) if width is not None else None
        height = int(height) if height is not None else None
    except (TypeError, ValueError):
        return None, None
    if width is None or height is None:
        return width, height

    try:
        rotation = float(getattr(media_info, "rotation_deg", 0.0) or 0.0)
    except (TypeError, ValueError):
        rotation = 0.0
    quarter_turn = abs(rotation) % 180.0
    if abs(quarter_turn - 90.0) < 1e-3:
        return height, width
    return width, height


def probe_media_file(
    video_path: Path,
    record_info_path: Optional[Path] = None,
    *,
    frame_count_policy: FrameCountPolicy | str = FrameCountPolicy.EXACT,
) -> MediaInfo:
    """
    Probe a video file using ffprobe to extract width, height, fps, duration and codec.
    Falls back to record_info.json if ffprobe is unavailable.

    By default, missing ``nb_frames`` metadata is resolved by counting decoded
    frames, preserving the original exact-count behavior. Playback/source
    lookup callers should pass ``FrameCountPolicy.METADATA_ONLY`` so probing
    never decodes the entire video just to fill ``total_frames``.
    """
    try:
        count_policy = FrameCountPolicy(frame_count_policy)
    except ValueError as error:
        valid = ", ".join(policy.value for policy in FrameCountPolicy)
        message = (
            f"Unknown frame_count_policy {frame_count_policy!r}; "
            f"expected one of: {valid}"
        )
        raise ValueError(message) from error

    width: Optional[int] = None
    height: Optional[int] = None
    duration_s: Optional[float] = None
    fps: Optional[float] = None
    total_frames: Optional[int] = None
    frame_count_source: Optional[str] = None
    codec: Optional[str] = None
    rotation_deg: Optional[float] = None

    # 1. Primary: use ffprobe
    if video_path.exists() and shutil.which("ffprobe"):
        try:
            cmd = [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_streams",
                str(video_path),
            ]
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW
            )
            if result.returncode == 0:
                probe_data = json.loads(result.stdout)
                streams = probe_data.get("streams", [])
                for stream in streams:
                    if stream.get("codec_type") == "video":
                        width = stream.get("width")
                        height = stream.get("height")
                        codec = stream.get("codec_name")
                        # ``ffmpeg`` applies the container display matrix by
                        # default.  Capture its normalized rotation so the
                        # raw-frame consumer can use the same dimensions.
                        for side_data in stream.get("side_data_list", []):
                            side_type = "".join(
                                str(side_data.get("side_data_type", "")).casefold().split()
                            )
                            if "displaymatrix" not in side_type:
                                continue
                            try:
                                rotation_value = float(side_data.get("rotation"))
                            except (TypeError, ValueError):
                                continue
                            if rotation_value == rotation_value:  # exclude NaN
                                rotation_deg = rotation_value
                                break
                        if rotation_deg is None:
                            # Older MOV/MP4 files may expose the same
                            # orientation as a legacy ``rotate`` tag instead
                            # of a Display Matrix side-data entry.
                            try:
                                tagged_rotation = float(
                                    (stream.get("tags") or {}).get("rotate")
                                )
                            except (TypeError, ValueError):
                                tagged_rotation = None
                            if tagged_rotation is not None and tagged_rotation == tagged_rotation:
                                rotation_deg = tagged_rotation
                        if "duration" in stream:
                            try:
                                duration_s = float(stream["duration"])
                            except (ValueError, TypeError):
                                pass
                        if "nb_frames" in stream:
                            try:
                                candidate = int(stream["nb_frames"])
                                if candidate > 0:
                                    total_frames = candidate
                                    frame_count_source = "ffprobe_nb_frames"
                            except (ValueError, TypeError):
                                pass
                        # avg_frame_rate describes the observed stream cadence.
                        # r_frame_rate is only the codec/container base tick
                        # and can be 1000/1 for millisecond-stamped VFR media.
                        # Keep it as a fallback for older ffprobe output that
                        # omits avg_frame_rate.
                        for rate_key in ("avg_frame_rate", "r_frame_rate"):
                            rate = stream.get(rate_key, "")
                            if not isinstance(rate, str) or "/" not in rate:
                                continue
                            parts = rate.split("/", 1)
                            try:
                                num, den = int(parts[0]), int(parts[1])
                                candidate_fps = num / den if den > 0 else 0.0
                            except (ValueError, ZeroDivisionError):
                                continue
                            if candidate_fps > 0:
                                fps = candidate_fps
                                break
                        break
        except (subprocess.TimeoutExpired, subprocess.SubprocessError, json.JSONDecodeError, OSError):
            pass

        # Some containers do not expose ``nb_frames`` in stream metadata.
        # Preserve the historical exact scan only for callers that explicitly
        # require exact frame bounds; playback can proceed with an unknown or
        # separately marked estimate without waiting for a full-file decode.
        if total_frames is None and count_policy is FrameCountPolicy.EXACT:
            try:
                count_cmd = [
                    "ffprobe",
                    "-v", "error",
                    "-count_frames",
                    "-select_streams", "v:0",
                    "-show_entries", "stream=nb_read_frames",
                    "-of", "default=noprint_wrappers=1:nokey=1",
                    str(video_path),
                ]
                count_result = subprocess.run(
                    count_cmd,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    creationflags=_NO_WINDOW,
                )
                if count_result.returncode == 0:
                    for value in count_result.stdout.splitlines():
                        try:
                            candidate = int(value.strip())
                        except (TypeError, ValueError):
                            continue
                        if candidate > 0:
                            total_frames = candidate
                            frame_count_source = "ffprobe_count_frames"
                            break
            except (subprocess.TimeoutExpired, subprocess.SubprocessError, OSError):
                pass

    # 2. Fallback: try record_info.json for width/height (without PII)
    if (width is None or height is None) and record_info_path and record_info_path.exists():
        try:
            with open(record_info_path, "r", encoding="utf-8") as f:
                info = json.load(f)
            # scene_cam_intrinsic may carry resolution information
            scene_cam = info.get("scene_cam_intrinsic") or info.get("scene_camera")
            if isinstance(scene_cam, dict):
                if width is None:
                    width = scene_cam.get("width") or scene_cam.get("image_width")
                if height is None:
                    height = scene_cam.get("height") or scene_cam.get("image_height")
        except Exception:
            pass

    return MediaInfo(
        width=width,
        height=height,
        duration_s=duration_s,
        fps=fps,
        total_frames=total_frames,
        frame_count_source=frame_count_source,
        codec=codec,
        rotation_deg=rotation_deg,
    )
