"""Convert a bound stream file into the standard columns the analysis reads (B2).

Every device writes GPS, IMU and marker tables with its own column names and
units. A :class:`StreamProfile` says which source column is which standard
field and in what unit. :func:`suggest_profile` proposes one from the header
and the values (rules only, no model); the user can change every choice.
:func:`convert_stream` then writes a standard CSV that readers can use without
knowing the device.

Times stay on the file's own clock here, as integer nanoseconds in
``t_source_ns`` (ISO date-times become Unix nanoseconds). Placing them on the
recording timeline is the clock alignment step (B3).

Reading reuses the custom device import readers (encoding, delimiter, decimal
comma, jsonl), so a file that X1 can read can be bound here too.
"""

from __future__ import annotations

import csv
import json
import math
import re
import shutil
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.custom_import.readers import iter_records
from headgaze_v01.application.custom_import.rule import TableReader
from headgaze_v01.application.custom_import.sniffing import ColumnStats, SniffedTable, sniff_table
from headgaze_v01.application.custom_import.transforms import parse_finite_float
from headgaze_v01.application.stream_bindings import (
    STREAM_GPS,
    STREAM_IMU,
    STREAM_MARKERS,
)
from headgaze_v01.domain.validation import utc_now_iso

if TYPE_CHECKING:
    from headgaze_v01.application.stream_alignment import ClockAlignment, RecordingTimeline, SessionMapping

PROFILE_VERSION = 1
SESSION_COLUMN = "t_session_us"
STANDARD_DIR = "derived/streams"
REPORT_FILE = "conversion.json"

TimeUnit = Literal["s", "ms", "us", "ns", "iso"]
_TIME_NS = {"s": 1_000_000_000, "ms": 1_000_000, "us": 1_000, "ns": 1}


# ------------------------------------------------------------ standard fields


@dataclass(frozen=True)
class StandardField:
    """One standard column of a stream: its output name and allowed units."""

    key: str
    column: str
    required: bool
    # Unit -> factor to the output unit. Empty: no unit choice (text, degrees).
    units: dict[str, float] = field(default_factory=dict)
    kind: Literal["time", "number", "text"] = "number"


def _time_field() -> StandardField:
    return StandardField("time", "t_source_ns", True, {u: 1.0 for u in ("s", "ms", "us", "ns", "iso")}, "time")


_DEG_PER_RAD = 180.0 / math.pi
_G = 9.80665

STREAM_FIELDS: dict[str, tuple[StandardField, ...]] = {
    STREAM_GPS: (
        _time_field(),
        StandardField("latitude", "latitude_deg", True),
        StandardField("longitude", "longitude_deg", True),
        StandardField("speed", "speed_mps", False, {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "knots": 0.514444}),
        StandardField("bearing", "bearing_deg", False),
        StandardField("altitude", "altitude_m", False),
        StandardField("accuracy", "accuracy_m", False),
    ),
    STREAM_IMU: (
        _time_field(),
        *(StandardField(f"gyro_{a}", f"gyro_{a}_deg_s", True, {"deg/s": 1.0, "rad/s": _DEG_PER_RAD}) for a in "xyz"),
        *(StandardField(f"accel_{a}", f"accel_{a}_m_s2", False, {"m/s2": 1.0, "g": _G}) for a in "xyz"),
    ),
    STREAM_MARKERS: (
        _time_field(),
        StandardField("label", "label", True, kind="text"),
        StandardField("duration", "duration_ms", False, {"s": 1000.0, "ms": 1.0, "us": 0.001}),
    ),
}
STANDARD_FILE_NAMES = {STREAM_GPS: "gps.csv", STREAM_IMU: "imu.csv", STREAM_MARKERS: "markers.csv"}


def stream_fields(role: str) -> tuple[StandardField, ...]:
    try:
        return STREAM_FIELDS[role]
    except KeyError as error:
        raise CustomImportError("unknown_stream", f"'{role}' has no table to convert.") from error


# ---------------------------------------------------------------- profile


