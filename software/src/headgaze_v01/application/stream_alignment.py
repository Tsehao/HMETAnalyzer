"""Place a bound stream's times on the recording timeline (B3).

The recording timeline is ``t_session_us``: microseconds from the first scene
video frame, as in the canonical gaze table. A bound file has its own clock, so
the user picks how its times relate to the recording:

``same_clock``
    The file uses the eye tracker's own clock (the gaze timestamps).
``utc``
    The file holds wall-clock times (Unix or ISO). The recording's start in UTC
    comes from the device when it records one (AIS ``clock_sync.csv``, or a
    gaze clock that already is Unix time); otherwise the user enters it.
``manual``
    The user says at which recording second the file's first row happens.

Every mode adds ``offset_ms`` at the end, to correct a small known lag.
:func:`check_alignment` then reports how much of the stream falls inside the
recording; no overlap blocks the binding, because it almost always means a
wrong unit or a wrong mode.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from headgaze_v01.application.stream_bindings import STREAM_GPS, STREAM_IMU

# Unix nanoseconds for 2001-01-01 .. 2100-01-01: a clock in this range is Unix time.
_UNIX_NS_RANGE = (978_307_200_000_000_000, 4_102_444_800_000_000_000)
# Typical sample rates (Hz); outside them the time unit is probably wrong.
_RATE_RANGE = {STREAM_GPS: (0.05, 100.0), STREAM_IMU: (10.0, 4000.0)}
GAZE_TABLE_CANDIDATES = ("gaze_samples.parquet", "canonical/gaze_samples.parquet", "source/gaze_samples.parquet")


class AlignmentError(ValueError):
    """Times cannot be placed on the recording; ``code`` names the reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ClockAlignment(BaseModel):
    """How a bound file's clock relates to the recording; stored with the binding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["same_clock", "utc", "manual"]
    # Added to every mapped time. In "manual" mode: the recording time of the first row.
    offset_ms: float = 0.0
    # "utc" mode only: the recording start (first scene frame) as an ISO time,
    # when the device does not record one or the user corrects it.
    session_start_utc: str | None = None


@dataclass(frozen=True)
class RecordingTimeline:
    """The recording's time axis, read from its canonical gaze table."""

    # First scene frame on the eye tracker's clock, nanoseconds.
    origin_ns: int
    # Range of the gaze samples on the recording timeline.
    start_us: int
    end_us: int
    # Unix ns minus gaze-clock ns, when the device tells us; else None.
    utc_offset_ns: int | None
    # "clock_sync" | "unix_clock" | None
    utc_source: str | None

    @property
    def duration_s(self) -> float:
        return max(0, self.end_us - self.start_us) / 1_000_000

    @property
    def start_utc_ns(self) -> int | None:
        return None if self.utc_offset_ns is None else self.origin_ns + self.utc_offset_ns


def _gaze_table(recording_dir: Path) -> Path | None:
    for relative in GAZE_TABLE_CANDIDATES:
        path = Path(recording_dir) / relative
        if path.is_file():
            return path
    return None


def _clock_sync_utc_offset_ns(source_dir: Path) -> int | None:
    """AIS: Unix ns minus host monotonic ns at the recording start row."""
    path = source_dir / "clock_sync.csv"
    if not path.is_file():
        return None
    fallback: int | None = None
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for raw in csv.DictReader(handle):
                try:
                    offset = int(str(raw.get("utc_time_ns", "")).strip()) - int(str(raw.get("host_monotonic_ns", "")).strip())
                except ValueError:
                    continue
                if (raw.get("reason") or "").strip() == "recording_start":
                    return offset
                if fallback is None:
                    fallback = offset
    except (OSError, csv.Error):
        return None
    return fallback


