from __future__ import annotations

import csv
import json
import logging
import math
import os
import queue
import re
import shutil
import struct
import subprocess

# Frozen windowed builds have no console; without this flag every ffmpeg /
# ffprobe child flashes (or parks) an empty console window on the user's
# desktop.  Defaults to 0 on platforms without the flag.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import threading
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from itertools import pairwise
from pathlib import Path
from time import monotonic
from typing import Optional

from hmet_analyzer.application.dto.sync_preview import (
    DecodedVideoFrame,
    SceneVideoDescriptorView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.video_decoder_port import VideoDecoderPort
from headgaze_v01.api.media import VideoFrameTimeline
from hmet_analyzer.infrastructure.observability.review_playback_perf import (
    ReviewPlaybackMetrics,
)


class VideoDecodeError(UserError):
    def __init__(
        self,
        code: str,
        message: str,
        title: str = "Video decoding failed",
        retryable: bool = True,
        technical_detail: str | None = None,
    ) -> None:
        super().__init__(
            code=code,
            title=title,
            message=message,
            retryable=retryable,
            technical_detail=technical_detail,
        )


class VideoDecodeMode(str, Enum):
    AUTO = "auto"
    SOFTWARE_ONLY = "software_only"


class VideoDecodeBackend(str, Enum):
    SOFTWARE = "software"
    CUDA = "cuda"
    D3D11VA = "d3d11va"


class VideoDecoderConfig:
    """Application-wide preference read once at the start of each decode request."""

    def __init__(self, mode: VideoDecodeMode | str = VideoDecodeMode.AUTO) -> None:
        self._lock = threading.Lock()
        self._mode = self._coerce_mode(mode)

    @staticmethod
    def _coerce_mode(mode: VideoDecodeMode | str) -> VideoDecodeMode:
        if isinstance(mode, VideoDecodeMode):
            return mode
        try:
            return VideoDecodeMode(str(getattr(mode, "value", mode)))
        except ValueError:
            return VideoDecodeMode.AUTO

    @property
    def mode(self) -> VideoDecodeMode:
        with self._lock:
            return self._mode

    def set_mode(self, mode: VideoDecodeMode | str) -> None:
        with self._lock:
            self._mode = self._coerce_mode(mode)


@dataclass(frozen=True)
class VideoDecodeRuntimeStatus:
    decoder_id: str
    decoder_label: str
    backend: str
    mode: str
    codec: str | None = None
    source_size: str | None = None
    fallback_reason: str | None = None


class VideoDecodeStatusStore:
    """Thread-safe latest decode result per independent decoder process owner."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._statuses: dict[str, VideoDecodeRuntimeStatus] = {}

    def update(
        self,
        *,
        decoder_id: str,
        decoder_label: str,
        backend: VideoDecodeBackend | str,
        mode: VideoDecodeMode | str,
        codec: str | None,
        source_width_px: int,
        source_height_px: int,
        fallback_reason: str | None = None,
    ) -> None:
        reason = _clean_diagnostic(fallback_reason, limit=240) if fallback_reason else None
        status = VideoDecodeRuntimeStatus(
            decoder_id=str(decoder_id),
            decoder_label=str(decoder_label),
            backend=str(getattr(backend, "value", backend)),
            mode=str(getattr(mode, "value", mode)),
            codec=(str(codec).lower() if codec else None),
            source_size=f"{int(source_width_px)}x{int(source_height_px)}",
            fallback_reason=reason,
        )
        with self._lock:
            self._statuses[status.decoder_id] = status

    def snapshot(self) -> tuple[VideoDecodeRuntimeStatus, ...]:
        with self._lock:
            values = tuple(self._statuses.values())
        return tuple(sorted(values, key=lambda value: value.decoder_label.lower()))


@dataclass(frozen=True)
class _FFmpegCapabilities:
    version: str
    hwaccels: frozenset[str]
    decoders: frozenset[str]
    filters: frozenset[str]
    error: str | None = None


@dataclass(frozen=True)
class _SourceInfo:
    codec: str | None = None
    pixel_format: str | None = None
    profile: str | None = None
    bit_depth: int = 8

    @property
    def download_format(self) -> str:
        pixel_format = (self.pixel_format or "").lower()
        if self.bit_depth >= 16 or "p016" in pixel_format:
            return "p016le"
        if self.bit_depth >= 10 or any(
            token in pixel_format for token in ("10le", "10be", "p010")
        ):
            return "p010le"
        return "nv12"


@dataclass(frozen=True)
class _VideoKeyframeIndex:
    """Verified presentation-order frame PTS table and closed-GOP keyframe anchors."""

    frame_pts_us: tuple[int, ...] = ()
    closed_keyframes: tuple[tuple[int, int], ...] = ()  # (frame_index, pts_us)


_KEYFRAME_INDEX_CACHE: OrderedDict[tuple[str, int, int], _VideoKeyframeIndex] = OrderedDict()
_KEYFRAME_INDEX_LOCK = threading.Lock()
_MAX_KEYFRAME_INDEX_CACHE = 32


@dataclass(frozen=True)
class _VideoFrameProbe:
    timeline: VideoFrameTimeline | None
    average_fps: float
    frame_count: int
    stream_duration_us: int


_FRAME_TIMELINE_CACHE: OrderedDict[
    tuple[str, int, int], tuple[_VideoFrameProbe, float | None]
] = OrderedDict()
_FRAME_TIMELINE_LOCK = threading.Lock()
_FRAME_TIMELINE_INFLIGHT: dict[tuple[str, int, int], threading.Event] = {}
_MAX_FRAME_TIMELINE_CACHE = 8
_FRAME_TIMELINE_PACKET_TIMEOUT_S = 12.0
_FRAME_TIMELINE_DECODED_TIMEOUT_S = 60.0
_FRAME_TIMELINE_FAILURE_CACHE_TTL_S = 10.0
_FRAME_TIMELINE_WAITER_TIMEOUT_S = (
    _FRAME_TIMELINE_PACKET_TIMEOUT_S + _FRAME_TIMELINE_DECODED_TIMEOUT_S + 5.0
)
_MP4_MOOV_MAX_BYTES = 64 * 1024 * 1024
_MP4_TOP_LEVEL_BOX_LIMIT = 256
_MP4_SIMPLE_TIMELINE_FRAME_LIMIT = 1_000_000
_MP4_SIMPLE_TIMELINE_SOURCE = "mp4_stts"
_MP4_SIMPLE_BRANDS = frozenset(
    {b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1"}
)
_MAX_FFPROBE_TIMELINE_SCAN_BYTES = 2 * 1024 * 1024

logger = logging.getLogger(__name__)


def _parse_frame_rate(value: object) -> float:
    """Parse ffprobe's decimal or rational average frame-rate field."""
    raw = str(value or "").strip()
    if not raw or raw in {"N/A", "0/0"}:
        return 0.0
    try:
        if "/" in raw:
            numerator, denominator = raw.split("/", 1)
            denominator_value = float(denominator)
            if denominator_value == 0:
                return 0.0
            rate = float(numerator) / denominator_value
        else:
            rate = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return rate if math.isfinite(rate) and rate > 0 else 0.0


def _parse_probe_time_us(value: object) -> int | None:
    """Parse an ffprobe time value without accepting N/A or non-finite values."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw or raw == "N/A":
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(seconds):
        return None
    return round(seconds * 1_000_000)


@dataclass(frozen=True)
class _IsoBmffBox:
    kind: bytes
    payload_start: int
    end: int


@dataclass(frozen=True)
class _SimpleMp4Timeline:
    probe: _VideoFrameProbe
    keyframe_index: _VideoKeyframeIndex | None


def _iter_iso_bmff_boxes(
    data: bytes, start: int, end: int
) -> tuple[_IsoBmffBox, ...] | None:
    """Parse a bounded ISO BMFF box range, rejecting malformed boundaries."""
    boxes: list[_IsoBmffBox] = []
    offset = int(start)
    bound = int(end)
    while offset < bound:
        if bound - offset < 8:
            return None
        size32 = struct.unpack_from(">I", data, offset)[0]
        kind = data[offset + 4 : offset + 8]
        header_size = 8
        if size32 == 1:
            if bound - offset < 16:
                return None
            box_size = struct.unpack_from(">Q", data, offset + 8)[0]
            header_size = 16
        elif size32 == 0:
            box_size = bound - offset
        else:
            box_size = size32
        if kind == b"uuid":
            header_size += 16
        if box_size < header_size or offset + box_size > bound:
            return None
        boxes.append(_IsoBmffBox(kind, offset + header_size, offset + box_size))
        offset += box_size
        if len(boxes) > 100_000:
            return None
    return tuple(boxes) if offset == bound else None


@dataclass(frozen=True)
class _StreamEvent:
    kind: str
    payload: bytes | str | None = None


class _BoundedStderr:
    def __init__(self, limit_bytes: int = 32 * 1024) -> None:
        self._limit_bytes = max(1024, int(limit_bytes))
        self._lock = threading.Lock()
        self._tail = bytearray()

    def append(self, value: bytes) -> None:
        with self._lock:
            self._tail.extend(value)
            if len(self._tail) > self._limit_bytes:
                del self._tail[: len(self._tail) - self._limit_bytes]

    def text(self) -> str:
        with self._lock:
            data = bytes(self._tail)
        return data.decode("utf-8", errors="replace")


class _StreamPipe:
    """Drain raw frames and stderr concurrently with bounded memory use."""

    def __init__(self, proc: subprocess.Popen, frame_bytes: int) -> None:
        self.proc = proc
        self.frame_bytes = max(1, int(frame_bytes))
        self.events: queue.Queue[_StreamEvent] = queue.Queue(maxsize=2)
        self.stop_event = threading.Event()
        self.stderr = _BoundedStderr()
        self.reader = threading.Thread(
            target=self._read_frames,
            daemon=True,
            name="ffmpeg-frame-reader",
        )
        self.stderr_reader = threading.Thread(
            target=self._read_stderr,
            daemon=True,
            name="ffmpeg-stderr-reader",
        )
        self.reader.start()
        self.stderr_reader.start()

    def _send(self, event: _StreamEvent) -> bool:
        while not self.stop_event.is_set():
            try:
                self.events.put(event, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _read_frames(self) -> None:
        try:
            stream = self.proc.stdout
            if stream is None:
                self._send(_StreamEvent("read_error", "FFmpeg stdout pipe was not created."))
                return
            while not self.stop_event.is_set():
                frame = bytearray()
                while len(frame) < self.frame_bytes and not self.stop_event.is_set():
                    chunk = stream.read(self.frame_bytes - len(frame))
                    if not chunk:
                        break
                    frame.extend(chunk)
                if not frame:
                    self._send(_StreamEvent("eof"))
                    return
                if len(frame) < self.frame_bytes:
                    self._send(_StreamEvent("truncated", str(len(frame))))
                    return
                if not self._send(_StreamEvent("frame", bytes(frame))):
                    return
        except (OSError, ValueError) as exc:
            if not self.stop_event.is_set():
                self._send(_StreamEvent("read_error", str(exc)))

    def _read_stderr(self) -> None:
        stream = self.proc.stderr
        if stream is None:
            return
        try:
            while not self.stop_event.is_set():
                chunk = stream.read(8192)
                if not chunk:
                    return
                self.stderr.append(chunk)
        except (OSError, ValueError):
            return

    def next_event(self, timeout: float | None) -> _StreamEvent | None:
        if timeout is None:
            while not self.stop_event.is_set():
                try:
                    return self.events.get(timeout=0.1)
                except queue.Empty:
                    continue
            return None
        deadline = monotonic() + max(0.0, timeout)
        while not self.stop_event.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            try:
                return self.events.get(timeout=min(0.1, remaining))
            except queue.Empty:
                continue
        return None

    def stop_and_reap(self) -> None:
        self.stop_event.set()
        FFmpegVideoDecoder._terminate_and_wait(self.proc)
        for worker in (self.reader, self.stderr_reader):
            if worker.is_alive() and worker is not threading.current_thread():
                worker.join(timeout=1.0)
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class _BackendStreamFailure(Exception):
    def __init__(self, backend: VideoDecodeBackend, reason: str, delivered_frames: int) -> None:
        super().__init__(reason)
        self.backend = backend
        self.reason = reason
        self.delivered_frames = delivered_frames


_CUDA_DECODERS_BY_CODEC = {
    "av1": "av1_cuvid",
    "h264": "h264_cuvid",
    "hevc": "hevc_cuvid",
    "mpeg1video": "mpeg1_cuvid",
    "mpeg2video": "mpeg2_cuvid",
    "mpeg4": "mpeg4_cuvid",
    "vc1": "vc1_cuvid",
    "vp8": "vp8_cuvid",
    "vp9": "vp9_cuvid",
}

_BACKEND_COOLDOWN_S = 30.0
_BACKEND_HISTORY_MAX_ENTRIES = 128
_GPU_DEVICE_ENVIRONMENT_KEYS = (
    "CUDA_VISIBLE_DEVICES",
    "CUDA_DEVICE_ORDER",
    "NVIDIA_VISIBLE_DEVICES",
    "NVIDIA_DRIVER_CAPABILITIES",
    "GPU_DEVICE_ORDINAL",
    "D3D11VA_DRIVER_NAME",
)


@dataclass
class _BackendHistoryEntry:
    preferred_backend: VideoDecodeBackend | None = None
    cooldown_until: dict[VideoDecodeBackend, float] = field(default_factory=dict)
    cooldown_reasons: dict[VideoDecodeBackend, str] = field(default_factory=dict)


class _DecodeBackendHistory:
    """Small process-local memory of working and recently failing decode backends."""

    def __init__(self, *, max_entries: int = _BACKEND_HISTORY_MAX_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[object, ...], _BackendHistoryEntry] = OrderedDict()

    def order_candidates(
        self,
        history_key: tuple[object, ...],
        candidates: list[VideoDecodeBackend],
        *,
        now: float | None = None,
    ) -> tuple[list[VideoDecodeBackend], list[str]]:
        current_time = monotonic() if now is None else float(now)
        ordered_candidates = list(candidates)
        if not ordered_candidates:
            return [], []
        with self._lock:
            entry = self._entries.get(history_key)
            if entry is None:
                return ordered_candidates, []
            self._entries.move_to_end(history_key)
            self._expire_cooldowns(entry, current_time)
            cooled = [
                backend for backend in ordered_candidates
                if backend in entry.cooldown_until
            ]
            reasons = [
                f"{backend.value} temporarily skipped after a recent no-frame startup failure: "
                f"{entry.cooldown_reasons.get(backend, 'backend cooldown is active')}"
                for backend in cooled
            ]
            available = [
                backend for backend in ordered_candidates
                if backend not in entry.cooldown_until
            ]
            # A cooldown is a preference only. If every backend is cooling down,
            # retry the original order so a transient device failure cannot disable
            # decoding for the whole process.
            selected = available or ordered_candidates
            preferred = entry.preferred_backend
            if preferred in selected:
                selected.remove(preferred)
                selected.insert(0, preferred)
            return selected, reasons

    def record_success(
        self,
        history_key: tuple[object, ...],
        backend: VideoDecodeBackend,
        *,
        now: float | None = None,
    ) -> None:
        current_time = monotonic() if now is None else float(now)
        with self._lock:
            entry = self._get_or_create(history_key)
            self._expire_cooldowns(entry, current_time)
            entry.preferred_backend = backend
            entry.cooldown_until.pop(backend, None)
            entry.cooldown_reasons.pop(backend, None)
            self._entries.move_to_end(history_key)

    def record_startup_failure(
        self,
        history_key: tuple[object, ...],
        backend: VideoDecodeBackend,
        reason: str,
        *,
        now: float | None = None,
    ) -> None:
        current_time = monotonic() if now is None else float(now)
        with self._lock:
            entry = self._get_or_create(history_key)
            self._expire_cooldowns(entry, current_time)
            entry.cooldown_until[backend] = current_time + _BACKEND_COOLDOWN_S
            entry.cooldown_reasons[backend] = _clean_diagnostic(reason, limit=240)
            if entry.preferred_backend is backend:
                entry.preferred_backend = None
            self._entries.move_to_end(history_key)

    def invalidate(self, history_key: tuple[object, ...]) -> None:
        with self._lock:
            self._entries.pop(history_key, None)

    def _get_or_create(self, history_key: tuple[object, ...]) -> _BackendHistoryEntry:
        entry = self._entries.get(history_key)
        if entry is None:
            entry = _BackendHistoryEntry()
            self._entries[history_key] = entry
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
        return entry

    @staticmethod
    def _expire_cooldowns(entry: _BackendHistoryEntry, now: float) -> None:
        expired = [
            backend for backend, deadline in entry.cooldown_until.items()
            if deadline <= now
        ]
        for backend in expired:
            entry.cooldown_until.pop(backend, None)
            entry.cooldown_reasons.pop(backend, None)
        if (
            entry.preferred_backend is VideoDecodeBackend.SOFTWARE
            and any(backend is not VideoDecodeBackend.SOFTWARE for backend in expired)
        ):
            # A software success can avoid repeated hardware startup failures while
            # they are cooling down. Once a hardware cooldown ends, return to the
            # default hardware-first order so the device gets another chance.
            entry.preferred_backend = None


_PROCESS_BACKEND_HISTORY = _DecodeBackendHistory()


class FFmpegVideoDecoder(VideoDecoderPort):
    """FFmpeg-backed decoder with hardware-first Auto mode and CPU BGRA output."""

    _HARDWARE_FIRST_FRAME_TIMEOUT_S = 6.0
    _MAX_SOFTWARE_FIRST_FRAME_TIMEOUT_S = 15.0

    def __init__(
        self,
        ffmpeg_bin: Optional[str] = None,
        *,
        ffprobe_bin: Optional[str] = None,
        config: VideoDecoderConfig | None = None,
        status_store: VideoDecodeStatusStore | None = None,
        decoder_id: str = "video",
        decoder_label: str | None = None,
        first_frame_timeout_s: float = 15.0,
    ) -> None:
        requested_ffmpeg = ffmpeg_bin or shutil.which("ffmpeg") or "ffmpeg"
        self._ffmpeg_bin = self._resolve_executable(requested_ffmpeg) or requested_ffmpeg
        self._ffprobe_bin = self._resolve_ffprobe(self._ffmpeg_bin, ffprobe_bin)
        self.config = config or VideoDecoderConfig()
        self._status_store = status_store
        self._decoder_id = str(decoder_id)
        self._decoder_label = str(decoder_label or decoder_id)
        self._first_frame_timeout_s = min(
            self._MAX_SOFTWARE_FIRST_FRAME_TIMEOUT_S,
            max(1.0, float(first_frame_timeout_s)),
        )
        self._active_process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._request_generation = 0
        self._perf = ReviewPlaybackMetrics("ffmpeg_video_decoder")

    def _attempt_timeout_s(self, backend: VideoDecodeBackend) -> float:
        timeout_cap = (
            self._MAX_SOFTWARE_FIRST_FRAME_TIMEOUT_S
            if backend is VideoDecodeBackend.SOFTWARE
            else self._HARDWARE_FIRST_FRAME_TIMEOUT_S
        )
        return min(self._first_frame_timeout_s, timeout_cap)

    def _backend_history_key(
        self,
        *,
        capabilities: _FFmpegCapabilities,
        info: _SourceInfo,
        mode: VideoDecodeMode,
        source: SceneVideoDescriptorView,
        output_size: tuple[int, int] | None,
        decode_kind: str,
    ) -> tuple[object, ...]:
        try:
            binary_stat = Path(self._ffmpeg_bin).stat()
            binary_file_identity: tuple[object, ...] = (
                int(binary_stat.st_size),
                int(binary_stat.st_mtime_ns),
            )
        except OSError:
            binary_file_identity = ()
        binary_path = str(Path(self._ffmpeg_bin))
        if os.name == "nt":
            binary_path = binary_path.casefold()
        source_width, source_height = output_size or (
            source.width_px,
            source.height_px,
        )
        codec_decoder = _CUDA_DECODERS_BY_CODEC.get(info.codec or "")
        device_environment = tuple(
            (name, os.environ.get(name, ""))
            for name in _GPU_DEVICE_ENVIRONMENT_KEYS
        )
        return (
            binary_path,
            binary_file_identity,
            capabilities.version,
            tuple(sorted(capabilities.hwaccels)),
            tuple(sorted(capabilities.decoders)),
            "hwdownload" in capabilities.filters,
            sys.platform,
            device_environment,
            (info.codec or "").lower(),
            (info.pixel_format or "").lower(),
            (info.profile or "").lower(),
            int(info.bit_depth),
            mode.value,
            str(decode_kind),
            bool(output_size),
            int(source_width),
            int(source_height),
            info.download_format,
            codec_decoder,
            self._first_frame_timeout_s,
            "autorotate=1;output=bgra",
        )

    @staticmethod
    def _select_backend_order(
        hardware_candidates: list[VideoDecodeBackend],
        *,
        mode: VideoDecodeMode,
        history_key: tuple[object, ...],
    ) -> tuple[list[VideoDecodeBackend], list[str]]:
        if mode is VideoDecodeMode.SOFTWARE_ONLY:
            return [VideoDecodeBackend.SOFTWARE], []
        candidates = [*hardware_candidates, VideoDecodeBackend.SOFTWARE]
        return _PROCESS_BACKEND_HISTORY.order_candidates(history_key, candidates)

    @staticmethod
    def _record_backend_outcome(
        history_key: tuple[object, ...],
        backend: VideoDecodeBackend,
        *,
        succeeded: bool,
        failure_reason: str | None = None,
    ) -> None:
        if succeeded:
            _PROCESS_BACKEND_HISTORY.record_success(history_key, backend)
        elif failure_reason:
            _PROCESS_BACKEND_HISTORY.record_startup_failure(
                history_key, backend, failure_reason
            )

    @staticmethod
    def _resolve_executable(candidate: str | None) -> str | None:
        if not candidate:
            return None
        path = Path(candidate).expanduser()
        if path.is_file():
            try:
                return str(path.resolve())
            except OSError:
                return str(path)
        return shutil.which(str(candidate))

    @classmethod
    def _resolve_ffprobe(cls, ffmpeg_path: str, requested: str | None) -> str:
        if requested:
            return cls._resolve_executable(requested) or requested
        ffmpeg = Path(ffmpeg_path)
        sibling_name = "ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe"
        sibling = ffmpeg.with_name(sibling_name)
        return cls._resolve_executable(str(sibling)) or shutil.which("ffprobe") or "ffprobe"

    def is_available(self) -> bool:
        return bool(self._resolve_executable(self._ffmpeg_bin)) and bool(
            self._resolve_executable(self._ffprobe_bin)
        )

    @staticmethod
    def _backend(value: VideoDecodeBackend | str | None) -> VideoDecodeBackend:
        if value is None:
            return VideoDecodeBackend.SOFTWARE
        return VideoDecodeBackend(value)

    def build_stream_command(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        output_size: tuple[int, int] | None = None,
        *,
        backend: VideoDecodeBackend | str | None = None,
        source_info: _SourceInfo | None = None,
        minimum_timestamp_us: int | None = None,
    ) -> list[str]:
        selected_backend = self._backend(backend)
        info = source_info or _SourceInfo()
        seek_time_us = max(0, int(start_time_us))
        ss_val = f"{seek_time_us / 1_000_000:.6f}"
        cmd = [
            self._ffmpeg_bin,
            "-nostdin",
            "-v", "error",
        ]
        # Autorotation stays on (FFmpeg's default) so raw BGRA dimensions match
        # the display-oriented source descriptor used by the UI. Do not pass
        # "-autorotate 1": since FFmpeg 7.0 the option takes no value, so "1"
        # is read as an output file and every decode fails with EINVAL.
        self._append_hardware_input_args(cmd, selected_backend)
        if seek_time_us > 0:
            cmd.extend(["-ss", ss_val])
        cmd.extend(["-i", source.local_video_path, "-an", "-sn", "-dn"])

        filters = self._stream_filters(
            selected_backend,
            info,
            output_size,
            minimum_timestamp_us=minimum_timestamp_us,
        )
        if filters:
            cmd.extend(["-vf", ",".join(filters)])
        # Preserve one output raster per decoded presentation frame.  The
        # rawvideo muxer has no timestamps and otherwise may CFR-duplicate or
        # drop VFR frames, breaking the frame-index/PTS correspondence.
        cmd.extend(["-vsync", "0"])
        cmd.extend(["-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"])
        return cmd

    def build_exact_frame_command(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        output_size: tuple[int, int] | None = None,
        *,
        backend: VideoDecodeBackend | str | None = None,
        source_info: _SourceInfo | None = None,
        keyframe_seek_time_us: int | None = None,
    ) -> list[str]:
        selected_backend = self._backend(backend)
        info = source_info or _SourceInfo()
        indexed_seek = frame_time_us < 0
        seek_time_us = max(0, int(frame_time_us))
        cmd = [
            self._ffmpeg_bin,
            "-nostdin",
            "-v", "error",
        ]
        self._append_hardware_input_args(cmd, selected_backend)
        if not indexed_seek:
            cmd.extend(["-ss", f"{seek_time_us / 1_000_000:.6f}"])
        elif keyframe_seek_time_us is not None and int(keyframe_seek_time_us) > 0:
            cmd.extend([
                "-noaccurate_seek",
                "-ss",
                f"{int(keyframe_seek_time_us) / 1_000_000:.6f}",
            ])
        cmd.extend(["-i", source.local_video_path])
        filters = self._exact_filters(
            selected_backend,
            info,
            output_size,
            frame_index=frame_index if indexed_seek else None,
        )
        cmd.extend(["-vsync", "0", "-frames:v", "1", "-an", "-sn", "-dn"])
        if filters:
            cmd.extend(["-vf", ",".join(filters)])
        cmd.extend(["-f", "rawvideo", "-pix_fmt", "bgra", "pipe:1"])
        return cmd

    @staticmethod
    def _append_hardware_input_args(
        command: list[str], backend: VideoDecodeBackend
    ) -> None:
        if backend is VideoDecodeBackend.CUDA:
            command.extend(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"])
        elif backend is VideoDecodeBackend.D3D11VA:
            command.extend(["-hwaccel", "d3d11va", "-hwaccel_output_format", "d3d11"])

    @staticmethod
    def _stream_filters(
        backend: VideoDecodeBackend,
        source_info: _SourceInfo,
        output_size: tuple[int, int] | None,
        *,
        minimum_timestamp_us: int | None = None,
    ) -> list[str]:
        filters: list[str] = []
        if minimum_timestamp_us is not None:
            timestamp_s = max(0, int(minimum_timestamp_us)) / 1_000_000
            filters.append(f"select=gte(t\\,{timestamp_s:.6f})")
        if backend is not VideoDecodeBackend.SOFTWARE:
            filters.extend(["hwdownload", f"format={source_info.download_format}"])
        if output_size is not None:
            width, height = output_size
            filters.append(f"scale={width}:{height}:flags=fast_bilinear")
        if backend is not VideoDecodeBackend.SOFTWARE:
            filters.append("format=bgra")
        return filters

    @staticmethod
    def _exact_filters(
        backend: VideoDecodeBackend,
        source_info: _SourceInfo,
        output_size: tuple[int, int] | None,
        *,
        frame_index: int | None,
    ) -> list[str]:
        filters: list[str] = []
        if frame_index is not None:
            filters.append(f"select=eq(n\\,{int(frame_index)})")
        if backend is not VideoDecodeBackend.SOFTWARE:
            filters.extend(["hwdownload", f"format={source_info.download_format}"])
        if output_size is not None:
            width, height = output_size
            filters.append(f"scale={width}:{height}:flags=fast_bilinear")
        if backend is not VideoDecodeBackend.SOFTWARE:
            filters.append("format=bgra")
        return filters

    @staticmethod
    def preview_size(
        source: SceneVideoDescriptorView,
        max_width_px: int = 1280,
        max_height_px: int = 720,
    ) -> tuple[int, int]:
        """Return an aspect-preserving bounded raster size for UI playback."""
        source_width = max(1, int(source.width_px))
        source_height = max(1, int(source.height_px))
        scale = min(
            1.0,
            max(2, int(max_width_px)) / source_width,
            max(2, int(max_height_px)) / source_height,
        )
        return (
            max(2, int(round(source_width * scale))),
            max(2, int(round(source_height * scale))),
        )

    def decode_stream(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
    ) -> Iterator[DecodedVideoFrame]:
        yield from self._decode_stream_impl(
            source, start_frame_index, start_time_us, generation, output_size=None
        )

    def decode_stream_preview(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
    ) -> Iterator[DecodedVideoFrame]:
        """Decode a bounded raster for responsive UI playback."""
        yield from self._decode_stream_impl(
            source,
            start_frame_index,
            start_time_us,
            generation,
            output_size=self.preview_size(source),
        )

    def _decode_stream_impl(
        self,
        source: SceneVideoDescriptorView,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
        output_size: tuple[int, int] | None,
    ) -> Iterator[DecodedVideoFrame]:
        if not self.is_available():
            raise VideoDecodeError(
                code="FFMPEG_UNAVAILABLE",
                message="FFmpeg executable is not available on the system.",
            )

        request_generation = self._begin_request()
        mode = self.config.mode
        # Timeline probing runs on the decode worker that consumes this
        # generator.  Pages call this generator off the Qt thread, so a first
        # uncached PTS scan never stalls input or painting.
        frame_timeline = self.get_frame_timeline(source)
        first_frame_started = self._perf.begin()
        info = self._probe_source(source.local_video_path)
        capabilities = self._get_capabilities()
        hardware_candidates, capability_reasons = self._hardware_candidates(
            capabilities, info, mode
        )
        history_key = self._backend_history_key(
            capabilities=capabilities,
            info=info,
            mode=mode,
            source=source,
            output_size=output_size,
            decode_kind="stream",
        )
        backend_order, history_reasons = self._select_backend_order(
            hardware_candidates,
            mode=mode,
            history_key=history_key,
        )
        failure_reasons = list(capability_reasons)
        failure_reasons.extend(history_reasons)
        width_px, height_px = output_size or (source.width_px, source.height_px)
        frame_bytes_len = max(1, int(width_px) * int(height_px) * 4)
        current_frame = int(start_frame_index)

        for backend in backend_order:
            if not self._request_is_current(request_generation):
                return
            try:
                iterator = self._decode_stream_backend(
                    source,
                    start_frame_index=current_frame,
                    start_time_us=start_time_us,
                    generation=generation,
                    output_size=output_size,
                    frame_bytes_len=frame_bytes_len,
                    backend=backend,
                    source_info=info,
                    mode=mode,
                    request_generation=request_generation,
                    previous_failures=failure_reasons,
                    first_frame_started=first_frame_started,
                    history_key=history_key,
                    frame_timeline=frame_timeline,
                )
                yield from iterator
                return
            except _BackendStreamFailure as exc:
                reason = self._failure_reason(
                    exc.reason, source.local_video_path, prefix=backend.value
                )
                if exc.delivered_frames:
                    self._update_status(
                        backend=backend,
                        mode=mode,
                        source=source,
                        info=info,
                        fallback_reason=(
                            f"Stream interrupted after {exc.delivered_frames} frames: {reason}"
                        ),
                    )
                    self._perf.increment("ffmpeg_stream_interruptions")
                    raise VideoDecodeError(
                        code="FFMPEG_STREAM_INTERRUPTED",
                        title="Video playback stopped",
                        message=(
                            f"The {backend.value} decoder stopped after "
                            f"{exc.delivered_frames} frames. {reason}"
                        ),
                        retryable=True,
                    ) from exc
                self._record_backend_outcome(
                    history_key,
                    backend,
                    succeeded=False,
                    failure_reason=reason,
                )
                failure_reasons.append(reason)
                if backend is VideoDecodeBackend.SOFTWARE:
                    self._update_status(
                        backend="unavailable",
                        mode=mode,
                        source=source,
                        info=info,
                        fallback_reason=reason,
                    )
                    raise VideoDecodeError(
                        code="FFMPEG_STREAM_DECODE_FAILED",
                        title="Could not start video playback",
                        message=reason,
                        retryable=True,
                    ) from exc
            except VideoDecodeError:
                if not self._request_is_current(request_generation):
                    return
                raise

    def _decode_stream_backend(
        self,
        source: SceneVideoDescriptorView,
        *,
        start_frame_index: int,
        start_time_us: int,
        generation: int,
        output_size: tuple[int, int] | None,
        frame_bytes_len: int,
        backend: VideoDecodeBackend,
        source_info: _SourceInfo,
        mode: VideoDecodeMode,
        request_generation: int,
        previous_failures: list[str],
        first_frame_started: float | None,
        history_key: tuple[object, ...],
        frame_timeline: VideoFrameTimeline,
    ) -> Iterator[DecodedVideoFrame]:
        command = self.build_stream_command(
            source,
            start_frame_index,
            self._stream_seek_time_us(
                frame_timeline,
                start_frame_index,
                start_time_us,
            ),
            output_size=output_size,
            backend=backend,
            source_info=source_info,
        )
        proc: subprocess.Popen | None = None
        pipe: _StreamPipe | None = None
        delivered_frames = 0
        width_px, height_px = output_size or (source.width_px, source.height_px)
        bytes_per_line = int(width_px) * 4
        current_frame = int(start_frame_index)
        try:
            self._check_request(request_generation)
            try:
                proc = subprocess.Popen(
                    command,
                    shell=False, creationflags=_NO_WINDOW,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                raise _BackendStreamFailure(backend, str(exc), delivered_frames) from exc
            self._register_process(proc, request_generation)
            pipe = _StreamPipe(proc, frame_bytes_len)
            while self._request_is_current(request_generation):
                read_started = self._perf.begin()
                timeout = self._attempt_timeout_s(backend) if delivered_frames == 0 else None
                event = pipe.next_event(timeout)
                if event is None:
                    if not self._request_is_current(request_generation):
                        return
                    if delivered_frames == 0:
                        raise _BackendStreamFailure(
                            backend,
                            "timed out after "
                            f"{self._attempt_timeout_s(backend):.0f}s waiting for the first frame",
                            delivered_frames,
                        )
                    continue
                if not self._request_is_current(request_generation):
                    return
                if event.kind == "eof":
                    try:
                        exit_code = proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        exit_code = None
                    if exit_code == 0:
                        if delivered_frames == 0:
                            pipe.stderr_reader.join(timeout=0.2)
                            raise _BackendStreamFailure(
                                backend,
                                "FFmpeg exited successfully without decoding any frames; "
                                f"{pipe.stderr.text()}",
                                delivered_frames,
                            )
                        return
                    pipe.stderr_reader.join(timeout=0.2)
                    stderr = pipe.stderr.text()
                    raise _BackendStreamFailure(
                        backend,
                        f"FFmpeg exited with code {exit_code}; {stderr}",
                        delivered_frames,
                    )
                if event.kind == "truncated":
                    raise _BackendStreamFailure(
                        backend,
                        "raw frame contained only "
                        f"{event.payload} of {frame_bytes_len} bytes; {pipe.stderr.text()}",
                        delivered_frames,
                    )
                if event.kind == "read_error":
                    raise _BackendStreamFailure(
                        backend,
                        f"could not read decoded frames: {event.payload}; {pipe.stderr.text()}",
                        delivered_frames,
                    )
                if event.kind != "frame" or not isinstance(event.payload, bytes):
                    continue

                bucket = (
                    "ffmpeg_preview_decode_ms"
                    if output_size is not None
                    else "ffmpeg_decode_ms"
                )
                self._perf.end(
                    bucket,
                    read_started,
                    details=self._telemetry_details(
                        backend, mode=mode, source=source, info=source_info,
                        output_size=output_size, fallback=bool(previous_failures),
                    ),
                )
                if delivered_frames == 0:
                    self._record_backend_outcome(
                        history_key,
                        backend,
                        succeeded=True,
                    )
                    if previous_failures:
                        fallback_reason = "; ".join(previous_failures)
                        self._perf.increment("ffmpeg_fallbacks")
                    else:
                        fallback_reason = None
                    self._update_status(
                        backend=backend,
                        mode=mode,
                        source=source,
                        info=source_info,
                        fallback_reason=fallback_reason,
                    )
                    self._perf.end(
                        "ffmpeg_first_frame_ms",
                        first_frame_started,
                        details=self._telemetry_details(
                            backend, mode=mode, source=source, info=source_info,
                            output_size=output_size, fallback=bool(previous_failures),
                            fallback_reason=fallback_reason,
                        ),
                    )

                delivered_frames += 1
                current_frame += 1
                yield DecodedVideoFrame(
                    generation=generation,
                    frame_index=current_frame - 1,
                    width_px=int(width_px),
                    height_px=int(height_px),
                    bytes_per_line=bytes_per_line,
                    bgra_bytes=event.payload,
                    source_width_px=source.width_px,
                    source_height_px=source.height_px,
                    presentation_time_us=frame_timeline.time_for_frame(current_frame - 1),
                    presentation_time_source=frame_timeline.source,
                )
        except _BackendStreamFailure:
            raise
        except VideoDecodeError:
            raise
        except Exception as exc:
            if not self._request_is_current(request_generation):
                return
            stderr = pipe.stderr.text() if pipe is not None else ""
            raise _BackendStreamFailure(
                backend,
                f"{exc}; {stderr}",
                delivered_frames,
            ) from exc
        finally:
            if pipe is not None:
                pipe.stop_and_reap()
            elif proc is not None:
                self._terminate_and_wait(proc)
            if proc is not None:
                self._release_active_process(proc)

    @staticmethod
    def _stream_seek_time_us(
        timeline: VideoFrameTimeline,
        frame_index: int,
        requested_time_us: int,
    ) -> int:
        """Back input seeking slightly away from a frame's exact PTS.

        FFmpeg may land on the following frame when ``-ss`` equals a display
        timestamp exactly, especially with nonzero stream start PTS and B
        frames.  Seeking no more than 1 ms early retains that target as the
        first decoded frame while leaving at least half the previous PTS gap.
        """
        target = max(0, int(requested_time_us))
        if target <= 0 or int(frame_index) <= 0:
            return target
        previous = timeline.time_for_frame(int(frame_index) - 1)
        current = timeline.time_for_frame(int(frame_index))
        if previous is None or current is None or current <= previous:
            return target
        guard_us = min(1_000, max(1, (current - previous) // 2))
        return max(0, target - guard_us)

    def decode_exact_frame(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame:
        return self._decode_exact_frame_impl(
            source, frame_index, frame_time_us, generation, output_size=None
        )

    def decode_exact_frame_preview(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
    ) -> DecodedVideoFrame:
        """Decode one frame using the same bounded raster as stream preview."""
        return self._decode_exact_frame_impl(
            source,
            frame_index,
            frame_time_us,
            generation,
            output_size=self.preview_size(source),
        )

    def _decode_exact_frame_impl(
        self,
        source: SceneVideoDescriptorView,
        frame_index: int,
        frame_time_us: int,
        generation: int,
        output_size: tuple[int, int] | None,
    ) -> DecodedVideoFrame:
        if not self.is_available():
            raise VideoDecodeError(
                code="FFMPEG_UNAVAILABLE",
                message="FFmpeg executable is not available.",
            )

        request_generation = self._begin_request()
        mode = self.config.mode
        first_frame_origin = int(frame_index) == 0
        decode_frame_time_us = -1 if first_frame_origin else int(frame_time_us)
        frame_timeline = (
            None if first_frame_origin else self.get_frame_timeline(source)
        )
        self._check_request(request_generation)
        presentation_time_us = (
            0 if first_frame_origin else frame_timeline.time_for_frame(frame_index)
        )
        presentation_time_source = (
            "first_frame_origin" if first_frame_origin else frame_timeline.source
        )
        decode_started = self._perf.begin()
        info = self._probe_source(source.local_video_path)
        self._check_request(request_generation)
        capabilities = self._get_capabilities()
        hardware_candidates, capability_reasons = self._hardware_candidates(
            capabilities, info, mode
        )
        history_key = self._backend_history_key(
            capabilities=capabilities,
            info=info,
            mode=mode,
            source=source,
            output_size=output_size,
            decode_kind="exact_frame",
        )
        backend_order, history_reasons = self._select_backend_order(
            hardware_candidates,
            mode=mode,
            history_key=history_key,
        )
        failure_reasons = list(capability_reasons)
        failure_reasons.extend(history_reasons)
        width_px, height_px = output_size or (source.width_px, source.height_px)
        frame_bytes_len = max(1, int(width_px) * int(height_px) * 4)

        kf_seek = (
            self._resolve_keyframe_seek(
                source.local_video_path,
                int(frame_index),
                expected_frame_count=int(getattr(source, "total_frames", 0) or 0),
            )
            if decode_frame_time_us < 0 and int(frame_index) > 0
            else None
        )

        if decode_frame_time_us < 0 and not first_frame_origin and kf_seek is None:
            try:
                media_path = Path(source.local_video_path)
                stat_size = media_path.stat().st_size
            except OSError:
                stat_size = 0
            if (
                stat_size > _MAX_FFPROBE_TIMELINE_SCAN_BYTES
                and presentation_time_us is not None
                and presentation_time_us > 0
            ):
                decode_frame_time_us = self._stream_seek_time_us(
                    frame_timeline, int(frame_index), int(presentation_time_us)
                )

        for backend in backend_order:
            if not self._request_is_current(request_generation):
                raise VideoDecodeError(
                    code="FFMPEG_DECODE_CANCELLED",
                    title="Video decode cancelled",
                    message="The frame request was cancelled.",
                    retryable=True,
                )
            if kf_seek is not None:
                kf_idx, kf_pts_us = kf_seek
                attempts: tuple[tuple[int, int | None, str, int | None], ...] = (
                    (int(frame_index) - int(kf_idx), int(kf_pts_us), "keyframe_indexed", int(kf_idx)),
                    (int(frame_index), None, "full_scan_fallback", int(kf_idx)),
                )
            elif first_frame_origin:
                attempts = ((int(frame_index), None, "first_frame_indexed", None),)
            else:
                default_strategy = (
                    "full_scan_indexed" if decode_frame_time_us < 0 else "timestamp"
                )
                attempts = ((int(frame_index), None, default_strategy, None),)

            last_backend_reason: str | None = None
            for select_frame_index, kf_seek_us, seek_strategy, keyframe_index in attempts:
                if not self._request_is_current(request_generation):
                    raise VideoDecodeError(
                        code="FFMPEG_DECODE_CANCELLED",
                        title="Video decode cancelled",
                        message="The frame request was cancelled.",
                        retryable=True,
                    )
                command = self.build_exact_frame_command(
                    source,
                    select_frame_index,
                    decode_frame_time_us,
                    output_size=output_size,
                    backend=backend,
                    source_info=info,
                    keyframe_seek_time_us=kf_seek_us,
                )
                proc: subprocess.Popen | None = None
                timeout_s = self._attempt_timeout_s(backend)
                try:
                    proc = subprocess.Popen(
                        command,
                        shell=False, creationflags=_NO_WINDOW,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    )
                    self._register_process(proc, request_generation)
                    try:
                        out, stderr_bytes = proc.communicate(timeout=timeout_s)
                    except subprocess.TimeoutExpired as exc:
                        self._terminate_and_wait(proc)
                        stderr_bytes = b""
                        if not self._request_is_current(request_generation):
                            raise VideoDecodeError(
                                code="FFMPEG_DECODE_CANCELLED",
                                message="The frame request was cancelled.",
                                retryable=True,
                            ) from exc
                        last_backend_reason = self._failure_reason(
                            f"timed out after {timeout_s:.0f}s; {self._decode_stderr(proc)}",
                            source.local_video_path,
                            prefix=backend.value,
                        )
                        continue

                    if not self._request_is_current(request_generation):
                        raise VideoDecodeError(
                            code="FFMPEG_DECODE_CANCELLED",
                            message="The frame request was cancelled.",
                            retryable=True,
                        )
                    stderr_text = stderr_bytes.decode("utf-8", errors="replace")
                    if proc.returncode != 0:
                        last_backend_reason = self._failure_reason(
                            f"FFmpeg exited with code {proc.returncode}; {stderr_text}",
                            source.local_video_path,
                            prefix=backend.value,
                        )
                        continue
                    if len(out) < frame_bytes_len:
                        last_backend_reason = self._failure_reason(
                            f"returned {len(out)} bytes, expected {frame_bytes_len}; {stderr_text}",
                            source.local_video_path,
                            prefix=backend.value,
                        )
                        continue

                    self._record_backend_outcome(
                        history_key,
                        backend,
                        succeeded=True,
                    )
                    if seek_strategy == "keyframe_indexed":
                        self._perf.increment("ffmpeg_keyframe_seeks")
                    elif seek_strategy == "full_scan_fallback":
                        self._perf.increment("ffmpeg_keyframe_fallbacks")
                    fallback_reason = "; ".join(failure_reasons) if failure_reasons else None
                    if fallback_reason:
                        self._perf.increment("ffmpeg_fallbacks")
                    details = self._telemetry_details(
                        backend,
                        mode=mode,
                        source=source,
                        info=info,
                        output_size=output_size,
                        fallback=bool(fallback_reason),
                        fallback_reason=fallback_reason,
                        seek_strategy=seek_strategy,
                        keyframe_index=keyframe_index,
                    )
                    self._perf.end("ffmpeg_exact_decode_ms", decode_started, details=details)
                    self._update_status(
                        backend=backend,
                        mode=mode,
                        source=source,
                        info=info,
                        fallback_reason=fallback_reason,
                    )
                    return DecodedVideoFrame(
                        generation=generation,
                        frame_index=frame_index,
                        width_px=int(width_px),
                        height_px=int(height_px),
                        bytes_per_line=int(width_px) * 4,
                        bgra_bytes=out[:frame_bytes_len],
                        source_width_px=source.width_px,
                        source_height_px=source.height_px,
                        presentation_time_us=presentation_time_us,
                        presentation_time_source=presentation_time_source,
                    )
                except VideoDecodeError:
                    raise
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    if not self._request_is_current(request_generation):
                        raise VideoDecodeError(
                            code="FFMPEG_DECODE_CANCELLED",
                            message="The frame request was cancelled.",
                            retryable=True,
                        ) from exc
                    stderr_text = self._decode_stderr(proc) if proc is not None else ""
                    last_backend_reason = self._failure_reason(
                        f"{exc}; {stderr_text}",
                        source.local_video_path,
                        prefix=backend.value,
                    )
                finally:
                    if proc is not None:
                        self._release_active_process(proc)
                        if proc.poll() is None:
                            self._terminate_and_wait(proc)
                        self._close_process_pipes(proc)

            if last_backend_reason is not None:
                self._record_backend_outcome(
                    history_key,
                    backend,
                    succeeded=False,
                    failure_reason=last_backend_reason,
                )
                failure_reasons.append(last_backend_reason)

        final_reason = "; ".join(failure_reasons) or "FFmpeg returned no decoded frame."
        self._update_status(
            backend="unavailable",
            mode=mode,
            source=source,
            info=info,
            fallback_reason=final_reason,
        )
        self._perf.end(
            "ffmpeg_exact_decode_ms",
            decode_started,
            details=self._telemetry_details(
                VideoDecodeBackend.SOFTWARE,
                mode=mode,
                source=source,
                info=info,
                output_size=output_size,
                fallback=True,
                fallback_reason=final_reason,
            ),
        )
        raise VideoDecodeError(
            code="FFMPEG_EXACT_DECODE_FAILED",
            title="Could not decode the requested frame",
            message=final_reason,
            retryable=True,
        )

    def _begin_request(self) -> int:
        with self._lock:
            self._request_generation += 1
            generation = self._request_generation
            previous = self._active_process
            self._active_process = None
        if previous is not None:
            self._terminate_async(previous)
        return generation

    def _request_is_current(self, request_generation: int) -> bool:
        with self._lock:
            return self._request_generation == request_generation

    def _check_request(self, request_generation: int) -> None:
        if not self._request_is_current(request_generation):
            raise VideoDecodeError(
                code="FFMPEG_DECODE_CANCELLED",
                message="The decode request was cancelled.",
                retryable=True,
            )

    def _register_process(
        self, proc: subprocess.Popen, request_generation: int
    ) -> None:
        with self._lock:
            current = self._request_generation == request_generation
            if current:
                self._active_process = proc
        if not current:
            self._terminate_and_wait(proc)
            raise VideoDecodeError(
                code="FFMPEG_DECODE_CANCELLED",
                message="The decode request was cancelled.",
                retryable=True,
            )

    def cancel(self) -> None:
        """Cancel the active request without blocking the UI caller."""
        with self._lock:
            self._request_generation += 1
            proc = self._active_process
            self._active_process = None
        if proc is not None:
            self._terminate_async(proc)

    def _release_active_process(self, proc: subprocess.Popen) -> None:
        with self._lock:
            if self._active_process is proc:
                self._active_process = None

    @staticmethod
    def _terminate_async(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            # A failed terminate may leave a live ffmpeg child behind, which
            # is otherwise unattributable once the decoder forgets it.
            logger.warning(
                "Failed to terminate ffmpeg child process (pid=%s); "
                "the reaper thread will retry",
                getattr(proc, "pid", None),
                exc_info=True,
            )
        threading.Thread(
            target=FFmpegVideoDecoder._terminate_and_wait,
            args=(proc,),
            daemon=True,
            name="ffmpeg-reaper",
        ).start()

    @staticmethod
    def _terminate_and_wait(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            # Retry of the immediate terminate; only the kill outcome below
            # decides whether a zombie can remain, so this stays silent.
            pass
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                logger.warning(
                    "Failed to kill ffmpeg child process after terminate timeout "
                    "(pid=%s); the process may remain as a zombie",
                    getattr(proc, "pid", None),
                    exc_info=True,
                )
            try:
                proc.wait(timeout=1.0)
            except Exception:
                logger.warning(
                    "ffmpeg child process (pid=%s) did not exit after kill; "
                    "it may remain as a zombie",
                    getattr(proc, "pid", None),
                    exc_info=True,
                )
        except Exception:
            pass

    @staticmethod
    def _close_process_pipes(proc: subprocess.Popen) -> None:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass

    @staticmethod
    def _decode_stderr(proc: subprocess.Popen) -> str:
        stream = proc.stderr
        if stream is None:
            return ""
        try:
            value = stream.read()
            return value.decode("utf-8", errors="replace") if value else ""
        except Exception:
            return ""

    @staticmethod
    @lru_cache(maxsize=8)
    def _get_capabilities_for_binary(
        ffmpeg_bin: str, ffprobe_bin: str
    ) -> _FFmpegCapabilities:
        try:
            version_result = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-version"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            version_text = version_result.stdout or version_result.stderr
            version = next(
                (line.strip() for line in version_text.splitlines() if line.strip()),
                "unknown",
            )
            hwaccels_result = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-hwaccels"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            decoders_result = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-decoders"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            filters_result = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-filters"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            if any(
                result.returncode != 0
                for result in (version_result, hwaccels_result, decoders_result, filters_result)
            ):
                raise RuntimeError("FFmpeg capability listing returned an error.")
            hwaccels = frozenset(
                line.strip().lower()
                for line in hwaccels_result.stdout.splitlines()
                if line.strip() and not line.lower().startswith("hardware acceleration")
            )
            decoders = frozenset(_listed_names(decoders_result.stdout, columns=6))
            filters = frozenset(_listed_names(filters_result.stdout, columns=3))
            return _FFmpegCapabilities(version, hwaccels, decoders, filters)
        except Exception as exc:
            return _FFmpegCapabilities(
                version="unknown",
                hwaccels=frozenset(),
                decoders=frozenset(),
                filters=frozenset(),
                error=_clean_diagnostic(str(exc), limit=180),
            )

    def _get_capabilities(self) -> _FFmpegCapabilities:
        return self._get_capabilities_for_binary(self._ffmpeg_bin, self._ffprobe_bin)

    @staticmethod
    @lru_cache(maxsize=256)
    def _probe_source_cached(ffprobe_bin: str, source_path: str) -> _SourceInfo:
        try:
            result = subprocess.run(
                [
                    ffprobe_bin,
                    "-v", "error",
                    "-select_streams", "v:0",
                    "-show_entries",
                    "stream=codec_name,pix_fmt,profile,bits_per_raw_sample",
                    "-of", "json",
                    source_path,
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            if result.returncode != 0:
                return _SourceInfo()
            streams = json.loads(result.stdout or "{}").get("streams") or []
            stream = streams[0] if streams else {}
            pixel_format = stream.get("pix_fmt")
            bit_depth = _pixel_format_bit_depth(pixel_format)
            try:
                probed_depth = int(stream.get("bits_per_raw_sample") or 0)
                bit_depth = max(bit_depth, probed_depth)
            except (TypeError, ValueError):
                pass
            return _SourceInfo(
                codec=(str(stream.get("codec_name") or "").lower() or None),
                pixel_format=(str(pixel_format) if pixel_format else None),
                profile=(str(stream.get("profile") or "") or None),
                bit_depth=bit_depth,
            )
        except Exception:
            return _SourceInfo()

    def _probe_source(self, source_path: str) -> _SourceInfo:
        return self._probe_source_cached(self._ffprobe_bin, str(source_path))

    def _probe_keyframe_index(self, source_path: str) -> _VideoKeyframeIndex | None:
        if not source_path:
            return None
        try:
            path = Path(source_path)
            if not path.is_file():
                return None
            stat = path.stat()
        except OSError:
            return None
        cache_key = (str(path), int(stat.st_mtime_ns), int(stat.st_size))
        with _KEYFRAME_INDEX_LOCK:
            cached = _KEYFRAME_INDEX_CACHE.get(cache_key)
            if cached is not None:
                _KEYFRAME_INDEX_CACHE.move_to_end(cache_key)
                return cached
        empty_index = _VideoKeyframeIndex(frame_pts_us=(), closed_keyframes=())
        if int(stat.st_size) > _MAX_FFPROBE_TIMELINE_SCAN_BYTES:
            with _KEYFRAME_INDEX_LOCK:
                _KEYFRAME_INDEX_CACHE[cache_key] = empty_index
                _KEYFRAME_INDEX_CACHE.move_to_end(cache_key)
                while len(_KEYFRAME_INDEX_CACHE) > _MAX_KEYFRAME_INDEX_CACHE:
                    _KEYFRAME_INDEX_CACHE.popitem(last=False)
            return empty_index
        try:
            result = subprocess.run(
                [
                    self._ffprobe_bin,
                    "-v", "error",
                    "-select_streams", "v:0",
                    "-show_entries", "packet=pts_time,dts_time,flags",
                    "-of", "csv=p=0",
                    str(path),
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
                shell=False, creationflags=_NO_WINDOW,
            )
            if result.returncode != 0:
                return None
            packets: list[tuple[int, int, bool]] = []
            for pkt_idx, raw_line in enumerate((result.stdout or "").splitlines()):
                line = raw_line.strip()
                if not line:
                    continue
                parts = [piece.strip() for piece in line.split(",")]
                if len(parts) < 2:
                    continue
                ts_str = parts[0] if parts[0] and parts[0] != "N/A" else (
                    parts[1] if len(parts) > 1 and parts[1] != "N/A" else ""
                )
                if not ts_str:
                    return None
                flags_str = parts[2] if len(parts) > 2 else (parts[1] if len(parts) == 2 else "")
                pts_us = int(round(float(ts_str) * 1_000_000))
                if pts_us < 0:
                    return None
                packets.append((pts_us, pkt_idx, "K" in flags_str))
            if not packets:
                return None
            suffix_min = [0] * len(packets)
            running_min = packets[-1][0]
            for idx in range(len(packets) - 1, -1, -1):
                if packets[idx][0] < running_min:
                    running_min = packets[idx][0]
                suffix_min[idx] = running_min
            presentation = sorted(
                (
                    (pts_us, pkt_idx, is_key and suffix_min[pkt_idx] >= pts_us)
                    for pts_us, pkt_idx, is_key in packets
                ),
                key=lambda item: (item[0], item[1]),
            )
            frame_pts_us = tuple(item[0] for item in presentation)
            closed_keyframes: list[tuple[int, int]] = []
            for frame_idx, (pts_us, _pkt_idx, is_closed) in enumerate(presentation):
                if is_closed and (frame_idx == 0 or pts_us > presentation[frame_idx - 1][0]):
                    closed_keyframes.append((frame_idx, pts_us))
            index = _VideoKeyframeIndex(
                frame_pts_us=frame_pts_us,
                closed_keyframes=tuple(closed_keyframes),
            )
        except Exception:
            with _KEYFRAME_INDEX_LOCK:
                _KEYFRAME_INDEX_CACHE[cache_key] = empty_index
                _KEYFRAME_INDEX_CACHE.move_to_end(cache_key)
                while len(_KEYFRAME_INDEX_CACHE) > _MAX_KEYFRAME_INDEX_CACHE:
                    _KEYFRAME_INDEX_CACHE.popitem(last=False)
            return None
        with _KEYFRAME_INDEX_LOCK:
            _KEYFRAME_INDEX_CACHE[cache_key] = index
            _KEYFRAME_INDEX_CACHE.move_to_end(cache_key)
            while len(_KEYFRAME_INDEX_CACHE) > _MAX_KEYFRAME_INDEX_CACHE:
                _KEYFRAME_INDEX_CACHE.popitem(last=False)
        return index

    def _resolve_keyframe_seek(
        self,
        source_path: str,
        frame_index: int,
        *,
        expected_frame_count: int = 0,
    ) -> tuple[int, int] | None:
        target = int(frame_index)
        if target <= 0:
            return None
        index = self._probe_keyframe_index(source_path)
        timeline = self._probe_frame_timeline(
            source_path,
            expected_frame_count=expected_frame_count,
        ).timeline
        if index is None or not index.closed_keyframes or timeline is None:
            return None
        if target >= timeline.frame_count:
            return None
        best: tuple[int, int] | None = None
        for _packet_sorted_index, packet_pts_us in index.closed_keyframes:
            # Packet presentation order is not frame index order when B frames
            # are present.  Match packet PTS to the ffprobe display-frame
            # table before computing the relative select(n) offset.
            normalized_pts_us = int(packet_pts_us) - int(timeline.origin_pts_us)
            kf_idx = timeline.frame_at_time(normalized_pts_us)
            if kf_idx is None:
                continue
            if kf_idx > target:
                break
            if kf_idx > 0 and normalized_pts_us > 0:
                best = (kf_idx, normalized_pts_us)
        return best

    def frame_pts_us(
        self, source: SceneVideoDescriptorView | str, frame_index: int
    ) -> int | None:
        """Return media-relative presentation time for a display frame index."""
        return self.get_frame_timeline(source).time_for_frame(frame_index)

    def get_frame_timeline(
        self, source: SceneVideoDescriptorView | str
    ) -> VideoFrameTimeline:
        """Get the cached per-media PTS timeline, with an explicit CFR fallback."""
        path = (
            source.local_video_path
            if hasattr(source, "local_video_path")
            else str(source or "")
        )
        try:
            expected_frame_count = max(
                0, int(getattr(source, "total_frames", 0) or 0)
            )
        except (TypeError, ValueError, OverflowError):
            expected_frame_count = 0
        try:
            expected_duration_us = max(
                0, int(getattr(source, "duration_us", 0) or 0)
            )
        except (TypeError, ValueError, OverflowError):
            expected_duration_us = 0
        probe = self._probe_frame_timeline(
            path,
            expected_frame_count=expected_frame_count,
            expected_duration_us=expected_duration_us,
        )
        if probe.timeline is not None:
            return probe.timeline

        frame_count = probe.frame_count
        if frame_count <= 0:
            frame_count = max(0, int(getattr(source, "total_frames", 0) or 0))
        duration_us = probe.stream_duration_us or max(
            0, int(getattr(source, "duration_us", 0) or 0)
        )
        fps = probe.average_fps
        time_source = "cfr_fallback_avg_frame_rate"
        if not (math.isfinite(fps) and 0.1 <= fps <= 480.0):
            try:
                descriptor_fps = float(getattr(source, "fps", 0.0) or 0.0)
            except (TypeError, ValueError):
                descriptor_fps = 0.0
            if math.isfinite(descriptor_fps) and 0.1 <= descriptor_fps <= 480.0:
                fps = descriptor_fps
                time_source = "cfr_fallback_source_metadata"
            elif frame_count > 0 and duration_us > 0:
                # Historical project descriptors used r_frame_rate as fps.
                # When ffprobe cannot provide frame PTS/average rate, count
                # and duration still recover a truthful average cadence.
                fps = frame_count * 1_000_000.0 / duration_us
                time_source = "cfr_fallback_count_duration"
            else:
                fps = 30.0
                time_source = "cfr_fallback_30fps_default"
        return VideoFrameTimeline.constant_rate(
            frame_count,
            fps,
            source=time_source,
            duration_us=duration_us or None,
        )

    def _probe_frame_timeline(
        self,
        source_path: str,
        *,
        expected_frame_count: int = 0,
        expected_duration_us: int = 0,
    ) -> _VideoFrameProbe:
        if not source_path:
            return _VideoFrameProbe(None, 0.0, 0, 0)
        try:
            path = Path(source_path)
            if not path.is_file():
                return _VideoFrameProbe(None, 0.0, 0, 0)
            stat = path.stat()
        except OSError:
            return _VideoFrameProbe(None, 0.0, 0, 0)
        try:
            expected_count = max(0, int(expected_frame_count or 0))
        except (TypeError, ValueError, OverflowError):
            expected_count = 0
        try:
            expected_duration = max(0, int(expected_duration_us or 0))
        except (TypeError, ValueError, OverflowError):
            expected_duration = 0
        cache_key = (
            os.path.normcase(os.path.normpath(str(path.resolve()))),
            int(stat.st_mtime_ns),
            int(stat.st_size),
        )
        wait_for: threading.Event | None = None
        with _FRAME_TIMELINE_LOCK:
            cached_entry = _FRAME_TIMELINE_CACHE.get(cache_key)
            cached = self._read_cached_frame_timeline(cache_key, cached_entry)
            if cached is not None:
                return self._check_cached_timeline_descriptor(
                    cached, expected_count, expected_duration
                )
            wait_for = _FRAME_TIMELINE_INFLIGHT.get(cache_key)
            if wait_for is None:
                wait_for = threading.Event()
                _FRAME_TIMELINE_INFLIGHT[cache_key] = wait_for
                is_probe_owner = True
            else:
                is_probe_owner = False

        if not is_probe_owner:
            # Identical page loads often request the same source at once. Let
            # one worker do the full ffprobe frame walk and share its result.
            # This wait is only reached from decoder/load worker threads.
            wait_for.wait(timeout=_FRAME_TIMELINE_WAITER_TIMEOUT_S)
            with _FRAME_TIMELINE_LOCK:
                cached_entry = _FRAME_TIMELINE_CACHE.get(cache_key)
                cached = self._read_cached_frame_timeline(cache_key, cached_entry)
                if cached is not None:
                    return self._check_cached_timeline_descriptor(
                        cached, expected_count, expected_duration
                    )
            return _VideoFrameProbe(None, 0.0, 0, 0)

        probe = _VideoFrameProbe(None, 0.0, 0, 0)
        cache_result = False
        try:
            precomputed_probe = self._probe_precomputed_pts_timeline(
                path,
                stat=stat,
                expected_frame_count=expected_count,
                expected_duration_us=expected_duration,
            )
            if precomputed_probe is not None and precomputed_probe.timeline is not None:
                self._finish_frame_timeline_probe(
                    cache_key, precomputed_probe, cache_result=True
                )
                return precomputed_probe

            mp4_timeline = self._probe_simple_mp4_sample_timeline(
                str(path),
                expected_frame_count=expected_count,
                expected_duration_us=expected_duration,
            )
            if mp4_timeline is not None:
                probe = mp4_timeline.probe
                if mp4_timeline.keyframe_index is not None:
                    with _KEYFRAME_INDEX_LOCK:
                        _KEYFRAME_INDEX_CACHE[cache_key] = mp4_timeline.keyframe_index
                        _KEYFRAME_INDEX_CACHE.move_to_end(cache_key)
                        while len(_KEYFRAME_INDEX_CACHE) > _MAX_KEYFRAME_INDEX_CACHE:
                            _KEYFRAME_INDEX_CACHE.popitem(last=False)
                self._finish_frame_timeline_probe(
                    cache_key, probe, cache_result=True
                )
                return probe

            if int(stat.st_size) > _MAX_FFPROBE_TIMELINE_SCAN_BYTES:
                probe = _VideoFrameProbe(
                    timeline=None,
                    average_fps=0.0,
                    frame_count=expected_count,
                    stream_duration_us=expected_duration,
                )
                self._finish_frame_timeline_probe(
                    cache_key, probe, cache_result=True
                )
                return probe

            packet_probe = self._probe_packet_frame_timeline(
                str(path), expected_frame_count=expected_count
            )
            if packet_probe is not None:
                probe = packet_probe
            if packet_probe is not None and packet_probe.timeline is not None:
                self._finish_frame_timeline_probe(
                    cache_key, packet_probe, cache_result=True
                )
                return packet_probe
            result = subprocess.run(
                [
                    self._ffprobe_bin,
                    "-v", "error",
                    "-select_streams", "v:0",
                    "-show_streams",
                    "-show_frames",
                    "-show_entries",
                    (
                        "stream=codec_type,avg_frame_rate,nb_frames,duration,start_time:"
                        "frame=best_effort_timestamp_time,pts_time,pkt_duration_time"
                    ),
                    "-of", "json",
                    str(path),
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_FRAME_TIMELINE_DECODED_TIMEOUT_S,
                shell=False,
                creationflags=_NO_WINDOW,
            )
            if result.returncode == 0:
                data = json.loads(result.stdout or "{}")
                stream = next(
                    (
                        value
                        for value in data.get("streams", ())
                        if str(value.get("codec_type") or "") == "video"
                    ),
                    {},
                )
                avg_fps = _parse_frame_rate(stream.get("avg_frame_rate"))
                try:
                    stream_duration_us = max(
                        0, int(round(float(stream.get("duration") or 0.0) * 1_000_000))
                    )
                except (TypeError, ValueError, OverflowError):
                    stream_duration_us = 0
                frames = tuple(data.get("frames", ()) or ())
                frame_count = len(frames)
                if frame_count <= 0:
                    try:
                        frame_count = max(0, int(stream.get("nb_frames") or 0))
                    except (TypeError, ValueError, OverflowError):
                        frame_count = 0

                times: list[int] = []
                durations: list[int | None] = []
                all_times_available = bool(frames)
                for frame in frames:
                    raw_pts = frame.get("best_effort_timestamp_time")
                    if raw_pts in (None, "N/A", ""):
                        raw_pts = frame.get("pts_time")
                    try:
                        pts_us = int(round(float(raw_pts) * 1_000_000))
                    except (TypeError, ValueError, OverflowError):
                        all_times_available = False
                        break
                    raw_duration = frame.get("pkt_duration_time")
                    try:
                        frame_duration_us = int(round(float(raw_duration) * 1_000_000))
                    except (TypeError, ValueError, OverflowError):
                        frame_duration_us = 0
                    times.append(pts_us)
                    durations.append(frame_duration_us or None)
                timeline = (
                    VideoFrameTimeline.from_presentation_timestamps(
                        times,
                        durations,
                        source="ffprobe_best_effort_pts",
                    )
                    if all_times_available
                    else None
                )
                if timeline is not None:
                    frame_count = timeline.frame_count
                probe = _VideoFrameProbe(
                    timeline=timeline,
                    average_fps=avg_fps,
                    frame_count=frame_count,
                    stream_duration_us=stream_duration_us,
                )
                cache_result = True
        except Exception as error:
            # A fresh runtime probe may fail for unavailable ffprobe output,
            # permissions, or damaged media. Callers retain an explicit CFR
            # fallback and can still display the video when FFmpeg decodes it.
            logger.warning(
                "video_frame_timeline_probe_failed media=%s error=%s",
                Path(source_path).name,
                error,
            )

        self._finish_frame_timeline_probe(
            cache_key, probe, cache_result=cache_result
        )
        return probe

    def _probe_precomputed_pts_timeline(
        self,
        path: Path,
        *,
        stat: os.stat_result,
        expected_frame_count: int,
        expected_duration_us: int,
    ) -> _VideoFrameProbe | None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path

        cache_name = f"{resolved.stem}.{int(stat.st_size)}.{int(stat.st_mtime_ns)}.pts_us.csv"
        candidates: list[Path] = []
        for parent in (
            path.parent,
            path.parent.parent,
            resolved.parent,
            resolved.parent.parent,
        ):
            pts_csv = parent / "action_pts_frame_map.csv"
            if pts_csv not in candidates:
                candidates.append(pts_csv)
            media_cache = parent / "derived" / "media_cache" / cache_name
            if media_cache not in candidates:
                candidates.append(media_cache)

        for workspace_candidate in (
            resolved.parent.parent,
            resolved.parent.parent.parent,
        ):
            projects_dir = workspace_candidate / "projects"
            if projects_dir.is_dir():
                try:
                    for match in projects_dir.glob(f"*/recordings/*/derived/media_cache/{cache_name}"):
                        if match not in candidates:
                            candidates.append(match)
                        break
                    for match in projects_dir.glob("*/recordings/*/derived/analysis_sources/*/action_pts_frame_map.csv"):
                        if match not in candidates:
                            candidates.append(match)
                except OSError:
                    pass

        for candidate in candidates:
            try:
                if not candidate.is_file():
                    continue
                if candidate.name == "action_pts_frame_map.csv":
                    manifest_path = candidate.parent / "manifest.json"
                    if manifest_path.is_file():
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        video_meta = manifest.get("video") if isinstance(manifest, dict) else None
                        if isinstance(video_meta, dict):
                            m_frames = int(video_meta.get("total_frames") or 0)
                            if expected_frame_count > 0 and m_frames > 0 and m_frames != expected_frame_count:
                                continue
                            m_name = str(video_meta.get("file_name") or "").strip()
                            if m_name and m_name.casefold() != resolved.name.casefold() and m_name.casefold() != path.name.casefold():
                                continue
                times: list[int] = []
                with candidate.open("r", encoding="utf-8", newline="") as handle:
                    reader = csv.DictReader(handle)
                    for row in reader:
                        raw_pts = (
                            row.get("pts_us")
                            or row.get("frame_time_us")
                            or row.get("timestamp_us")
                            or row.get("time_us")
                        )
                        if raw_pts in (None, ""):
                            times = []
                            break
                        times.append(int(float(raw_pts)))
                if not times:
                    continue
                if expected_frame_count > 0 and len(times) != expected_frame_count:
                    continue
                timeline = VideoFrameTimeline.from_presentation_timestamps(
                    times,
                    source="precomputed_pts_cache",
                )
                if timeline is None:
                    continue
                duration_us = timeline.duration_us or expected_duration_us
                avg_fps = (
                    (timeline.frame_count * 1_000_000.0 / duration_us)
                    if duration_us > 0
                    else 0.0
                )
                return _VideoFrameProbe(
                    timeline=timeline,
                    average_fps=avg_fps,
                    frame_count=timeline.frame_count,
                    stream_duration_us=duration_us,
                )
            except Exception:
                continue
        return None

    def _probe_simple_mp4_sample_timeline(
        self,
        source_path: str,
        *,
        expected_frame_count: int,
        expected_duration_us: int,
    ) -> _SimpleMp4Timeline | None:
        """Read exact PTS from simple MP4 sample tables without touching mdat.

        This deliberately accepts only one ``avc1`` video track with no edit
        list, composition-offset table, or fragmentation. In that layout the
        cumulative ``stts`` decode times are presentation times; all counts and
        durations must agree with both the sample table and source descriptor.
        Every other MP4 continues through the packet/frame probe paths.
        """
        path = Path(source_path)
        if path.suffix.lower() != ".mp4":
            return None
        try:
            file_size = path.stat().st_size
            if file_size < 16:
                return None
            moov_payload: bytes | None = None
            ftyp_seen = False
            mdat_count = 0
            offset = 0
            with path.open("rb") as stream:
                for _box_index in range(_MP4_TOP_LEVEL_BOX_LIMIT):
                    if offset >= file_size:
                        break
                    if file_size - offset < 8:
                        return None
                    stream.seek(offset)
                    header = stream.read(8)
                    if len(header) != 8:
                        return None
                    size32, kind = struct.unpack(">I4s", header)
                    header_size = 8
                    if size32 == 1:
                        extended_size = stream.read(8)
                        if len(extended_size) != 8:
                            return None
                        box_size = struct.unpack(">Q", extended_size)[0]
                        header_size = 16
                    elif size32 == 0:
                        box_size = file_size - offset
                    else:
                        box_size = size32
                    if kind == b"uuid":
                        header_size += 16
                    if (
                        box_size < header_size
                        or offset + box_size > file_size
                    ):
                        return None
                    payload_size = box_size - header_size
                    payload_offset = offset + header_size
                    if kind == b"ftyp":
                        if ftyp_seen:
                            return None
                        if payload_size < 16 or payload_size > 1024 * 1024:
                            return None
                        stream.seek(payload_offset)
                        ftyp = stream.read(payload_size)
                        if len(ftyp) != payload_size or (len(ftyp) - 8) % 4:
                            return None
                        brands = {ftyp[:4]}
                        brands.update(
                            ftyp[index : index + 4]
                            for index in range(8, len(ftyp), 4)
                        )
                        if not brands.intersection(_MP4_SIMPLE_BRANDS):
                            return None
                        ftyp_seen = True
                    elif kind == b"mdat":
                        mdat_count += 1
                    elif kind in {b"moof", b"mfra"}:
                        return None
                    elif kind == b"moov":
                        if (
                            not ftyp_seen
                            or moov_payload is not None
                            or payload_size > _MP4_MOOV_MAX_BYTES
                        ):
                            return None
                        stream.seek(payload_offset)
                        moov_payload = stream.read(payload_size)
                        if len(moov_payload) != payload_size:
                            return None
                    offset += box_size
                else:
                    return None
            if moov_payload is None or mdat_count != 1:
                return None

            moov_boxes = _iter_iso_bmff_boxes(
                moov_payload, 0, len(moov_payload)
            )
            if moov_boxes is None or any(
                box.kind == b"mvex" for box in moov_boxes
            ):
                return None
            video_tracks: list[tuple[bytes, tuple[_IsoBmffBox, ...]]] = []
            for trak in (box for box in moov_boxes if box.kind == b"trak"):
                trak_boxes = _iter_iso_bmff_boxes(
                    moov_payload, trak.payload_start, trak.end
                )
                if trak_boxes is None or any(
                    box.kind == b"edts" for box in trak_boxes
                ):
                    return None
                mdia_boxes = tuple(box for box in trak_boxes if box.kind == b"mdia")
                if len(mdia_boxes) != 1:
                    return None
                mdia = mdia_boxes[0]
                children = _iter_iso_bmff_boxes(
                    moov_payload, mdia.payload_start, mdia.end
                )
                if children is None:
                    return None
                hdlr_boxes = tuple(box for box in children if box.kind == b"hdlr")
                if len(hdlr_boxes) != 1:
                    return None
                hdlr = hdlr_boxes[0]
                if hdlr.end - hdlr.payload_start < 12:
                    return None
                if moov_payload[hdlr.payload_start : hdlr.payload_start + 4] != b"\0\0\0\0":
                    return None
                handler = moov_payload[
                    hdlr.payload_start + 8 : hdlr.payload_start + 12
                ]
                if handler == b"vide":
                    video_tracks.append((moov_payload, children))
            if len(video_tracks) != 1:
                return None

            _payload, mdia_children = video_tracks[0]
            mdhd_boxes = tuple(box for box in mdia_children if box.kind == b"mdhd")
            minf_boxes = tuple(box for box in mdia_children if box.kind == b"minf")
            if len(mdhd_boxes) != 1 or len(minf_boxes) != 1:
                return None
            mdhd = mdhd_boxes[0]
            mdhd_size = mdhd.end - mdhd.payload_start
            version_flags = moov_payload[mdhd.payload_start : mdhd.payload_start + 4]
            if len(version_flags) != 4 or version_flags[1:] != b"\0\0\0":
                return None
            version = version_flags[0]
            if version == 0 and mdhd_size >= 24:
                timescale = struct.unpack_from(">I", moov_payload, mdhd.payload_start + 12)[0]
                media_duration_ticks = struct.unpack_from(">I", moov_payload, mdhd.payload_start + 16)[0]
            elif version == 1 and mdhd_size >= 36:
                timescale = struct.unpack_from(">I", moov_payload, mdhd.payload_start + 20)[0]
                media_duration_ticks = struct.unpack_from(">Q", moov_payload, mdhd.payload_start + 24)[0]
            else:
                return None
            if timescale <= 0 or media_duration_ticks == 0 or media_duration_ticks in {0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF}:
                return None

            minf = minf_boxes[0]
            minf_children = _iter_iso_bmff_boxes(
                moov_payload, minf.payload_start, minf.end
            )
            if minf_children is None:
                return None
            stbl_boxes = tuple(box for box in minf_children if box.kind == b"stbl")
            if len(stbl_boxes) != 1:
                return None
            stbl = stbl_boxes[0]
            stbl_children = _iter_iso_bmff_boxes(
                moov_payload, stbl.payload_start, stbl.end
            )
            if stbl_children is None or any(
                box.kind == b"ctts" for box in stbl_children
            ):
                return None
            stsd_boxes = tuple(box for box in stbl_children if box.kind == b"stsd")
            stts_boxes = tuple(box for box in stbl_children if box.kind == b"stts")
            stsz_boxes = tuple(box for box in stbl_children if box.kind == b"stsz")
            stss_boxes = tuple(box for box in stbl_children if box.kind == b"stss")
            if (
                len(stsd_boxes) != 1
                or len(stts_boxes) != 1
                or len(stsz_boxes) != 1
                or len(stss_boxes) > 1
            ):
                return None

            stsd = stsd_boxes[0]
            if stsd.end - stsd.payload_start < 16:
                return None
            stsd_flags = moov_payload[stsd.payload_start : stsd.payload_start + 4]
            description_count = struct.unpack_from(">I", moov_payload, stsd.payload_start + 4)[0]
            sample_entries = _iter_iso_bmff_boxes(
                moov_payload, stsd.payload_start + 8, stsd.end
            )
            if (
                stsd_flags != b"\0\0\0\0"
                or description_count != 1
                or sample_entries is None
                or len(sample_entries) != 1
                or sample_entries[0].kind != b"avc1"
                or sample_entries[0].end - sample_entries[0].payload_start < 78
            ):
                return None

            stts = stts_boxes[0]
            if stts.end - stts.payload_start < 8:
                return None
            stts_flags = moov_payload[stts.payload_start : stts.payload_start + 4]
            entry_count = struct.unpack_from(">I", moov_payload, stts.payload_start + 4)[0]
            if (
                stts_flags != b"\0\0\0\0"
                or entry_count <= 0
                or entry_count > _MP4_SIMPLE_TIMELINE_FRAME_LIMIT
                or stts.end - stts.payload_start != 8 + entry_count * 8
            ):
                return None
            timing_runs: list[tuple[int, int]] = []
            sample_count = 0
            total_duration_ticks = 0
            max_delta_ticks = 0
            for entry in range(entry_count):
                run_count, delta_ticks = struct.unpack_from(
                    ">II", moov_payload, stts.payload_start + 8 + entry * 8
                )
                if run_count <= 0 or delta_ticks <= 0:
                    return None
                sample_count += run_count
                total_duration_ticks += run_count * delta_ticks
                max_delta_ticks = max(max_delta_ticks, delta_ticks)
                if sample_count > _MP4_SIMPLE_TIMELINE_FRAME_LIMIT:
                    return None
                timing_runs.append((run_count, delta_ticks))

            stsz = stsz_boxes[0]
            if stsz.end - stsz.payload_start < 12:
                return None
            stsz_flags = moov_payload[stsz.payload_start : stsz.payload_start + 4]
            sample_size, stsz_sample_count = struct.unpack_from(
                ">II", moov_payload, stsz.payload_start + 4
            )
            stsz_size = stsz.end - stsz.payload_start
            if stsz_flags != b"\0\0\0\0" or stsz_sample_count != sample_count:
                return None
            if sample_size == 0:
                if (
                    stsz_sample_count > _MP4_SIMPLE_TIMELINE_FRAME_LIMIT
                    or stsz_size != 12 + stsz_sample_count * 4
                ):
                    return None
                if any(
                    struct.unpack_from(">I", moov_payload, stsz.payload_start + 12 + index * 4)[0] <= 0
                    for index in range(stsz_sample_count)
                ):
                    return None
            elif stsz_size != 12:
                return None
            if expected_frame_count > 0 and sample_count != expected_frame_count:
                return None

            if abs(total_duration_ticks - media_duration_ticks) > max(2, timescale // 1_000_000):
                return None
            max_delta_us = max(1, round(max_delta_ticks * 1_000_000 / timescale))
            media_duration_us = round(media_duration_ticks * 1_000_000 / timescale)
            if expected_duration_us > 0 and abs(media_duration_us - expected_duration_us) > max(
                100_000, max_delta_us * 4
            ):
                return None

            sample_times_us: list[int] = []
            sample_durations_us: list[int] = []
            current_ticks = 0
            for run_count, delta_ticks in timing_runs:
                delta_us = round(delta_ticks * 1_000_000 / timescale)
                for _sample_index in range(run_count):
                    sample_times_us.append(
                        round(current_ticks * 1_000_000 / timescale)
                    )
                    sample_durations_us.append(max(1, delta_us))
                    current_ticks += delta_ticks
            if (
                len(sample_times_us) != sample_count
                or any(
                    later <= earlier
                    for earlier, later in pairwise(sample_times_us)
                )
            ):
                return None
            frame_times_us = tuple(sample_times_us)
            frame_durations_us = tuple(sample_durations_us)
            if not frame_times_us or len(frame_times_us) != sample_count:
                return None
            timeline = VideoFrameTimeline(
                frame_times_us=frame_times_us,
                frame_durations_us=frame_durations_us,
                duration_us=max(1, frame_times_us[-1] + frame_durations_us[-1]),
                source=_MP4_SIMPLE_TIMELINE_SOURCE,
                origin_pts_us=0,
            )

            keyframe_index: _VideoKeyframeIndex | None = None
            if stss_boxes:
                stss = stss_boxes[0]
                stss_flags = moov_payload[stss.payload_start : stss.payload_start + 4]
                if stss.end - stss.payload_start < 8 or stss_flags != b"\0\0\0\0":
                    return None
                sync_count = struct.unpack_from(">I", moov_payload, stss.payload_start + 4)[0]
                if (
                    sync_count <= 0
                    or sync_count > sample_count
                    or stss.end - stss.payload_start != 8 + sync_count * 4
                ):
                    return None
                closed_keyframes: list[tuple[int, int]] = []
                previous_sample = 0
                for index in range(sync_count):
                    sample_number = struct.unpack_from(
                        ">I", moov_payload, stss.payload_start + 8 + index * 4
                    )[0]
                    if (
                        sample_number <= previous_sample
                        or sample_number > sample_count
                    ):
                        return None
                    frame_index = sample_number - 1
                    if sync_count <= 100_000:
                        closed_keyframes.append(
                            (frame_index, frame_times_us[frame_index])
                        )
                    previous_sample = sample_number
                if sync_count <= 100_000:
                    keyframe_index = _VideoKeyframeIndex(
                        frame_pts_us=timeline.frame_times_us,
                        closed_keyframes=tuple(closed_keyframes),
                    )
            average_fps = (
                sample_count * 1_000_000 / timeline.duration_us
                if timeline.duration_us > 0
                else 0.0
            )
            return _SimpleMp4Timeline(
                _VideoFrameProbe(
                    timeline,
                    average_fps,
                    sample_count,
                    media_duration_us,
                ),
                keyframe_index,
            )
        except (OSError, OverflowError, struct.error, ValueError):
            return None

    def _probe_packet_frame_timeline(
        self,
        source_path: str,
        *,
        expected_frame_count: int,
    ) -> _VideoFrameProbe | None:
        """Read packet PTS only when MP4 packet/frame identity is verified.

        For MP4-family H.264 and HEVC streams, packet PTS can avoid decoding all
        frames. The shortcut is accepted only when packet, stream, and known
        descriptor counts agree and every packet has a finite, unique PTS with
        no discard/corruption flag. Ambiguous media falls through to the
        decoded-frame probe below.
        """
        try:
            result = subprocess.run(
                [
                    self._ffprobe_bin,
                    "-v", "error",
                    "-select_streams", "v:0",
                    "-show_streams",
                    "-show_format",
                    "-show_packets",
                    "-show_entries",
                    (
                        "stream=codec_type,codec_name,avg_frame_rate,nb_frames,duration,start_time,disposition:"
                        "format=format_name:packet=pts_time,duration_time,flags"
                    ),
                    "-of", "json",
                    source_path,
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_FRAME_TIMELINE_PACKET_TIMEOUT_S,
                shell=False,
                creationflags=_NO_WINDOW,
            )
            if result.returncode != 0:
                return None

            data = json.loads(result.stdout or "{}")
            streams = tuple(data.get("streams", ()) or ())
            stream = streams[0] if len(streams) == 1 else {}
            avg_fps = _parse_frame_rate(stream.get("avg_frame_rate"))
            stream_duration_us = _parse_probe_time_us(stream.get("duration")) or 0
            packets = tuple(data.get("packets", ()) or ())
            packet_count = len(packets)
            try:
                reported_count = int(stream.get("nb_frames") or 0)
            except (TypeError, ValueError, OverflowError):
                reported_count = 0
            reported_count = max(0, reported_count)
            probe = _VideoFrameProbe(
                None,
                avg_fps,
                reported_count or packet_count,
                stream_duration_us,
            )

            format_info = data.get("format") or {}
            format_names = {
                part.strip().lower()
                for part in str(format_info.get("format_name") or "").split(",")
                if part.strip()
            }
            mp4_family = bool(
                format_names.intersection(
                    {"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}
                )
            )
            codec = str(stream.get("codec_name") or "").strip().lower()
            disposition = stream.get("disposition") or {}
            try:
                attached_picture = int(disposition.get("attached_pic") or 0) != 0
            except (TypeError, ValueError, OverflowError):
                attached_picture = True
            counts_match = (
                reported_count > 0
                and packet_count == reported_count
                and (
                    expected_frame_count <= 0
                    or packet_count == expected_frame_count
                )
            )
            if (
                len(streams) != 1
                or str(stream.get("codec_type") or "") != "video"
                or codec not in {"h264", "hevc"}
                or not mp4_family
                or attached_picture
                or not counts_match
            ):
                return probe

            timed_packets: list[tuple[int, int | None]] = []
            for packet in packets:
                raw_flags = packet.get("flags")
                flags = str(raw_flags or "").upper()
                if not flags or "D" in flags or "C" in flags:
                    return probe
                pts_us = _parse_probe_time_us(packet.get("pts_time"))
                if pts_us is None:
                    return probe
                duration_us = _parse_probe_time_us(packet.get("duration_time"))
                if duration_us is not None and duration_us < 0:
                    return probe
                timed_packets.append(
                    (pts_us, duration_us if duration_us and duration_us > 0 else None)
                )

            display_packets = sorted(timed_packets, key=lambda item: item[0])
            display_times = [item[0] for item in display_packets]
            if (
                len(display_times) != reported_count
                or len(set(display_times)) != len(display_times)
                or any(later <= earlier for earlier, later in pairwise(display_times))
            ):
                return probe

            timeline = VideoFrameTimeline.from_presentation_timestamps(
                display_times,
                [duration for _pts, duration in display_packets],
                source="ffprobe_packet_pts",
            )
            if timeline is None or timeline.frame_count != reported_count:
                return probe
            return _VideoFrameProbe(
                timeline,
                avg_fps,
                timeline.frame_count,
                stream_duration_us,
            )
        except (
            OSError,
            subprocess.SubprocessError,
            json.JSONDecodeError,
            AttributeError,
            TypeError,
            ValueError,
            OverflowError,
        ) as error:
            # Packet scan failures remain retryable; the owner still tries the
            # established decoded-frame probe for this load.
            logger.debug(
                "video_packet_timeline_probe_fallback media=%s error=%s",
                Path(source_path).name,
                error,
            )
            return None

    @staticmethod
    def _check_cached_timeline_descriptor(
        probe: _VideoFrameProbe,
        expected_frame_count: int,
        expected_duration_us: int,
    ) -> _VideoFrameProbe:
        timeline = probe.timeline
        if (
            expected_frame_count > 0
            and timeline is not None
            and timeline.source in {"ffprobe_packet_pts", _MP4_SIMPLE_TIMELINE_SOURCE}
            and timeline.frame_count != expected_frame_count
        ):
            return _VideoFrameProbe(
                None,
                probe.average_fps,
                probe.frame_count,
                probe.stream_duration_us,
            )
        if (
            timeline is not None
            and timeline.source == _MP4_SIMPLE_TIMELINE_SOURCE
            and expected_duration_us > 0
            and probe.stream_duration_us > 0
        ):
            average_frame_duration_us = (
                round(1_000_000 / probe.average_fps)
                if probe.average_fps > 0
                else 0
            )
            tolerance_us = max(100_000, average_frame_duration_us * 4)
            if abs(probe.stream_duration_us - expected_duration_us) > tolerance_us:
                return _VideoFrameProbe(
                    None,
                    probe.average_fps,
                    probe.frame_count,
                    probe.stream_duration_us,
                )
        return probe

    @staticmethod
    def _finish_frame_timeline_probe(
        cache_key: tuple[str, int, int],
        probe: _VideoFrameProbe,
        *,
        cache_result: bool,
    ) -> None:
        with _FRAME_TIMELINE_LOCK:
            expires_at = (
                None
                if cache_result
                else monotonic() + _FRAME_TIMELINE_FAILURE_CACHE_TTL_S
            )
            _FRAME_TIMELINE_CACHE[cache_key] = (probe, expires_at)
            _FRAME_TIMELINE_CACHE.move_to_end(cache_key)
            while len(_FRAME_TIMELINE_CACHE) > _MAX_FRAME_TIMELINE_CACHE:
                _FRAME_TIMELINE_CACHE.popitem(last=False)
            event = _FRAME_TIMELINE_INFLIGHT.pop(cache_key, None)
            if event is not None:
                event.set()

    @staticmethod
    def _read_cached_frame_timeline(
        cache_key: tuple[str, int, int],
        entry: tuple[_VideoFrameProbe, float | None] | None,
    ) -> _VideoFrameProbe | None:
        if entry is None:
            return None
        probe, expires_at = entry
        if expires_at is not None and expires_at <= monotonic():
            _FRAME_TIMELINE_CACHE.pop(cache_key, None)
            return None
        _FRAME_TIMELINE_CACHE.move_to_end(cache_key)
        return probe

    @staticmethod
    def _hardware_candidates(
        capabilities: _FFmpegCapabilities,
        info: _SourceInfo,
        mode: VideoDecodeMode,
    ) -> tuple[list[VideoDecodeBackend], list[str]]:
        if mode is VideoDecodeMode.SOFTWARE_ONLY:
            return [], []
        reasons: list[str] = []
        if capabilities.error:
            return [], [f"FFmpeg capability check failed: {capabilities.error}"]
        if "hwdownload" not in capabilities.filters:
            return [], ["FFmpeg build has no hwdownload filter; using software decoding"]

        candidates: list[VideoDecodeBackend] = []
        if "cuda" in capabilities.hwaccels:
            cuda_decoder = _CUDA_DECODERS_BY_CODEC.get(info.codec or "")
            if cuda_decoder and cuda_decoder not in capabilities.decoders:
                reasons.append(f"CUDA/NVDEC has no {cuda_decoder} decoder in this FFmpeg build")
            else:
                candidates.append(VideoDecodeBackend.CUDA)
        else:
            reasons.append("FFmpeg build does not advertise CUDA/NVDEC")

        if "d3d11va" in capabilities.hwaccels:
            candidates.append(VideoDecodeBackend.D3D11VA)
        else:
            reasons.append("FFmpeg build does not advertise D3D11VA")
        if candidates:
            return candidates, []
        return [], ["; ".join(reasons) or "No usable FFmpeg hardware decoder was found"]

    def _update_status(
        self,
        *,
        backend: VideoDecodeBackend | str,
        mode: VideoDecodeMode,
        source: SceneVideoDescriptorView,
        info: _SourceInfo,
        fallback_reason: str | None,
    ) -> None:
        if self._status_store is None:
            return
        self._status_store.update(
            decoder_id=self._decoder_id,
            decoder_label=self._decoder_label,
            backend=backend,
            mode=mode,
            codec=info.codec,
            source_width_px=source.width_px,
            source_height_px=source.height_px,
            fallback_reason=fallback_reason,
        )

    @staticmethod
    def _telemetry_details(
        backend: VideoDecodeBackend,
        *,
        mode: VideoDecodeMode,
        source: SceneVideoDescriptorView,
        info: _SourceInfo,
        output_size: tuple[int, int] | None,
        fallback: bool,
        fallback_reason: str | None = None,
        seek_strategy: str | None = None,
        keyframe_index: int | None = None,
    ) -> dict[str, object]:
        details: dict[str, object] = {
            "actual_backend": backend.value,
            "decode_mode": mode.value,
            "fallback": fallback,
            "fallback_reason": fallback_reason or "",
            "codec": info.codec or "unknown",
            "source_size": f"{int(source.width_px)}x{int(source.height_px)}",
            "preview": output_size is not None,
        }
        if seek_strategy is not None:
            details["seek_strategy"] = seek_strategy
        if keyframe_index is not None:
            details["keyframe_index"] = int(keyframe_index)
        return details

    @staticmethod
    def _failure_reason(error: str, source_path: str, *, prefix: str) -> str:
        message = str(error or "decoder could not produce a frame")
        if source_path:
            message = message.replace(source_path, "video source")
        return _clean_diagnostic(f"{prefix}: {message}", limit=240)


def _listed_names(output: str, *, columns: int) -> set[str]:
    names: set[str] = set()
    for line in (output or "").splitlines():
        pieces = line.split()
        if len(pieces) > 1 and len(pieces[0]) == columns:
            if all(character in "VASD.TFSC." for character in pieces[0]):
                names.add(pieces[1].lower())
    return names


def _pixel_format_bit_depth(pixel_format: object) -> int:
    value = str(pixel_format or "").lower()
    match = re.search(r"(?:^|[^0-9])(10|12|14|16)(?:le|be|$)", value)
    if match:
        return int(match.group(1))
    if "p010" in value:
        return 10
    if "p016" in value:
        return 16
    return 8


def _clean_diagnostic(value: object, *, limit: int) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split())
    return text[: max(1, int(limit))]