class StreamProfile(BaseModel):
    """How to read one bound file: stored in the binding's ``profile``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = PROFILE_VERSION
    reader: TableReader
    # standard field key -> source column
    columns: dict[str, str] = Field(default_factory=dict)
    # standard field key -> unit (only for fields with a unit choice)
    units: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class ProfileIssue:
    code: str  # field_missing | column_missing | unit_missing | unit_unknown
    field: str


def check_profile(role: str, profile: StreamProfile, columns: list[str] | None = None) -> list[ProfileIssue]:
    """Problems that stop a conversion; an empty list means it can run."""
    issues: list[ProfileIssue] = []
    known = set(columns) if columns is not None else None
    for spec in stream_fields(role):
        source = profile.columns.get(spec.key)
        if not source:
            if spec.required:
                issues.append(ProfileIssue("field_missing", spec.key))
            continue
        if known is not None and source not in known:
            issues.append(ProfileIssue("column_missing", spec.key))
        if spec.units:
            unit = profile.units.get(spec.key)
            if not unit:
                issues.append(ProfileIssue("unit_missing", spec.key))
            elif unit not in spec.units:
                issues.append(ProfileIssue("unit_unknown", spec.key))
    return issues


# ------------------------------------------------------------- suggestions

# Header words per field, matched against the normalised header tokens.
_NAME_HINTS: dict[str, tuple[str, ...]] = {
    "time": ("timestamp", "time", "datetime", "ts", "utc", "unix", "epoch", "t"),
    "latitude": ("latitude", "lat"),
    "longitude": ("longitude", "lon", "lng", "long"),
    "speed": ("speed", "velocity", "spd"),
    "bearing": ("bearing", "heading", "course", "direction"),
    "altitude": ("altitude", "alt", "elevation", "height"),
    "accuracy": ("accuracy", "acc", "hacc", "error", "precision"),
    "label": ("label", "marker", "event", "name", "message", "annotation", "tag", "trigger", "text", "type"),
    "duration": ("duration", "dur", "length"),
}
_GYRO_WORDS = ("gyro", "gyr", "gyroscope", "angular", "rot", "rotation")
_ACCEL_WORDS = ("accel", "acc", "acceleration", "accelerometer", "acc_", "linear")
_UNIT_HINTS: tuple[tuple[str, str], ...] = (
    (r"\bns\b|nanosec", "ns"), (r"\bus\b|µs|microsec", "us"), (r"\bms\b|millisec", "ms"),
    (r"\bsec\b|\bs\b|seconds?", "s"),
    (r"rad\s*/\s*s|\brad\b", "rad/s"), (r"deg\s*/\s*s|\bdps\b|°/s", "deg/s"),
    (r"km\s*/\s*h|kmh|kph", "km/h"), (r"\bmph\b", "mph"), (r"knots?|\bkn\b|\bkt\b", "knots"),
    (r"m\s*/\s*s\s*\^?\s*2|\bmps2\b", "m/s2"), (r"\bm\s*/\s*s\b|\bmps\b", "m/s"),
    (r"\bg\b", "g"),
)
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
# Typical sample rate range (Hz) for a stream on a relative clock.
_RATE_RANGE = {STREAM_GPS: (0.1, 50.0), STREAM_IMU: (20.0, 2000.0)}


def _tokens(header: str) -> tuple[str, ...]:
    text = header.casefold()
    return tuple(token for token in re.split(r"[^a-z0-9]+", text) if token)


def _header_unit(header: str) -> list[str]:
    # "gyro_x_rad_s" reads as "gyro/x/rad/s", so separators act as unit slashes.
    text = header.casefold().replace("_", "/")
    return [unit for pattern, unit in _UNIT_HINTS if re.search(pattern, text)]


def _axis(tokens: tuple[str, ...], header: str) -> str | None:
    for axis in "xyz":
        if axis in tokens or any(token.endswith(axis) and len(token) <= 5 for token in tokens):
            return axis
    tail = header.strip().casefold()[-1:]
    return tail if tail in "xyz" else None


def guess_stream_time_unit(role: str, column: ColumnStats, samples: list[str]) -> TimeUnit | None:
    """The time unit that makes this column plausible, or None when unsure."""
    texts = [value for value in samples if value.strip()]
    if texts and all(_ISO_RE.match(value.strip()) for value in texts[:20]):
        return "iso"
    if column.inferred_type not in ("int", "float") or column.max is None:
        return None
    # Unix clocks give the unit by size: 2001-2100 in each unit.
    size = abs(column.max)
    for unit, (low, high) in {"s": (1e9, 4.2e9), "ms": (1e12, 4.2e12), "us": (1e15, 4.2e15), "ns": (1e18, 4.2e18)}.items():
        if low <= size <= high:
            return unit  # type: ignore[return-value]
    rate_range = _RATE_RANGE.get(role)
    if rate_range is None or not column.median_step:
        return None
    fits = [
        unit for unit, factor in _TIME_NS.items()
        if rate_range[0] <= 1e9 / (column.median_step * factor) <= rate_range[1]
    ]
    return fits[0] if len(fits) == 1 else None  # type: ignore[return-value]


def _match_score(spec: StandardField, header: str) -> int:
    """2 = the header names this field, 1 = it mentions it, 0 = no."""
    tokens = _tokens(header)
    if spec.key.startswith(("gyro_", "accel_")):
        words = _GYRO_WORDS if spec.key.startswith("gyro_") else _ACCEL_WORDS
        mentions = any(token.startswith(words) for token in tokens)
        if not mentions or _axis(tokens, header) != spec.key[-1]:
            return 0
        return 2
    hints = _NAME_HINTS.get(spec.key, ())
    if tokens and tokens[0] in hints and len(tokens) <= 3:
        return 2
    if any(token in hints for token in tokens):
        return 1
    return 0


def _time_by_unit(spec: StandardField, column: ColumnStats) -> int:
    """1 when a time field's header only names a time unit ("imu_ns") and values rise."""
    if spec.kind != "time" or not column.monotonic_non_decreasing:
        return 0
    return 1 if any(unit in _TIME_NS for unit in _header_unit(column.name)) else 0


