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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from headgaze_v01.adapters.mindlink_mapping import discover_mindlink_segments

from headgaze_v01.api.contracts import (
    GetGpsTrackRequest,
    GpsTrackPointDTO,
    GpsTrackResponse,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.stream_bindings import STREAM_GPS, resolve_stream
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore

# Why there is no GPS file to read, by stream status.
_NO_GPS_MESSAGES = {
    "missing": "No gps.csv snapshot exists for recording '{recording_id}'.",
    "detached": "GPS is unbound for recording '{recording_id}'.",
    "broken": "The GPS file '{file_name}' bound to recording '{recording_id}' is missing or has changed.",
}

# Alignment quality values reported in GpsTrackResponse.alignment_quality.
GPS_ALIGNMENT_CLOCK_SYNC_VERIFIED = "clock_sync_verified"
GPS_ALIGNMENT_UTC_MISMATCH = "utc_mismatch"
GPS_ALIGNMENT_FAILED = "failed"
# A bound file whose times the user placed on the recording (stream binding).
GPS_ALIGNMENT_USER_BINDING = "user_binding"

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


def _parse_iso_utc_ns(value: str | None) -> Optional[int]:
    text = (value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    delta = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


class GpsTrackService:
    """Project the preserved GPS snapshot onto the canonical session clock."""

    def __init__(
        self,
        filesystem_store: FilesystemStore,
        source_clock_provider: Optional[Callable[[str, str, str], Any]] = None,
    ) -> None:
        self._filesystem_store = filesystem_store
        # (project_id, recording_id, source_id) -> SceneToSourceClock | None
        self._source_clock_provider = source_clock_provider

    def get_track(self, request: GetGpsTrackRequest) -> GpsTrackResponse:
        response = self._get_scene_track(request)
        source_id = str(request.analysis_source_id or "original_scene")
        if source_id == "original_scene":
            return response.model_copy(update={
                "points": [
                    point.model_copy(update={"source_time_us": point.t_session_us})
                    for point in response.points
                ],
                "source_time_basis": "scene",
            })
        clock = None
        if self._source_clock_provider is not None:
            clock = self._source_clock_provider(
                request.project_id, request.recording_id, source_id
            )
        if clock is None:
            return response.model_copy(update={"source_time_basis": "unavailable"})
        return response.model_copy(update={
            "points": [
                point.model_copy(update={"source_time_us": clock.source_time_us(point.t_session_us)})
                for point in response.points
            ],
            "source_time_basis": "frame_sync_map",
        })

    def _get_scene_track(self, request: GetGpsTrackRequest) -> GpsTrackResponse:
        recording_dir = self._filesystem_store.recording_path(
            request.project_id, request.recording_id
        )
        source_dir = recording_dir / "source"
        stream = resolve_stream(recording_dir, STREAM_GPS)
        if not stream.usable or stream.path is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                _NO_GPS_MESSAGES.get(stream.status, _NO_GPS_MESSAGES["missing"]).format(
                    recording_id=request.recording_id, file_name=stream.file_name or ""
                ),
            )
        if stream.standard_path is not None:
            return self._get_standard_track(stream.standard_path)
        gps_path = stream.path
        header, raw_rows = self._read_gps_csv(gps_path)
        header_set = {col.strip() for col in header}
        if {"Elapsed_Ms", "Latitude", "Longitude"} <= header_set and "timestamp_monotonic_ns" not in header_set:
            return self._get_mindlink_track(source_dir, raw_rows)
        rows, skipped = self._parse_ais_gps_rows(raw_rows)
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

    def _get_standard_track(self, path: Path) -> GpsTrackResponse:
        """A bound GPS file already converted to standard columns and recording time."""
        rows = self._read_csv_rows(path)
        points: list[GpsTrackPointDTO] = []
        skipped = 0
        for raw in rows:
            t_session_us = _parse_int(raw.get("t_session_us"))
            t_source_ns = _parse_int(raw.get("t_source_ns"))
            latitude = _parse_float(raw.get("latitude_deg"))
            longitude = _parse_float(raw.get("longitude_deg"))
            if t_session_us is None or t_source_ns is None or latitude is None or longitude is None:
                skipped += 1
                continue
            points.append(
                GpsTrackPointDTO(
                    t_session_us=t_session_us,
                    timestamp_monotonic_ns=t_source_ns,
                    latitude=latitude,
                    longitude=longitude,
                    altitude_m=_parse_float(raw.get("altitude_m")),
                    accuracy_m=_parse_float(raw.get("accuracy_m")),
                    speed_mps=_parse_float(raw.get("speed_mps")),
                    bearing_deg=_parse_float(raw.get("bearing_deg")),
                )
            )
        if not points:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason="The bound GPS file has no rows placed on the recording time.",
                skipped_rows=skipped,
            )
        return GpsTrackResponse(
            points=points,
            point_count=len(points),
            aligned=True,
            alignment_quality=GPS_ALIGNMENT_USER_BINDING,
            skipped_rows=skipped,
        )

    def _get_mindlink_track(
        self, source_dir: Path, raw_rows: list[dict[str, str]]
    ) -> GpsTrackResponse:
        rows, skipped = self._parse_mindlink_gps_rows(raw_rows)
        if not rows:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason="gps.csv contains no usable data rows.",
                skipped_rows=skipped,
            )

        inv = discover_mindlink_segments(source_dir, allow_symlinks=True)
        video_start_ms = inv.manifest_video_start_ms
        if not inv.meta_valid or video_start_ms is None:
            return GpsTrackResponse(
                points=[],
                point_count=0,
                aligned=False,
                alignment_quality=GPS_ALIGNMENT_FAILED,
                failure_reason=(
                    "meta_data.json is missing VIDEO start_time_ms for MindLink GPS alignment."
                ),
                skipped_rows=skipped,
            )

        quality = GPS_ALIGNMENT_CLOCK_SYNC_VERIFIED
        gaze_start_ms = inv.manifest_gaze_start_ms
        gaze_origin_utc_ns = self._read_first_mindlink_gaze_utc_ns(source_dir, inv.gaze_files)
        if gaze_origin_utc_ns is not None and gaze_start_ms is not None:
            for row in rows:
                if row.utc_timestamp_ns is None:
                    continue
                elapsed_ms = row.timestamp_monotonic_ns // 1_000_000
                predicted_utc_ns = gaze_origin_utc_ns + (elapsed_ms - gaze_start_ms) * 1_000_000
                if abs(predicted_utc_ns - row.utc_timestamp_ns) > _UTC_CROSS_CHECK_TOLERANCE_NS:
                    quality = GPS_ALIGNMENT_UTC_MISMATCH
                    break

        origin_ns = video_start_ms * 1_000_000
        points = [
            GpsTrackPointDTO(
                t_session_us=(row.timestamp_monotonic_ns - origin_ns) // 1000,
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
            clock_offset_ns=0,
            origin_ns=origin_ns,
            skipped_rows=skipped,
        )

    @staticmethod
    def _read_first_mindlink_gaze_utc_ns(
        source_dir: Path, gaze_files: tuple[str, ...]
    ) -> Optional[int]:
        for name in gaze_files:
            gaze_path = source_dir / name
            if not gaze_path.is_file():
                continue
            try:
                with gaze_path.open("r", encoding="utf-8-sig", newline="") as handle:
                    reader = csv.DictReader(handle)
                    for row in reader:
                        utc_ns = _parse_iso_utc_ns(row.get("UTC_Time"))
                        if utc_ns is not None:
                            return utc_ns
            except (OSError, csv.Error):
                continue
        return None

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

    @staticmethod
    def _read_gps_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                header = list(reader.fieldnames or ())
                return header, [dict(row) for row in reader]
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

    @staticmethod
    def _parse_ais_gps_rows(raw_rows: list[dict[str, str]]) -> tuple[list[_GpsRow], int]:
        skipped = 0
        rows: list[_GpsRow] = []
        for raw in raw_rows:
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

    @staticmethod
    def _parse_mindlink_gps_rows(raw_rows: list[dict[str, str]]) -> tuple[list[_GpsRow], int]:
        skipped = 0
        rows: list[_GpsRow] = []
        for raw in raw_rows:
            elapsed_ms = _parse_int(raw.get("Elapsed_Ms"))
            latitude = _parse_float(raw.get("Latitude"))
            longitude = _parse_float(raw.get("Longitude"))
            if (
                elapsed_ms is None
                or latitude is None
                or longitude is None
                or not -90.0 <= latitude <= 90.0
                or not -180.0 <= longitude <= 180.0
            ):
                skipped += 1
                continue
            accuracy = _parse_float(raw.get("Accuracy"))
            speed = _parse_float(raw.get("Speed"))
            bearing = _parse_float(raw.get("Bearing"))
            provider = (raw.get("Provider") or "").strip() or None
            rows.append(
                _GpsRow(
                    timestamp_monotonic_ns=elapsed_ms * 1_000_000,
                    utc_timestamp_ns=_parse_iso_utc_ns(raw.get("UTC_Time")),
                    latitude=latitude,
                    longitude=longitude,
                    altitude_m=_parse_float(raw.get("Altitude")),
                    accuracy_m=accuracy if accuracy is not None and accuracy >= 0.0 else None,
                    speed_mps=speed if speed is not None and speed >= 0.0 else None,
                    bearing_deg=bearing if bearing is not None and bearing >= 0.0 else None,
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
