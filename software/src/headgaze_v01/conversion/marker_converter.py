"""Parse experiment marker files into typed rows under an explicit profile.

The converter supports generic CSV profiles, the AIS Controller 2.1
``events.csv`` signature, and the verified JSON empty-array case.  A
non-empty JSON file is only accepted through an explicit field mapping
profile; guessing ``{timestamp, name}`` shapes is deliberately not implemented.

Eye-movement event tables (fixation/saccade/blink schema) are rejected even
when their file name looks like a marker candidate.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.marker_models import MarkerAvailability, MarkerClockDomain, MarkerDiagnostic


# Candidate file names.  A matching name alone never proves marker
# semantics; every candidate still goes through header/schema validation.
MARKER_CANDIDATE_NAMES: tuple[str, ...] = (
    "tags.json",
    "event.csv",
    "events.csv",
    "markers.csv",
)

# Header signatures that identify eye-movement event exports, which must
# never be imported as experiment markers.
_EYE_EVENT_HEADER_TOKENS = {
    "onset_us", "offset_us", "duration_ms", "event_type",
    "fixation_index", "saccade_index", "blink_index", "peak_velocity",
}

_TIME_UNITS_US = {
    "s": 1_000_000,
    "ms": 1_000,
    "us": 1,
    # Nanoseconds only divide into whole microseconds exactly; otherwise the
    # row is rejected instead of silently losing precision.
    "ns": 0,
}

# AIS Controller events.csv schema 2.1.  Requiring the complete known field
# set, together with the events.csv name, keeps ordinary user-authored CSVs
# on the explicit generic-profile path.
_AIS_EVENTS_V21_FIELDS = frozenset({
    "event_id", "record_name", "event_name", "event_value",
    "nearest_sample_id", "nearest_eye_frame_id", "nearest_scene_frame_id",
    "host_monotonic_ns", "utc_time_ns", "utc_iso8601", "lsl_time_s",
    "source", "run_id", "external_event_id", "seq", "raw_payload",
    "source_stream_name", "source_stream_type", "source_stream_id",
    "remote_lsl_time_s", "receive_phone_lsl_time_s", "time_correction_s",
    "correction_valid", "correction_updated_host_ns", "uncertainty_s",
    "latency_ms",
})
_AIS_EVENTS_CORE_FIELDS = frozenset({
    "event_id", "record_name", "event_name", "event_value",
    "host_monotonic_ns", "source", "run_id", "remote_lsl_time_s",
})
_AIS_EVENTS_NORMALIZED_INT_MIN = -(1 << 63)
_AIS_EVENTS_NORMALIZED_INT_MAX = (1 << 63) - 1


class MarkerProfile(BaseModel):
    """Explicit column/unit/clock mapping for one marker file family."""

    model_config = ConfigDict(extra="forbid")

    profile_id: str = "generic_csv"
    file_format: str = "csv"  # csv | json
    column_map: dict[str, str] = Field(default_factory=dict)
    # Canonical targets: marker_code, timestamp, frame_idx, marker_label,
    # pair_key, note.  Missing mapping for optional columns is fine.
    time_unit: str = "ms"  # s | ms | us | ns
    clock_domain: str = MarkerClockDomain.RECORDING_CLOCK.value
    case_insensitive_codes: bool = False
    delimiter: str = ","
    encoding: str = "utf-8-sig"
    # For JSON files: explicit top-level list item keys.
    json_fields: dict[str, str] = Field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


GENERIC_CSV_PROFILE = MarkerProfile(profile_id="generic_csv")

_JSON_EMPTY_PROFILE = MarkerProfile(profile_id="json_empty_array", file_format="json")


@dataclass(frozen=True)
class ParsedMarkerFile:
    availability: MarkerAvailability
    rows: tuple[dict[str, Any], ...]
    diagnostics: tuple[MarkerDiagnostic, ...]
    profile_snapshot: dict[str, Any]
    file_sha256: str = ""


def discover_marker_candidates(source_dir: Path) -> tuple[Path, ...]:
    """Return existing candidate marker files inside one input directory.

    The search is strictly bounded to the given recording input directory;
    the filesystem is never scanned beyond it.
    """

    directory = Path(source_dir)
    if not directory.is_dir():
        return ()
    found: list[Path] = []
    for name in MARKER_CANDIDATE_NAMES:
        candidate = directory / name
        if candidate.is_file():
            found.append(candidate)
    return tuple(found)


def _sha256_bytes(payload: bytes) -> str:
    import hashlib

    return hashlib.sha256(payload).hexdigest()


def _is_eye_event_table(headers: Iterable[str]) -> bool:
    normalized = {str(item).strip().casefold() for item in headers}
    return len(normalized & _EYE_EVENT_HEADER_TOKENS) >= 2


def _to_int(value: Any) -> int:
    """Decimal-safe integer conversion; floats are rejected for time values."""

    if isinstance(value, bool):
        raise ValueError("boolean is not a valid time value")
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        raise ValueError("empty value")
    if any(character in text for character in (".", "e", "E")):
        raise ValueError(f"non-integer time value is not accepted: {text!r}")
    return int(text)


def parse_marker_file(
    path: str | Path,
    profile: MarkerProfile | None = None,
    *,
    context_dir: str | Path | None = None,
    reference_analysis_source_id: str = "original_scene",
) -> ParsedMarkerFile:
    """Parse one candidate file into typed marker rows + diagnostics.

    Never raises for content problems: parsing failures become an INVALID
    (or PARTIAL) result with diagnostics so the recording import and the
    manual Epoch workflow continue to work.  Only an unreadable filesystem
    object raises.
    """

    file_path = Path(path)
    if not file_path.is_file():
        raise HeadGazeError(ErrorCode.SOURCE_NOT_FOUND, f"Marker file '{file_path}' does not exist")
    payload = file_path.read_bytes()
    file_hash = _sha256_bytes(payload)
    if profile is not None and profile.file_format == "json":
        return _parse_json_payload(payload, profile, file_hash)
    suffix = file_path.suffix.casefold()
    if suffix == ".json":
        return _parse_json_payload(payload, profile or _JSON_EMPTY_PROFILE, file_hash)
    if profile is None:
        ais_result = _parse_ais_events_if_recognized(
            payload,
            file_hash,
            file_path,
            Path(context_dir) if context_dir is not None else file_path.parent,
            reference_analysis_source_id,
        )
        if ais_result is not None:
            return ais_result
    return _parse_csv_payload(payload, profile or GENERIC_CSV_PROFILE, file_hash)


@dataclass(frozen=True)
class _AisSceneOrigin:
    status: str
    source: str | None = None
    origin_ns: int | None = None
    video_timestamp_ms: int | None = None
    scene_timestamp_ns: int | None = None
    diagnostic: MarkerDiagnostic | None = None


def _parse_ais_events_if_recognized(
    payload: bytes,
    file_hash: str,
    file_path: Path,
    source_dir: Path,
    reference_analysis_source_id: str,
) -> ParsedMarkerFile | None:
    """Parse only a known AIS 2.1 events.csv header; return None otherwise."""

    if file_path.name.casefold() != "events.csv" or not payload.strip():
        return None
    try:
        text = payload.decode("utf-8-sig", errors="strict")
        reader = csv.reader(io.StringIO(text), delimiter=",", strict=True)
        header = next(reader)
    except UnicodeDecodeError:
        first_line = payload.splitlines()[0] if payload.splitlines() else b""
        try:
            header = next(csv.reader(
                io.StringIO(first_line.decode("utf-8-sig", errors="replace")),
                delimiter=",",
                strict=True,
            ))
        except (StopIteration, csv.Error):
            return None
        normalized_header = [str(item).strip().casefold() for item in header]
        header_set = set(normalized_header)
        if not (_AIS_EVENTS_V21_FIELDS <= header_set or _AIS_EVENTS_CORE_FIELDS <= header_set):
            return None
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(
                severity="error",
                code="AIS_EVENTS_ENCODING_INVALID",
                message="Known AIS events.csv contains bytes that are not valid UTF-8; no event text was replaced or imported.",
            ),),
            {
                "profile_id": "ais_events_csv_2_1" if _AIS_EVENTS_V21_FIELDS <= header_set else "ais_events_csv_unrecognized",
                "file_format": "csv",
                "detection": "events.csv name plus AIS header signature",
                "encoding": "utf-8-sig",
            },
            file_hash,
        )
    except (UnicodeError, StopIteration, csv.Error):
        return None
    normalized_header = [str(item).strip().casefold() for item in header]
    if _is_eye_event_table(normalized_header):
        return None
    header_set = set(normalized_header)
    if len(normalized_header) != len(header_set):
        if _AIS_EVENTS_CORE_FIELDS <= header_set:
            return _ais_unknown_schema_result(file_hash)
        return None
    if not _AIS_EVENTS_V21_FIELDS <= header_set:
        if _AIS_EVENTS_CORE_FIELDS <= header_set:
            return _ais_unknown_schema_result(file_hash)
        return None

    positions = {name: index for index, name in enumerate(normalized_header)}
    try:
        raw_rows = list(reader)
    except csv.Error as error:
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(
                severity="error",
                code="AIS_EVENTS_CSV_UNPARSEABLE",
                message=f"AIS events.csv could not be parsed: {error}",
            ),),
            _ais_events_profile_snapshot(
                _AisSceneOrigin(status="not_resolved"), reference_analysis_source_id,
            ),
            file_hash,
        )
    record_names = {
        row[positions["record_name"]].strip()
        for row in raw_rows
        if positions["record_name"] < len(row)
        and row[positions["record_name"]].strip()
    }
    has_event_rows = any(any(str(cell).strip() for cell in row) for row in raw_rows)
    has_missing_event_record_name = any(
        any(str(cell).strip() for cell in row)
        and (
            positions["record_name"] >= len(row)
            or not row[positions["record_name"]].strip()
        )
        for row in raw_rows
    )
    origin = (
        _resolve_ais_scene_origin(source_dir, record_names, has_missing_event_record_name)
        if has_event_rows
        else _AisSceneOrigin(status="not_required_no_events")
    )
    profile_snapshot = _ais_events_profile_snapshot(origin, reference_analysis_source_id)
    if not has_event_rows:
        return ParsedMarkerFile(
            MarkerAvailability.EMPTY,
            (),
            (MarkerDiagnostic(
                severity="info",
                code="MARKER_EMPTY_TABLE",
                message="AIS events.csv has a valid header and no event rows.",
            ),),
            profile_snapshot,
            file_hash,
        )

    rows: list[dict[str, Any]] = []
    diagnostics: list[MarkerDiagnostic] = []
    if origin.diagnostic is not None:
        diagnostics.append(origin.diagnostic)
    unsupported_reference = reference_analysis_source_id != "original_scene"
    if unsupported_reference:
        diagnostics.append(MarkerDiagnostic(
            severity="error",
            code="AIS_EVENTS_REFERENCE_UNSUPPORTED",
            message=(
                "AIS host-monotonic event times can only be normalized onto "
                "the original scene timeline; this import target is not original_scene."
            ),
        ))

    from headgaze_v01.domain.ids import new_ulid

    for row_index, raw_row in enumerate(raw_rows):
        if not any(str(cell).strip() for cell in raw_row):
            continue
        if len(raw_row) != len(header):
            diagnostics.append(MarkerDiagnostic(
                severity="error",
                code="AIS_EVENT_COLUMN_COUNT_MISMATCH",
                message=(
                    f"AIS event row {row_index + 1} has {len(raw_row)} fields; "
                    f"the header has {len(header)}. Known fields are retained where present."
                ),
                row_index=row_index,
            ))
        raw_code = raw_row[positions["event_name"]] if positions["event_name"] < len(raw_row) else ""
        code = str(raw_code or "").strip()
        if not code:
            diagnostics.append(MarkerDiagnostic(
                severity="error",
                code="AIS_EVENT_NAME_MISSING",
                message=f"AIS event row {row_index + 1} has an empty event_name.",
                row_index=row_index,
            ))
            continue
        raw_label = raw_row[positions["event_value"]] if positions["event_value"] < len(raw_row) else ""
        raw_time = raw_row[positions["host_monotonic_ns"]] if positions["host_monotonic_ns"] < len(raw_row) else ""
        raw_time = str(raw_time) if raw_time is not None else ""
        normalized_time_us: int | None = None
        if not raw_time.strip():
            diagnostics.append(MarkerDiagnostic(
                severity="error",
                code="AIS_EVENT_HOST_TIME_MISSING",
                message=f"AIS event row {row_index + 1} has no host_monotonic_ns value.",
                row_index=row_index,
            ))
        else:
            try:
                host_time_ns = _to_int(raw_time)
            except ValueError as error:
                diagnostics.append(MarkerDiagnostic(
                    severity="error",
                    code="AIS_EVENT_HOST_TIME_INVALID",
                    message=f"AIS event row {row_index + 1} has an invalid host_monotonic_ns: {error}",
                    row_index=row_index,
                ))
            else:
                if not unsupported_reference and origin.origin_ns is not None:
                    candidate_time_us = (host_time_ns - origin.origin_ns) // 1_000
                    if not _AIS_EVENTS_NORMALIZED_INT_MIN <= candidate_time_us <= _AIS_EVENTS_NORMALIZED_INT_MAX:
                        diagnostics.append(MarkerDiagnostic(
                            severity="error",
                            code="AIS_EVENT_SOURCE_TIME_OVERFLOW",
                            message=(
                                f"AIS event row {row_index + 1} normalizes outside the signed 64-bit "
                                "microsecond range; its raw time is retained without a normalized time."
                            ),
                            row_index=row_index,
                        ))
                    else:
                        normalized_time_us = candidate_time_us

        rows.append({
            "marker_id": f"em_{new_ulid()[:12]}",
            "marker_code": code,
            "marker_label": str(raw_label or ""),
            "project_id": "",
            "recording_id": "",
            "origin": "import",
            "source_file_sha256": file_hash,
            "source_row_index": row_index,
            "raw_time_value": raw_time if raw_time.strip() else None,
            "raw_time_unit": "ns" if raw_time.strip() else None,
            "raw_clock_domain": "recording_clock" if raw_time.strip() else None,
            "reference_analysis_source_id": "original_scene",
            # nearest_scene_frame_id is an SDK identity, not a video frame index.
            "frame_idx": None,
            "source_relative_time_us": normalized_time_us,
            # run_id/external_event_id describe delivery, not marker pairing.
            "pair_key": "",
            "note": "",
            "supersedes_marker_id": None,
            "tombstone": False,
            "created_at_utc": "",
        })

    availability = _availability_for(len(rows), diagnostics)
    return ParsedMarkerFile(availability, tuple(rows), tuple(diagnostics), profile_snapshot, file_hash)


def _ais_unknown_schema_result(file_hash: str) -> ParsedMarkerFile:
    profile_snapshot = {
        "profile_id": "ais_events_csv_unrecognized",
        "file_format": "csv",
        "detection": "events.csv AIS 2.1 core fields present but known header signature is incomplete",
    }
    return ParsedMarkerFile(
        MarkerAvailability.INVALID,
        (),
        (MarkerDiagnostic(
            severity="error",
            code="AIS_EVENTS_SCHEMA_UNRECOGNIZED",
            message=(
                "events.csv resembles an AIS event table but does not match the supported AIS 2.1 "
                "header; no event fields were guessed."
            ),
        ),),
        profile_snapshot,
        file_hash,
    )


def _ais_events_profile_snapshot(
    origin: _AisSceneOrigin,
    reference_analysis_source_id: str,
) -> dict[str, Any]:
    profile = MarkerProfile(
        profile_id="ais_events_csv_2_1",
        column_map={
            "marker_code": "event_name",
            "marker_label": "event_value",
            "timestamp": "host_monotonic_ns",
        },
        time_unit="ns",
        clock_domain=MarkerClockDomain.RECORDING_CLOCK.value,
    ).snapshot()
    profile["detection"] = "events.csv name plus complete AIS 2.1 header field set"
    profile["reference_analysis_source_id"] = reference_analysis_source_id
    profile["source_clock_column"] = "host_monotonic_ns"
    profile["source_clock_semantics"] = "AIS recorder host monotonic clock"
    profile["time_normalization"] = {
        "expression": "(host_monotonic_ns - origin_ns) // 1000",
        "rounding": "integer_floor_to_microseconds_including_negative_values",
        "clamping": "none",
    }
    profile["scene_origin"] = {
        "status": origin.status,
        "source": origin.source,
        "origin_ns": origin.origin_ns,
        "video_timestamp_ms": origin.video_timestamp_ms,
        "scene_timestamp_ns": origin.scene_timestamp_ns,
        "frame_index": 0,
        "policy": (
            "Use video_timestamp.csv timestamp_ms for frame_index=0; validate the unique source "
            "scene_frames.csv frame 0 is written and video_available and cross-check its floor-ms "
            "timestamp. If video_timestamp.csv is absent, floor valid scene_frames.csv scene_timestamp_ns "
            "to milliseconds before converting back to ns."
        ),
    }
    return profile


def _resolve_ais_scene_origin(
    source_dir: Path,
    event_record_names: set[str],
    has_missing_event_record_name: bool = False,
) -> _AisSceneOrigin:
    scene_path = source_dir / "scene_frames.csv"
    scene_row, scene_error = _read_ais_scene_frame_zero(scene_path)
    if scene_error is not None:
        return _AisSceneOrigin(
            status="invalid_scene_frames",
            diagnostic=scene_error,
        )
    assert scene_row is not None
    scene_record_name = scene_row.get("record_name", "").strip()
    if has_missing_event_record_name or not event_record_names:
        return _AisSceneOrigin(
            status="event_record_name_missing",
            scene_timestamp_ns=_safe_decimal_int(scene_row.get("scene_timestamp_ns")),
            diagnostic=MarkerDiagnostic(
                severity="error",
                code="AIS_EVENTS_RECORD_NAME_MISSING",
                message=(
                    "Every non-empty AIS event row needs a record_name to validate it against "
                    "the original scene frame 0; no scene-relative event times were fabricated."
                ),
            ),
        )
    if event_record_names and (len(event_record_names) != 1 or scene_record_name not in event_record_names):
        return _AisSceneOrigin(
            status="record_name_mismatch",
            scene_timestamp_ns=_safe_decimal_int(scene_row.get("scene_timestamp_ns")),
            diagnostic=MarkerDiagnostic(
                severity="error",
                code="AIS_SCENE_ORIGIN_RECORD_MISMATCH",
                message=(
                    "AIS events.csv record_name does not uniquely match the validated scene_frames.csv "
                    "frame 0 record_name; no scene-relative event times were fabricated."
                ),
            ),
        )
    scene_ns = _safe_decimal_int(scene_row.get("scene_timestamp_ns"))
    if scene_ns is None or scene_ns < 0:
        return _AisSceneOrigin(
            status="invalid_scene_timestamp",
            diagnostic=MarkerDiagnostic(
                severity="error",
                code="AIS_SCENE_ORIGIN_INVALID",
                message="AIS scene_frames.csv frame 0 has an invalid scene_timestamp_ns value.",
            ),
        )

    video_path = source_dir / "video_timestamp.csv"
    if not video_path.exists():
        origin_ns = (scene_ns // 1_000_000) * 1_000_000
        return _AisSceneOrigin(
            status="resolved",
            source="scene_frames.csv.frame0.scene_timestamp_ns_floor_ms",
            origin_ns=origin_ns,
            scene_timestamp_ns=scene_ns,
        )

    video_ms, video_error = _read_ais_video_timestamp_frame_zero(video_path)
    if video_error is not None:
        return _AisSceneOrigin(status="invalid_video_timestamp", diagnostic=video_error)
    assert video_ms is not None
    scene_floor_ms = scene_ns // 1_000_000
    if video_ms != scene_floor_ms:
        return _AisSceneOrigin(
            status="conflicting_video_timestamp",
            video_timestamp_ms=video_ms,
            scene_timestamp_ns=scene_ns,
            diagnostic=MarkerDiagnostic(
                severity="error",
                code="AIS_SCENE_ORIGIN_CONFLICT",
                message=(
                    "Canonical video_timestamp.csv frame 0 does not match the floor-ms timestamp of "
                    "the validated scene_frames.csv frame 0; no scene-relative event times were fabricated."
                ),
            ),
        )
    return _AisSceneOrigin(
        status="resolved",
        source="video_timestamp.csv.frame0.timestamp_ms",
        origin_ns=video_ms * 1_000_000,
        video_timestamp_ms=video_ms,
        scene_timestamp_ns=scene_ns,
    )


def _read_ais_scene_frame_zero(path: Path) -> tuple[dict[str, str] | None, MarkerDiagnostic | None]:
    if not path.is_file():
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_SCENE_ORIGIN_MISSING",
            message="AIS events need source/scene_frames.csv to validate the original scene frame 0 anchor.",
        )
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            normalized_headers = [str(key or "").strip().casefold() for key in (reader.fieldnames or ())]
            headers = set(normalized_headers)
            if len(normalized_headers) != len(headers):
                return None, MarkerDiagnostic(
                    severity="error",
                    code="AIS_SCENE_ORIGIN_SCHEMA_INVALID",
                    message="AIS scene_frames.csv contains duplicate column names; frame 0 cannot be validated unambiguously.",
                )
            required = {"video_frame_index", "scene_timestamp_ns", "written", "video_available", "record_name"}
            if not required <= headers:
                return None, MarkerDiagnostic(
                    severity="error",
                    code="AIS_SCENE_ORIGIN_SCHEMA_INVALID",
                    message="AIS scene_frames.csv is missing frame 0 timestamp, recording identity, or availability fields.",
                )
            rows: list[dict[str, str]] = []
            for row in reader:
                normalized = {str(key or "").strip().casefold(): str(value or "") for key, value in row.items()}
                if not any(value.strip() for value in normalized.values()):
                    continue
                frame_index = _safe_decimal_int(normalized.get("video_frame_index"))
                if frame_index is None:
                    return None, MarkerDiagnostic(
                        severity="error",
                        code="AIS_SCENE_ORIGIN_FRAME_INDEX_INVALID",
                        message="AIS scene_frames.csv contains a non-integer video_frame_index; frame 0 uniqueness cannot be verified.",
                    )
                if frame_index == 0:
                    rows.append(normalized)
    except (OSError, UnicodeError, csv.Error) as error:
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_SCENE_ORIGIN_READ_FAILED",
            message=f"AIS scene_frames.csv could not be validated: {error}",
        )
    if len(rows) != 1:
        code = "AIS_SCENE_ORIGIN_FRAME0_DUPLICATE" if len(rows) > 1 else "AIS_SCENE_ORIGIN_FRAME0_MISSING"
        message = "AIS scene_frames.csv must contain exactly one video_frame_index=0 row."
        return None, MarkerDiagnostic(severity="error", code=code, message=message)
    row = rows[0]
    if not _ais_flag_true(row.get("written")) or not _ais_flag_true(row.get("video_available")):
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_SCENE_ORIGIN_FRAME0_UNAVAILABLE",
            message="AIS scene_frames.csv frame 0 must be marked written and video_available.",
        )
    if not row.get("record_name", "").strip():
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_SCENE_ORIGIN_RECORD_NAME_MISSING",
            message="AIS scene_frames.csv frame 0 has no record_name for recording identity validation.",
        )
    return row, None


def _read_ais_video_timestamp_frame_zero(path: Path) -> tuple[int | None, MarkerDiagnostic | None]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            normalized_headers = [str(key or "").strip().casefold() for key in (reader.fieldnames or ())]
            headers = set(normalized_headers)
            if len(normalized_headers) != len(headers):
                return None, MarkerDiagnostic(
                    severity="error",
                    code="AIS_VIDEO_TIMESTAMP_SCHEMA_INVALID",
                    message="AIS video_timestamp.csv contains duplicate column names; frame 0 cannot be validated unambiguously.",
                )
            if not {"timestamp", "frame_index"} <= headers:
                return None, MarkerDiagnostic(
                    severity="error",
                    code="AIS_VIDEO_TIMESTAMP_SCHEMA_INVALID",
                    message="AIS video_timestamp.csv must contain timestamp and frame_index columns.",
                )
            rows: list[dict[str, str]] = []
            for row in reader:
                normalized = {str(key or "").strip().casefold(): str(value or "") for key, value in row.items()}
                if not any(value.strip() for value in normalized.values()):
                    continue
                frame_index = _safe_decimal_int(normalized.get("frame_index"))
                if frame_index is None:
                    return None, MarkerDiagnostic(
                        severity="error",
                        code="AIS_VIDEO_TIMESTAMP_FRAME_INDEX_INVALID",
                        message="AIS video_timestamp.csv contains a non-integer frame_index; frame 0 uniqueness cannot be verified.",
                    )
                if frame_index == 0:
                    rows.append(normalized)
    except (OSError, UnicodeError, csv.Error) as error:
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_VIDEO_TIMESTAMP_READ_FAILED",
            message=f"AIS video_timestamp.csv could not be validated: {error}",
        )
    if len(rows) != 1:
        code = "AIS_VIDEO_TIMESTAMP_FRAME0_DUPLICATE" if len(rows) > 1 else "AIS_VIDEO_TIMESTAMP_FRAME0_MISSING"
        return None, MarkerDiagnostic(
            severity="error",
            code=code,
            message="AIS video_timestamp.csv must contain exactly one indexed frame 0 row.",
        )
    timestamp_ms = _safe_decimal_int(rows[0].get("timestamp"))
    if timestamp_ms is None or timestamp_ms < 0:
        return None, MarkerDiagnostic(
            severity="error",
            code="AIS_VIDEO_TIMESTAMP_VALUE_INVALID",
            message="AIS video_timestamp.csv frame 0 timestamp must be a non-negative integer millisecond value.",
        )
    return timestamp_ms, None


def _safe_decimal_int(value: Any) -> int | None:
    try:
        if value is None or not str(value).strip():
            return None
        return _to_int(value)
    except ValueError:
        return None


def _ais_flag_true(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "y"}


def _parse_json_payload(payload: bytes, profile: MarkerProfile, file_hash: str) -> ParsedMarkerFile:
    text = payload.decode(profile.encoding or "utf-8", errors="replace")
    if not text.strip():
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_ZERO_BYTE", message="Marker file is empty (no JSON document)."),),
            profile.snapshot(),
            file_hash,
        )
    try:
        document = json.loads(text)
    except ValueError as error:
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_JSON_UNPARSEABLE", message=f"JSON could not be parsed: {error}"),),
            profile.snapshot(),
            file_hash,
        )
    if isinstance(document, list) and not document:
        return ParsedMarkerFile(
            MarkerAvailability.EMPTY,
            (),
            (MarkerDiagnostic(severity="info", code="MARKER_EMPTY_TABLE", message="Marker file is a legal empty array."),),
            profile.snapshot(),
            file_hash,
        )
    if isinstance(document, list) and profile.json_fields:
        return _rows_from_json_items(document, profile, file_hash)
    reason = (
        "Non-empty JSON markers require an explicit field mapping profile."
        if isinstance(document, list)
        else "JSON marker root must be an array."
    )
    return ParsedMarkerFile(
        MarkerAvailability.INVALID,
        (),
        (MarkerDiagnostic(severity="error", code="MARKER_JSON_REQUIRES_PROFILE", message=reason),),
        profile.snapshot(),
        file_hash,
    )


def _rows_from_json_items(items: list[Any], profile: MarkerProfile, file_hash: str) -> ParsedMarkerFile:
    rows: list[dict[str, Any]] = []
    diagnostics: list[MarkerDiagnostic] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            diagnostics.append(MarkerDiagnostic(severity="error", code="MARKER_ROW_INVALID", message=f"Row {index} is not a JSON object.", row_index=index))
            continue
        mapped = {
            canonical: item.get(raw_key)
            for canonical, raw_key in profile.json_fields.items()
        }
        row = _normalize_row(mapped, profile, file_hash, index, diagnostics)
        if row is not None:
            rows.append(row)
    availability = _availability_for(len(rows), diagnostics)
    return ParsedMarkerFile(availability, tuple(rows), tuple(diagnostics), profile.snapshot(), file_hash)


def _parse_csv_payload(payload: bytes, profile: MarkerProfile, file_hash: str) -> ParsedMarkerFile:
    if not payload.strip():
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_ZERO_BYTE", message="Marker file is empty (no header row)."),),
            profile.snapshot(),
            file_hash,
        )
    try:
        text = payload.decode(profile.encoding or "utf-8-sig", errors="replace")
    except LookupError:
        text = payload.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text), delimiter=profile.delimiter or ",")
    try:
        header = next(reader)
    except StopIteration:
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (MarkerDiagnostic(severity="error", code="MARKER_NO_HEADER", message="Marker CSV has no header row."),),
            profile.snapshot(),
            file_hash,
        )
    header = [item.strip() for item in header]
    if _is_eye_event_table(header):
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_EYE_EVENT_SCHEMA_REJECTED",
                    message="File matches an eye-movement event schema; it is not an experiment marker table.",
                ),
            ),
            profile.snapshot(),
            file_hash,
        )
    resolved = _resolve_columns(header, profile)
    if "marker_code" not in resolved:
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_CODE_COLUMN_MISSING",
                    message="No marker_code column found; configure the profile column mapping.",
                ),
            ),
            profile.snapshot(),
            file_hash,
        )
    if "timestamp" not in resolved and "frame_idx" not in resolved:
        return ParsedMarkerFile(
            MarkerAvailability.INVALID,
            (),
            (
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_LOCATION_COLUMN_MISSING",
                    message="Markers need a timestamp or frame_idx column after profile mapping.",
                ),
            ),
            profile.snapshot(),
            file_hash,
        )
    rows: list[dict[str, Any]] = []
    diagnostics: list[MarkerDiagnostic] = []
    for index, raw_row in enumerate(reader):
        if not any(cell.strip() for cell in raw_row):
            continue
        item = {
            canonical: raw_row[position] if position < len(raw_row) else None
            for canonical, position in resolved.items()
        }
        row = _normalize_row(item, profile, file_hash, index, diagnostics)
        if row is not None:
            rows.append(row)
    availability = _availability_for(len(rows), diagnostics)
    return ParsedMarkerFile(availability, tuple(rows), tuple(diagnostics), profile.snapshot(), file_hash)


def _resolve_columns(header: list[str], profile: MarkerProfile) -> dict[str, int]:
    """Map canonical columns to header positions using the explicit profile."""

    lowered = {name.casefold(): position for position, name in enumerate(header)}
    resolved: dict[str, int] = {}
    for canonical, raw_name in profile.column_map.items():
        position = lowered.get(str(raw_name).strip().casefold())
        if position is not None:
            resolved[canonical] = position
    # Unmapped canonical names fall back to their own name as the header.
    for canonical in ("marker_code", "timestamp", "frame_idx", "marker_label", "pair_key", "note"):
        if canonical not in resolved:
            position = lowered.get(canonical)
            if position is not None:
                resolved[canonical] = position
    return resolved


def _normalize_row(
    item: dict[str, Any],
    profile: MarkerProfile,
    file_hash: str,
    row_index: int,
    diagnostics: list[MarkerDiagnostic],
) -> dict[str, Any] | None:
    from headgaze_v01.domain.ids import new_ulid

    raw_code = item.get("marker_code")
    code = str(raw_value_or(raw_code, "")).strip()
    if profile.case_insensitive_codes:
        code = code.casefold()
    if not code:
        diagnostics.append(
            MarkerDiagnostic(
                severity="error",
                code="MARKER_ROW_CODE_MISSING",
                message=f"Row {row_index + 1} has an empty marker_code.",
                row_index=row_index,
            )
        )
        return None
    frame_idx = None
    timestamp_us = None
    raw_time = raw_value_or(item.get("timestamp"), None)
    if raw_value_or(item.get("frame_idx"), None) is not None:
        try:
            frame_idx = _to_int(item.get("frame_idx"))
            if frame_idx < 0:
                raise ValueError("negative frame index")
        except ValueError as error:
            diagnostics.append(
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_ROW_FRAME_INVALID",
                    message=f"Row {row_index + 1} has an invalid frame_idx: {error}",
                    row_index=row_index,
                )
            )
            return None
    if raw_time is not None and str(raw_time).strip() != "":
        unit = _TIME_UNITS_US.get((profile.time_unit or "ms").casefold())
        if unit is None:
            diagnostics.append(
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_UNIT_UNSUPPORTED",
                    message=f"Profile time unit '{profile.time_unit}' is not one of s/ms/us/ns.",
                    row_index=row_index,
                )
            )
            return None
        try:
            raw_int = _to_int(raw_time)
        except ValueError as error:
            diagnostics.append(
                MarkerDiagnostic(
                    severity="error",
                    code="MARKER_ROW_TIME_INVALID",
                    message=f"Row {row_index + 1} has a non-integer time value: {error}",
                    row_index=row_index,
                )
            )
            return None
        if unit == 0:
            if raw_int % 1_000 != 0:
                diagnostics.append(
                    MarkerDiagnostic(
                        severity="error",
                        code="MARKER_ROW_TIME_PRECISION",
                        message=f"Row {row_index + 1} nanosecond value is not a whole microsecond.",
                        row_index=row_index,
                    )
                )
                return None
            scaled = raw_int // 1_000
        else:
            scaled = raw_int * unit
        if profile.clock_domain == MarkerClockDomain.SOURCE_RELATIVE.value:
            timestamp_us = scaled
        elif frame_idx is None:
            # Device/UTC clocks need an anchor before they are
            # source-relative; keep the raw value and let the projection
            # step resolve it.  (UTC additionally requires an explicit
            # timezone anchor in the profile snapshot.)
            timestamp_us = None
        raw_unit = profile.time_unit
    else:
        raw_unit = None
        raw_time = None
    return {
        "marker_id": f"em_{new_ulid()[:12]}",
        "marker_code": code,
        "marker_label": str(raw_value_or(item.get("marker_label"), "") or ""),
        "project_id": "",
        "recording_id": "",
        "origin": "import",
        "source_file_sha256": file_hash,
        "source_row_index": row_index,
        "raw_time_value": str(raw_time) if raw_time is not None else None,
        "raw_time_unit": raw_unit,
        "raw_clock_domain": profile.clock_domain if raw_time is not None else None,
        "reference_analysis_source_id": "original_scene",
        "frame_idx": frame_idx,
        "source_relative_time_us": timestamp_us,
        "pair_key": str(raw_value_or(item.get("pair_key"), "") or ""),
        "note": str(raw_value_or(item.get("note"), "") or ""),
        "supersedes_marker_id": None,
        "tombstone": False,
        "created_at_utc": "",
    }


def _availability_for(valid_rows: int, diagnostics: list[MarkerDiagnostic]) -> MarkerAvailability:
    has_errors = any(item.severity == "error" for item in diagnostics)
    if has_errors and valid_rows:
        return MarkerAvailability.PARTIAL
    if has_errors:
        return MarkerAvailability.INVALID
    if valid_rows:
        return MarkerAvailability.READY
    return MarkerAvailability.EMPTY


def raw_value_or(value: Any, fallback: Any) -> Any:
    return value if value is not None else fallback