def _value_fits(spec: StandardField, column: ColumnStats) -> bool:
    numeric = column.inferred_type in ("int", "float")
    if spec.kind == "text":
        return column.inferred_type in ("text", "int") and column.non_empty_ratio > 0
    if spec.kind == "time":
        return numeric or column.inferred_type == "text"
    if not numeric:
        return False
    if spec.key == "latitude":
        return column.min is not None and -90 <= column.min and (column.max or 0) <= 90
    if spec.key == "longitude":
        return column.min is not None and -180 <= column.min and (column.max or 0) <= 180
    return True


@dataclass(frozen=True)
class FieldSuggestion:
    column: str | None
    unit: str | None
    # high: header names it and the unit is clear; medium: one of the two; low: nothing found.
    confidence: Literal["high", "medium", "low"]


@dataclass(frozen=True)
class ProfileSuggestion:
    profile: StreamProfile
    fields: dict[str, FieldSuggestion]
    table: SniffedTable


def sniff_stream_file(path: Path) -> SniffedTable:
    """Read the header and the first rows of a file anywhere on disk."""
    path = Path(path)
    return sniff_table(path.parent, path.name)


def suggest_profile(role: str, table: SniffedTable) -> ProfileSuggestion:
    """Guess each standard field from the header and values. Never reads the model."""
    by_name = {column.name: column for column in table.columns}
    used: set[str] = set()
    columns: dict[str, str] = {}
    units: dict[str, str] = {}
    fields: dict[str, FieldSuggestion] = {}
    for spec in stream_fields(role):
        ranked = sorted(
            (
                (_match_score(spec, name) or _time_by_unit(spec, by_name[name]), index, name)
                for index, name in enumerate(by_name)
                if name not in used and _value_fits(spec, by_name[name])
            ),
            key=lambda item: (-item[0], item[1]),
        )
        best = next((name for score, _i, name in ranked if score > 0), None)
        score = ranked[0][0] if ranked and best is not None else 0
        if best is None:
            fields[spec.key] = FieldSuggestion(None, None, "low")
            continue
        used.add(best)
        columns[spec.key] = best
        unit: str | None = None
        if spec.kind == "time":
            samples = [record.get(best, "") for record in table.sample_records]
            hinted = [u for u in _header_unit(best) if u in _TIME_NS]
            unit = hinted[0] if hinted else guess_stream_time_unit(role, by_name[best], samples)
        elif spec.units:
            hinted = [u for u in _header_unit(best) if u in spec.units]
            unit = hinted[0] if hinted else None
            if unit is None and len(spec.units) and spec.key.startswith("gyro_"):
                column = by_name[best]
                # Head rotation rarely passes 10 rad/s; larger peaks mean deg/s.
                peak = max(abs(column.min or 0.0), abs(column.max or 0.0))
                unit = "deg/s" if peak > 12.0 else None
        if unit:
            units[spec.key] = unit
        clear_unit = unit is not None or not spec.units and spec.kind != "time"
        confidence = "high" if score == 2 and clear_unit else "medium" if score == 2 or clear_unit else "low"
        fields[spec.key] = FieldSuggestion(best, unit, confidence)
    profile = StreamProfile(reader=table.reader, columns=columns, units=units)
    return ProfileSuggestion(profile=profile, fields=fields, table=table)


