"""Source-relative frame/time boundary resolution for Epoch V2."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from headgaze_v01.application.epoch_models import EpochTimeQuality
from headgaze_v01.conversion.frame_mapper import FrameTimeline, build_frame_timeline


@dataclass(frozen=True)
class EpochTimeBoundaryResolution:
    start_time_us: int | None
    end_time_exclusive_us: int | None
    quality: EpochTimeQuality


class EpochTimeBoundaryResolver:
    """Resolve boundaries without decoding frames on the UI thread.

    The recording's existing ``video_timestamp.csv`` is the authoritative
    index when it is available.  The index is cached by path and file mtime,
    so saving several adjacent sections never rescans the CSV.  A confirmed
    CFR source remains a deliberately labelled fallback for external sources
    that do not carry a local frame index.
    """

    _timeline_cache: dict[tuple[str, int, int], FrameTimeline] = {}
    _cache_lock = RLock()

    @staticmethod
    def resolve_section_bounds(
        start_frame_idx: int,
        end_frame_idx: int,
        *,
        frame_rate: float | None = None,
        start_time_us: int | None = None,
        end_time_exclusive_us: int | None = None,
        quality: str | EpochTimeQuality = EpochTimeQuality.UNRESOLVED,
        timestamp_index_path: str | Path | None = None,
    ) -> EpochTimeBoundaryResolution:
        # An explicit indexed value is already authoritative.  CFR values are
        # deliberately superseded by the source index when one is available.
        normalized_quality = EpochTimeBoundaryResolver._quality(quality)
        if timestamp_index_path and normalized_quality != EpochTimeQuality.INDEXED:
            index_file = Path(timestamp_index_path)
            if index_file.is_file():
                indexed = EpochTimeBoundaryResolver._resolve_from_index(
                    index_file,
                    start_frame_idx,
                    end_frame_idx,
                )
                # Once an authoritative index exists, a malformed or
                # out-of-range request is unresolved rather than silently
                # converted with an FPS formula (which would be unsafe for
                # VFR material).
                return indexed or EpochTimeBoundaryResolution(
                    None, None, EpochTimeQuality.UNRESOLVED
                )
        if start_time_us is not None and end_time_exclusive_us is not None:
            return EpochTimeBoundaryResolution(
                int(start_time_us), int(end_time_exclusive_us), normalized_quality
            )
        if frame_rate is not None and float(frame_rate) > 0:
            fps = float(frame_rate)
            return EpochTimeBoundaryResolution(
                int(round(int(start_frame_idx) * 1_000_000 / fps)),
                int(round((int(end_frame_idx) + 1) * 1_000_000 / fps)),
                EpochTimeQuality.CFR_DERIVED,
            )
        return EpochTimeBoundaryResolution(None, None, EpochTimeQuality.UNRESOLVED)

    @staticmethod
    def _quality(value: str | EpochTimeQuality) -> EpochTimeQuality:
        try:
            return value if isinstance(value, EpochTimeQuality) else EpochTimeQuality(str(value))
        except ValueError:
            return EpochTimeQuality.UNRESOLVED

    @classmethod
    def _load_timeline(cls, path: str | Path) -> FrameTimeline | None:
        candidate = Path(path)
        if not candidate.is_file():
            return None
        try:
            stat = candidate.stat()
            key = (str(candidate.resolve()), int(stat.st_mtime_ns), int(stat.st_size))
        except OSError:
            return None
        with cls._cache_lock:
            cached = cls._timeline_cache.get(key)
            if cached is not None:
                return cached
        try:
            timeline = build_frame_timeline(candidate)
        except Exception:
            return None
        with cls._cache_lock:
            # Keep a bounded cache.  A changed file naturally receives a new
            # key; evicting the oldest entry prevents a long-lived workspace
            # from retaining every historical source index.
            if len(cls._timeline_cache) >= 16:
                cls._timeline_cache.pop(next(iter(cls._timeline_cache)))
            cls._timeline_cache[key] = timeline
        return timeline

    @classmethod
    def _resolve_from_index(
        cls,
        path: str | Path,
        start_frame_idx: int,
        end_frame_idx: int,
    ) -> EpochTimeBoundaryResolution | None:
        timeline = cls._load_timeline(path)
        if timeline is None:
            return None
        try:
            start = int(start_frame_idx)
            end = int(end_frame_idx)
            if start < 0 or end < start:
                return None
            # The existing mapper guarantees contiguous zero-based frame
            # indices.  Indexing by frame number is therefore exact and avoids
            # any float/FPS rounding in VFR recordings.
            if end >= len(timeline.frame_indices):
                return None
            start_ms = int(timeline.timestamps_ms[start])
            base_ms = int(timeline.scene_frame_0_ms)
            boundary_index = end + 1
            if boundary_index < len(timeline.timestamps_ms):
                end_ms = int(timeline.timestamps_ms[boundary_index])
            elif timeline.last_frame_end_ms is not None:
                end_ms = int(timeline.last_frame_end_ms)
            else:
                return None
            start_us = (start_ms - base_ms) * 1000
            end_us = (end_ms - base_ms) * 1000
            if end_us < start_us:
                return None
            return EpochTimeBoundaryResolution(start_us, end_us, EpochTimeQuality.INDEXED)
        except (IndexError, TypeError, ValueError, OverflowError):
            return None
