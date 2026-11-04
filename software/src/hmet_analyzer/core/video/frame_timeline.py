"""Presentation-time timeline for one video source.

Video frame indices remain the annotation and seek identity.  This value
object supplies their media-time positions, preferring decoded presentation
timestamps and making any constant-rate fallback explicit.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from statistics import median
from typing import Iterable


def fallback_video_frame_timeline(source: object) -> VideoFrameTimeline:
    """Build an explicit CFR estimate when a decoder timeline is unavailable.

    ``fps`` is accepted only when plausible.  Legacy HMET imports stored the
    codec time base (often 1000) as frame rate, so frame count and duration
    take precedence over such values.
    """
    try:
        frame_count = max(0, int(getattr(source, "total_frames", 0) or 0))
    except (TypeError, ValueError, OverflowError):
        frame_count = 0
    try:
        duration_us = max(0, int(getattr(source, "duration_us", 0) or 0))
    except (TypeError, ValueError, OverflowError):
        duration_us = 0
    try:
        fps = float(getattr(source, "fps", 0.0) or 0.0)
    except (TypeError, ValueError, OverflowError):
        fps = 0.0
    if not (0.1 <= fps <= 480.0):
        fps = (
            frame_count * 1_000_000.0 / duration_us
            if frame_count > 0 and duration_us > 0
            else 30.0
        )
        origin = "cfr_fallback_count_duration" if frame_count and duration_us else "cfr_fallback_30fps_default"
    else:
        origin = "cfr_fallback_source_metadata"
    return VideoFrameTimeline.constant_rate(
        frame_count,
        fps,
        source=origin,
        duration_us=duration_us or None,
    )


@dataclass(frozen=True)
class VideoFrameTimeline:
    frame_times_us: tuple[int, ...]
    frame_durations_us: tuple[int, ...]
    duration_us: int
    source: str
    origin_pts_us: int = 0

    @classmethod
    def from_presentation_timestamps(
        cls,
        presentation_times_us: Iterable[int],
        frame_durations_us: Iterable[int | None] = (),
        *,
        source: str = "ffprobe_best_effort_pts",
    ) -> VideoFrameTimeline | None:
        raw_times = tuple(int(value) for value in presentation_times_us)
        if not raw_times:
            return None
        raw_durations = tuple(frame_durations_us)
        if len(raw_durations) < len(raw_times):
            raw_durations += (None,) * (len(raw_times) - len(raw_durations))

        # ffprobe -show_frames normally emits display order.  Sorting the
        # paired display PTS also protects against codecs that expose frames
        # in decode order; equal PTS retain their original order.
        ordered = sorted(
            (
                (timestamp, ordinal, raw_durations[ordinal])
                for ordinal, timestamp in enumerate(raw_times)
            ),
            key=lambda item: (item[0], item[1]),
        )
        origin = ordered[0][0]
        times = tuple(max(0, timestamp - origin) for timestamp, _i, _d in ordered)
        if any(later < earlier for earlier, later in zip(times, times[1:])):
            return None

        deltas = [later - earlier for earlier, later in zip(times, times[1:])]
        positive_deltas = [delta for delta in deltas if delta > 0]
        fallback_duration = int(round(median(positive_deltas))) if positive_deltas else 33_333
        durations: list[int] = []
        for index, (_timestamp, _ordinal, declared) in enumerate(ordered):
            try:
                candidate = int(declared) if declared is not None else 0
            except (TypeError, ValueError, OverflowError):
                candidate = 0
            if candidate <= 0 and index < len(deltas) and deltas[index] > 0:
                candidate = deltas[index]
            if candidate <= 0 and index > 0 and deltas[index - 1] > 0:
                candidate = deltas[index - 1]
            durations.append(max(1, candidate or fallback_duration))

        end_us = times[-1] + durations[-1]
        return cls(
            frame_times_us=times,
            frame_durations_us=tuple(durations),
            duration_us=max(1, end_us),
            source=str(source),
            origin_pts_us=int(origin),
        )

    @classmethod
    def constant_rate(
        cls,
        frame_count: int,
        fps: float,
        *,
        source: str = "cfr_fallback",
        duration_us: int | None = None,
    ) -> VideoFrameTimeline:
        safe_fps = float(fps) if fps and fps > 0 else 30.0
        count = max(0, int(frame_count))
        if count == 0:
            return cls((), (), max(0, int(duration_us or 0)), source, 0)
        times = tuple(round(index * 1_000_000 / safe_fps) for index in range(count))
        frame_duration = max(1, round(1_000_000 / safe_fps))
        durations = (frame_duration,) * count
        calculated_duration = times[-1] + frame_duration
        supplied_duration = max(0, int(duration_us or 0))
        # Old imported descriptors can contain a codec time-base rate (for
        # example 1000 fps) alongside a valid 64-second duration.  Never
        # combine a contradictory duration with a CFR index map and call the
        # resulting timeline usable.  A small muxer rounding difference is
        # fine; otherwise the frame count/rate defines the fallback duration.
        duration_tolerance = max(frame_duration * 2, calculated_duration // 50)
        resolved_duration = (
            supplied_duration
            if supplied_duration and abs(supplied_duration - calculated_duration) <= duration_tolerance
            else calculated_duration
        )
        return cls(
            frame_times_us=times,
            frame_durations_us=durations,
            duration_us=max(1, resolved_duration),
            source=str(source),
            origin_pts_us=0,
        )

    @property
    def frame_count(self) -> int:
        return len(self.frame_times_us)

    @property
    def average_fps(self) -> float:
        if len(self.frame_times_us) > 1:
            span = self.frame_times_us[-1] - self.frame_times_us[0]
            if span > 0:
                return (len(self.frame_times_us) - 1) * 1_000_000 / span
        if self.frame_durations_us:
            duration = median(value for value in self.frame_durations_us if value > 0)
            if duration > 0:
                return 1_000_000 / duration
        return 0.0

    @property
    def is_variable_rate(self) -> bool:
        if len(self.frame_times_us) < 3:
            return False
        deltas = [
            later - earlier
            for earlier, later in zip(self.frame_times_us, self.frame_times_us[1:])
            if later > earlier
        ]
        if len(deltas) < 2:
            return False
        center = median(deltas)
        return center > 0 and (max(deltas) - min(deltas)) > max(1_000, center * 0.01)

    def time_for_frame(self, frame_index: int) -> int | None:
        if not self.frame_times_us:
            return None
        index = max(0, min(int(frame_index), len(self.frame_times_us) - 1))
        return int(self.frame_times_us[index])

    def frame_at_time(self, timestamp_us: int) -> int | None:
        """Return the nearest display frame; ties select the earlier frame."""
        if not self.frame_times_us:
            return None
        target = max(0, int(timestamp_us))
        index = bisect_left(self.frame_times_us, target)
        if index <= 0:
            return 0
        if index >= len(self.frame_times_us):
            return len(self.frame_times_us) - 1
        before = self.frame_times_us[index - 1]
        after = self.frame_times_us[index]
        return index - 1 if target - before <= after - target else index

    def frame_for_playback_time(self, timestamp_us: int) -> int | None:
        """Return the last frame whose presentation timestamp has arrived.

        A frame owns the interval ``[PTS, next PTS)``.  Playback must not use
        nearest-frame lookup, which can select a future frame early when the
        neighboring VFR interval is uneven.
        """
        if not self.frame_times_us:
            return None
        target = max(0, int(timestamp_us))
        return max(0, min(len(self.frame_times_us) - 1, bisect_right(self.frame_times_us, target) - 1))

    def first_frame_at_or_after(self, timestamp_us: int) -> int:
        if not self.frame_times_us:
            return 0
        return min(
            len(self.frame_times_us) - 1,
            bisect_left(self.frame_times_us, max(0, int(timestamp_us))),
        )