def read_recording_timeline(recording_dir: Path) -> RecordingTimeline | None:
    """The recording's origin and span, or None when it has no gaze table yet.

    Reads two columns of the canonical gaze table. ``source_timestamp_ms`` is
    the gaze clock floored to milliseconds and ``t_session_us`` is exact, so
    ``ceil((source_ms * 1000 - t_us) / 1000)`` recovers the whole-millisecond
    scene origin for every adapter.
    """
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table_path = _gaze_table(Path(recording_dir))
    if table_path is None:
        return None
    try:
        table = pq.read_table(table_path, columns=["source_timestamp_ms", "t_session_us"])
    except Exception:
        return None
    if table.num_rows == 0:
        return None
    first_ms = int(table["source_timestamp_ms"][0].as_py())
    first_us = int(table["t_session_us"][0].as_py())
    origin_ms = -((first_us - first_ms * 1000) // 1000)
    origin_ns = origin_ms * 1_000_000
    bounds = pc.min_max(table["t_session_us"]).as_py()
    utc_offset = _clock_sync_utc_offset_ns(Path(recording_dir) / "source")
    utc_source: str | None = "clock_sync" if utc_offset is not None else None
    if utc_offset is None and _UNIX_NS_RANGE[0] <= origin_ns <= _UNIX_NS_RANGE[1]:
        utc_offset, utc_source = 0, "unix_clock"
    return RecordingTimeline(
        origin_ns=origin_ns,
        start_us=int(bounds["min"]),
        end_us=int(bounds["max"]),
        utc_offset_ns=utc_offset,
        utc_source=utc_source,
    )


class SessionMapping:
    """Maps a file time (ns) to ``t_session_us``. The first mapped row anchors "manual"."""

    def __init__(self, alignment: ClockAlignment, timeline: RecordingTimeline) -> None:
        from headgaze_v01.application.stream_conversion import parse_time_ns

        self.alignment = alignment
        self.timeline = timeline
        self._offset_us = int(round(alignment.offset_ms * 1000))
        self._first_ns: int | None = None
        self._base_ns: int | None
        if alignment.mode == "same_clock":
            self._base_ns = timeline.origin_ns
        elif alignment.mode == "utc":
            if alignment.session_start_utc:
                self._base_ns = parse_time_ns(alignment.session_start_utc, "iso")
                if self._base_ns is None:
                    raise AlignmentError("utc_start_invalid", "The recording start time is not a valid date and time.")
            elif timeline.start_utc_ns is not None:
                self._base_ns = timeline.start_utc_ns
            else:
                raise AlignmentError(
                    "utc_start_unknown",
                    "This recording does not record its start in UTC; enter the start time.",
                )
        else:
            self._base_ns = None  # the first row

    def __call__(self, t_ns: int) -> int:
        if self._base_ns is None:
            self._first_ns = t_ns if self._first_ns is None else self._first_ns
            return (t_ns - self._first_ns) // 1000 + self._offset_us
        return (t_ns - self._base_ns) // 1000 + self._offset_us

    def inside(self, t_session_us: int) -> bool:
        return self.timeline.start_us <= t_session_us <= self.timeline.end_us


@dataclass(frozen=True)
class AlignmentIssue:
    # no_rows | no_overlap | low_overlap | rate_implausible | out_of_order | naive_iso_times
    code: str
    severity: Literal["blocking", "warning"]


@dataclass(frozen=True)
class AlignmentCheck:
    rows_written: int
    rows_in_recording: int
    # Share of the stream's rows that fall inside the recording.
    inside_ratio: float
    # Share of the recording covered by the stream's first-to-last span.
    recording_coverage: float
    rate_hz: float | None
    issues: tuple[AlignmentIssue, ...]

    @property
    def blocking(self) -> bool:
        return any(issue.severity == "blocking" for issue in self.issues)

    def to_dict(self) -> dict[str, object]:
        return {
            "rows_written": self.rows_written,
            "rows_in_recording": self.rows_in_recording,
            "inside_ratio": self.inside_ratio,
            "recording_coverage": self.recording_coverage,
            "rate_hz": self.rate_hz,
            "issues": [{"code": i.code, "severity": i.severity} for i in self.issues],
        }


def check_alignment(role: str, report, timeline: RecordingTimeline, alignment: ClockAlignment) -> AlignmentCheck:
    """Judge a conversion report made with a :class:`SessionMapping`."""
    issues: list[AlignmentIssue] = []
    written = int(report.rows_written)
    inside = int(report.rows_in_recording or 0)
    ratio = inside / written if written else 0.0
    coverage = 0.0
    if report.session_first_us is not None and report.session_last_us is not None:
        span = max(1, timeline.end_us - timeline.start_us)
        low = max(timeline.start_us, report.session_first_us)
        high = min(timeline.end_us, report.session_last_us)
        coverage = max(0, high - low) / span
    rate = None
    if report.median_step_ns:
        rate = 1e9 / float(report.median_step_ns)
    if written == 0:
        issues.append(AlignmentIssue("no_rows", "blocking"))
    elif inside == 0:
        issues.append(AlignmentIssue("no_overlap", "blocking"))
    elif ratio < 0.5:
        issues.append(AlignmentIssue("low_overlap", "warning"))
    bounds = _RATE_RANGE.get(role)
    if bounds is not None and rate is not None and not bounds[0] <= rate <= bounds[1]:
        issues.append(AlignmentIssue("rate_implausible", "warning"))
    if report.out_of_order:
        issues.append(AlignmentIssue("out_of_order", "warning"))
    if report.naive_iso_times and alignment.mode == "utc":
        issues.append(AlignmentIssue("naive_iso_times", "warning"))
    return AlignmentCheck(
        rows_written=written,
        rows_in_recording=inside,
        inside_ratio=ratio,
        recording_coverage=coverage,
        rate_hz=rate if rate is None or math.isfinite(rate) else None,
        issues=tuple(issues),
    )


__all__ = [
    "AlignmentCheck",
    "AlignmentError",
    "AlignmentIssue",
    "ClockAlignment",
    "RecordingTimeline",
    "SessionMapping",
    "check_alignment",
    "read_recording_timeline",
]