# --------------------------------------------------------------- conversion


def parse_time_ns(raw: str | None, unit: str) -> int | None:
    """A raw time value as integer nanoseconds on the file's own clock."""
    text = (raw or "").strip()
    if not text:
        return None
    if unit == "iso":
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        delta = moment - epoch
        return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
    factor = _TIME_NS.get(unit)
    if factor is None:
        return None
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text) * factor
    number = parse_finite_float(text)
    return None if number is None else int(round(number * factor))


@dataclass(frozen=True)
class ConversionReport:
    rows_read: int
    rows_written: int
    # reason -> rows skipped for it: no_time | bad_value | no_fix | no_label
    skipped: dict[str, int]
    t_first_ns: int | None
    t_last_ns: int | None
    median_step_ns: float | None
    out_of_order: int
    naive_iso_times: bool
    # Filled only when a SessionMapping was given.
    rows_in_recording: int | None = None
    session_first_us: int | None = None
    session_last_us: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "rows_read": self.rows_read,
            "rows_written": self.rows_written,
            "skipped": dict(self.skipped),
            "t_first_ns": self.t_first_ns,
            "t_last_ns": self.t_last_ns,
            "median_step_ns": self.median_step_ns,
            "out_of_order": self.out_of_order,
            "naive_iso_times": self.naive_iso_times,
            "rows_in_recording": self.rows_in_recording,
            "session_first_us": self.session_first_us,
            "session_last_us": self.session_last_us,
        }


def _convert_row(role: str, record: dict[str, str], profile: StreamProfile) -> tuple[list[object] | None, str | None]:
    row: list[object] = []
    for spec in stream_fields(role):
        source = profile.columns.get(spec.key)
        raw = record.get(source, "") if source else ""
        if spec.kind == "time":
            value = parse_time_ns(raw, profile.units.get("time", ""))
            if value is None:
                return None, "no_time"
            row.append(value)
        elif spec.kind == "text":
            label = str(raw or "").strip()
            if spec.required and not label:
                return None, "no_label"
            row.append(label)
        else:
            number = parse_finite_float(raw)
            if number is None:
                if spec.required:
                    return None, "bad_value"
                row.append("")
                continue
            factor = spec.units.get(profile.units.get(spec.key, ""), 1.0) if spec.units else 1.0
            row.append(number * factor)
    if role == STREAM_GPS:
        lat, lon = row[1], row[2]
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):  # type: ignore[operator]
            return None, "bad_value"
        if lat == 0 and lon == 0:
            return None, "no_fix"
    return row, None


