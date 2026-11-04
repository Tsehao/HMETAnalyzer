"""Read-only GPS track projection for GPS-assisted Epoch annotation.

Reads the preserved AIS ``source/gps.csv`` snapshot, aligns its
elapsedRealtime monotonic clock onto the canonical session timeline via
``source/clock_sync.csv`` (``host_monotonic_ns`` <-> ``host_elapsed_realtime_ns``),
and returns session-indexed points for the GPS Epoch page.

The service is strictly read-only: it never writes project data, never
mutates canonical gaze tables, and never invents alignment when the clock
bridge is unusable — an unalignable track is returned with
``aligned=False`` and a machine-readable failure reason instead of guessed
session times.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from headgaze_v01.api.contracts import (
    GetGpsTrackRequest,
    GpsTrackPointDTO,
    GpsTrackResponse,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

# Alignment quality values reported in GpsTrackResponse.alignment_quality.
GPS_ALIGNMENT_CLOCK_SYNC_VERIFIED = "clock_sync_verified"
GPS_ALIGNMENT_UTC_MISMATCH = "utc_mismatch"
GPS_ALIGNMENT_FAILED = "failed"

# GPS utc_timestamp_ms is second-quantized and the monotonic columns have
# their own jitter, so the cross-check compares the two clocks at a coarse
# tolerance rather than requiring exact agreement.
_UTC_CROSS_CHECK_TOLERANCE_NS = 2_000_000_000

# AIS uses -1.0 to mark "no bearing fix"; keep it out of the numeric field.
_INVALID_BEARING = -1.0


@dataclass(frozen=True)
class _ClockSyncAnchor:
    """One clock_sync row bridging all three device clock domains."""

    host_monotonic_ns: int
    host_elapsed_realtime_ns: int
    utc_time_ns: Optional[int]


@dataclass(frozen=True)
class _GpsRow:
    timestamp_monotonic_ns: int
    utc_timestamp_ns: Optional[int]
    latitude: float
    longitude: float
    altitude_m: Optional[float]
    accuracy_m: Optional[float]
    speed_mps: Optional[float]
    bearing_deg: Optional[float]
    provider: Optional[str]


def _parse_int(value: str | None) -> Optional[int]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _parse_float(value: str | None) -> Optional[float]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        result = float(text)
    except ValueError:
        return None
    return result if result == result else None  # NaN guard


class GpsTrackService:
    """Project the preserved GPS snapshot onto the canonical session clock."""

    def __init__(self, filesystem_store: FilesystemStore) -> None:
        self._filesystem_store = filesystem_store

    def get_track(self, request: GetGpsTrackRequest) -> GpsTrackResponse:
        recording_dir = self._filesystem_store.recording_path(
            request.project_id, request.recording_id
        )
        source_dir = recording_dir / "source"
        gps_path = source_dir / "gps.csv"
        if not gps_path.is_file():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"No gps.csv snapshot exists for recording '{request.recording_id}'.",
            )
        rows, skipped = self._read_gps_rows(gps_path)
        if not rows:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason="gps.csv contains no usable data rows.",
                skipped_rows=skipped,
            )
        anchor = self._read_clock_sync_anchor(source_dir / "clock_sync.csv")
        if anchor is None:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason=(
                    "clock_sync.csv is missing or has no row bridging "
                    "host_monotonic_ns and host_elapsed_realtime_ns."
                ),
                skipped_rows=skipped,
            )
        origin_ns = self._read_origin_ns(source_dir)
        if origin_ns is None:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason=(
                    "The canonical scene origin timestamp is unavailable "
                    "(no source/video_timestamp.csv or scene_frames.csv)."
                ),
                skipped_rows=skipped,
            )

        offset_ns = anchor.host_elapsed_realtime_ns - anchor.host_monotonic_ns
        utc_offset_ns = (
            anchor.utc_time_ns - anchor.host_monotonic_ns
            if anchor.utc_time_ns is not None
            else None
        )
        quality = GPS_ALIGNMENT_CLOCK_SYNC_VERIFIED
        if utc_offset_ns is not None:
            for row in rows:
                if row.utc_timestamp_ns is None:
                    continue
                predicted_utc_ns = row.timestamp_monotonic_ns - offset_ns + utc_offset_ns
                if abs(predicted_utc_ns - row.utc_timestamp_ns) > _UTC_CROSS_CHECK_TOLERANCE_NS:
                    quality = GPS_ALIGNMENT_UTC_MISMATCH
                    break

        points = [
            GpsTrackPointDTO(
                t_session_us=(row.timestamp_monotonic_ns - offset_ns - origin_ns) // 1000,
                timestamp_monotonic_ns=row.timestamp_monotonic_ns,
                latitude=row.latitude,
                longitude=row.longitude,
                altitude_m=row.altitude_m,
                accuracy_m=row.accuracy_m,
                speed_mps=row.speed_mps,
                bearing_deg=row.bearing_deg,
                provider=row.provider,
            )
            for row in rows
        ]
        return GpsTrackResponse(
            points=points,
            point_count=len(points),
            aligned=True,
            alignment_quality=quality,
            clock_offset_ns=offset_ns,
            origin_ns=origin_ns,
            skipped_rows=skipped,
        )

    # ------------------------------------------------------------------
    # CSV readers
    # ------------------------------------------------------------------
    @staticmethod
    def _read_csv_rows(path: Path) -> list[dict[str, str]]:
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                return [dict(row) for row in csv.DictReader(handle)]
        except OSError as error:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Failed to read '{path.name}': {error}",
            ) from error
        except csv.Error as error:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"'{path.name}' is not a parsable CSV file: {error}",
            ) from error

    def _read_gps_rows(self, gps_path: Path) -> tuple[list[_GpsRow], int]:
        skipped = 0
        rows: list[_GpsRow] = []
        for raw in self._read_csv_rows(gps_path):
            timestamp_ns = _parse_int(raw.get("timestamp_monotonic_ns"))
            latitude = _parse_float(raw.get("latitude"))
            longitude = _parse_float(raw.get("longitude"))
            if (
                timestamp_ns is None
                or latitude is None
                or longitude is None
                or not -90.0 <= latitude <= 90.0
                or not -180.0 <= longitude <= 180.0
            ):
                skipped += 1
                continue
            utc_ms = _parse_int(raw.get("utc_timestamp_ms"))
            bearing = _parse_float(raw.get("bearing_deg"))
            provider = (raw.get("provider") or "").strip() or None
            rows.append(
                _GpsRow(
                    timestamp_monotonic_ns=timestamp_ns,
                    utc_timestamp_ns=utc_ms * 1_000_000 if utc_ms is not None else None,
                    latitude=latitude,
                    longitude=longitude,
                    altitude_m=_parse_float(raw.get("altitude")),
                    accuracy_m=_parse_float(raw.get("accuracy_m")),
                    speed_mps=_parse_float(raw.get("speed_mps")),
                    bearing_deg=(
                        bearing
                        if bearing is not None and bearing != _INVALID_BEARING
                        else None
                    ),
                    provider=provider,
                )
            )
        return rows, skipped

    def _read_clock_sync_anchor(self, clock_sync_path: Path) -> Optional[_ClockSyncAnchor]:
        if not clock_sync_path.is_file():
            return None
        fallback: Optional[_ClockSyncAnchor] = None
        for raw in self._read_csv_rows(clock_sync_path):
            host_monotonic = _parse_int(raw.get("host_monotonic_ns"))
            elapsed = _parse_int(raw.get("host_elapsed_realtime_ns"))
            if host_monotonic is None or elapsed is None:
                continue
            anchor = _ClockSyncAnchor(
                host_monotonic_ns=host_monotonic,
                host_elapsed_realtime_ns=elapsed,
                utc_time_ns=_parse_int(raw.get("utc_time_ns")),
            )
            reason = (raw.get("reason") or "").strip()
            if reason == "recording_start":
                return anchor
            if fallback is None:
                fallback = anchor
        return fallback

    def _read_origin_ns(self, source_dir: Path) -> Optional[int]:
        """Canonical scene start: first video_timestamp row, ms -> ns."""
        timeline_path = source_dir / "video_timestamp.csv"
        if timeline_path.is_file():
            for raw in self._read_csv_rows(timeline_path):
                timestamp_ms = _parse_int(raw.get("timestamp"))
                if timestamp_ms is not None:
                    return timestamp_ms * 1_000_000
        frames_path = source_dir / "scene_frames.csv"
        if frames_path.is_file():
            for raw in self._read_csv_rows(frames_path):
                timestamp_ns = _parse_int(raw.get("scene_timestamp_ns"))
                if timestamp_ns is not None:
                    return timestamp_ns
        return None