def convert_stream(
    role: str,
    source_path: Path,
    profile: StreamProfile,
    out_path: Path,
    *,
    max_rows: int | None = None,
    session: "SessionMapping | None" = None,
) -> ConversionReport:
    """Write the standard CSV for ``role`` and report what was kept and skipped.

    ``max_rows`` limits the rows read, for a quick check before binding.
    With ``session`` a last column ``t_session_us`` places each row on the
    recording timeline, and the report counts the rows inside the recording.
    Raises :class:`CustomImportError` when the profile is incomplete or the
    file cannot be read.
    """
    issues = check_profile(role, profile)
    if issues:
        raise CustomImportError(
            "profile_incomplete",
            f"The {role} column choice is incomplete.",
            {"fields": ",".join(f"{issue.field}:{issue.code}" for issue in issues)},
        )
    specs = stream_fields(role)
    skipped: dict[str, int] = {}
    times: list[int] = []
    rows_read = 0
    inside = 0
    session_times: list[int] = []
    out_of_order = 0
    naive_iso = False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp = out_path.with_name(out_path.name + ".part")
    try:
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([spec.column for spec in specs] + ([SESSION_COLUMN] if session else []))
            for record in iter_records(Path(source_path), profile.reader, max_records=max_rows):
                rows_read += 1
                row, reason = _convert_row(role, record, profile)
                if row is None:
                    skipped[reason or "bad_value"] = skipped.get(reason or "bad_value", 0) + 1
                    continue
                t_ns = int(row[0])  # type: ignore[arg-type]
                if times and t_ns < times[-1]:
                    out_of_order += 1
                if not naive_iso and profile.units.get("time") == "iso":
                    raw_time = record.get(profile.columns["time"], "").strip()
                    naive_iso = not re.search(r"(Z|[+-]\d{2}:?\d{2})$", raw_time)
                times.append(t_ns)
                if session is not None:
                    t_session = session(t_ns)
                    session_times.append(t_session)
                    inside += session.inside(t_session)
                    row.append(t_session)
                writer.writerow(row)
        temp.replace(out_path)
    finally:
        temp.unlink(missing_ok=True)
    steps = [b - a for a, b in zip(times, times[1:]) if b > a]
    return ConversionReport(
        rows_read=rows_read,
        rows_written=len(times),
        skipped=skipped,
        t_first_ns=min(times) if times else None,
        t_last_ns=max(times) if times else None,
        median_step_ns=float(statistics.median(steps)) if steps else None,
        out_of_order=out_of_order,
        naive_iso_times=naive_iso,
        rows_in_recording=inside if session is not None else None,
        session_first_us=min(session_times) if session_times else None,
        session_last_us=max(session_times) if session_times else None,
    )


def write_standard_copy(
    recording_dir: Path,
    role: str,
    source_path: Path,
    profile: StreamProfile,
    alignment: "ClockAlignment | None" = None,
    timeline: "RecordingTimeline | None" = None,
) -> tuple[str, ConversionReport]:
    """Convert into a new ``derived/streams/<role>/r<n>/`` folder of the recording.

    Returns the recording-relative POSIX path of the standard CSV. Earlier
    revisions stay until the binding service removes them, so results made
    from them keep their input. ``conversion.json`` is written last and marks
    the revision complete.
    """
    stream_fields(role)
    base = Path(recording_dir) / STANDARD_DIR / role
    base.mkdir(parents=True, exist_ok=True)
    numbers = [int(entry.name[1:]) for entry in base.iterdir() if re.fullmatch(r"r\d+", entry.name)]
    revision = base / f"r{max(numbers, default=0) + 1}"
    revision.mkdir()
    out_path = revision / STANDARD_FILE_NAMES[role]
    try:
        # Imported here: stream_alignment imports this module.
        from headgaze_v01.application.stream_alignment import SessionMapping, check_alignment

        session = SessionMapping(alignment, timeline) if alignment and timeline else None
        report = convert_stream(role, Path(source_path), profile, out_path, session=session)
    except BaseException:
        shutil.rmtree(revision, ignore_errors=True)
        raise
    (revision / REPORT_FILE).write_text(
        json.dumps(
            {
                "role": role,
                "source_file": Path(source_path).name,
                "profile": profile.model_dump(mode="json"),
                "report": report.to_dict(),
                "alignment": alignment.model_dump(mode="json") if alignment else None,
                "check": (
                    check_alignment(role, report, timeline, alignment).to_dict()
                    if alignment and timeline
                    else None
                ),
                "converted_at_utc": utc_now_iso(),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return out_path.relative_to(Path(recording_dir)).as_posix(), report


__all__ = [
    "STANDARD_FILE_NAMES",
    "STREAM_FIELDS",
    "ConversionReport",
    "FieldSuggestion",
    "ProfileIssue",
    "ProfileSuggestion",
    "StandardField",
    "StreamProfile",
    "check_profile",
    "convert_stream",
    "guess_stream_time_unit",
    "parse_time_ns",
    "sniff_stream_file",
    "stream_fields",
    "suggest_profile",
    "write_standard_copy",
]
