"""Declarative custom-import rule models (``hmet-custom-import/1``).

A rule says how to turn an unknown device's recording folder into the two
canonical CSV files that the shared gaze converter reads. It is pure data:
enum choices and file patterns only, no code. A small local model may draft
it, so the validators below reject anything outside the schema.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from headgaze_v01.application.custom_import.errors import CustomImportError

SCHEMA_VERSION = "hmet-custom-import/1"

TimeUnit = Literal["s", "ms", "us", "ns"]
CoordinateSpace = Literal["px", "normalized_top_left", "normalized_bottom_left"]

_STRICT = ConfigDict(extra="forbid", frozen=True)

_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_ADAPTER_ID = re.compile(r"^custom_[a-z0-9]{8}$")


def _check_pattern(value: str) -> str:
    """Reject absolute, drive-qualified, backslashed or parent-escaping patterns."""
    if "\\" in value:
        raise ValueError("path patterns use '/' separators, not backslashes")
    if value.startswith("/") or _DRIVE_PREFIX.match(value):
        raise ValueError("path patterns must be relative to the recording folder")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ValueError("path patterns must not contain empty, '.' or '..' segments")
    return value


def _check_utc_iso(value: str) -> str:
    """Accept an ISO 8601 timestamp that is explicitly UTC."""
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("must be an ISO 8601 timestamp, e.g. 2026-12-06T10:00:00Z") from exc
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        raise ValueError("must be an ISO 8601 timestamp in UTC")
    return text


Pattern = Annotated[
    str,
    StringConstraints(min_length=1, max_length=200),
    AfterValidator(_check_pattern),
]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
SourceName = Annotated[str, StringConstraints(min_length=1, max_length=200)]
UtcTimestamp = Annotated[str, AfterValidator(_check_utc_iso)]


class RecordFilter(BaseModel):
    """Keep only jsonl records whose flattened ``path`` equals ``equals``."""

    model_config = _STRICT

    path: SourceName
    equals: str | int | float | bool


class TableReader(BaseModel):
    """How to read one table-like file (csv or jsonl, optionally gzipped)."""

    model_config = _STRICT

    format: Literal["csv", "jsonl"]
    compression: Literal["auto", "none", "gzip"] = "auto"
    # csv only
    delimiter: Literal[",", "\t", ";", "|"] = ","
    encoding: Literal["utf-8", "utf-8-sig", "gbk", "latin-1"] = "utf-8-sig"
    header_line: int = Field(default=0, ge=0, le=100)
    comment_prefix: Annotated[str, StringConstraints(min_length=1, max_length=3)] | None = None
    decimal: Literal[".", ","] = "."
    # jsonl only
    record_filter: RecordFilter | None = None

    @model_validator(mode="after")
    def _format_specific_fields(self) -> TableReader:
        if self.format == "csv":
            if self.record_filter is not None:
                raise ValueError("record_filter applies to jsonl readers only")
        else:
            csv_only_set = (
                self.delimiter != ","
                or self.header_line != 0
                or self.comment_prefix is not None
                or self.decimal != "."
            )
            if csv_only_set:
                raise ValueError(
                    "delimiter, header_line, comment_prefix and decimal apply to csv readers only"
                )
        return self


class FilePattern(BaseModel):
    """A glob relative to the recording folder plus an optional table reader."""

    model_config = _STRICT

    pattern: Pattern
    reader: TableReader | None = None


class TimeField(BaseModel):
    model_config = _STRICT

    source: SourceName
    unit: TimeUnit


class GazePoint(BaseModel):
    model_config = _STRICT

    x: SourceName
    y: SourceName
    space: CoordinateSpace


class Validity(BaseModel):
    """How a gaze row is marked valid.

    ``flag``: raw value in ``valid_values`` (compared after strip).
    ``threshold``: float(raw) >= ``min_value``.
    ``point_present``: valid whenever the gaze point parses.
    """

    model_config = _STRICT

    kind: Literal["flag", "threshold", "point_present"]
    source: SourceName | None = None
    valid_values: list[Annotated[str, StringConstraints(max_length=40)]] = Field(
        default_factory=list, max_length=16
    )
    min_value: float | None = None

    @model_validator(mode="after")
    def _kind_fields(self) -> Validity:
        if self.kind == "point_present":
            if self.source is not None or self.valid_values or self.min_value is not None:
                raise ValueError(
                    "validity kind 'point_present' takes no source, valid_values or min_value"
                )
        elif self.kind == "flag":
            if not self.source:
                raise ValueError("validity kind 'flag' needs a source column")
            if not self.valid_values:
                raise ValueError("validity kind 'flag' needs at least one valid_values entry")
            if self.min_value is not None:
                raise ValueError("validity kind 'flag' does not use min_value")
        else:
            if not self.source:
                raise ValueError("validity kind 'threshold' needs a source column")
            if self.min_value is None:
                raise ValueError("validity kind 'threshold' needs min_value")
            if self.valid_values:
                raise ValueError("validity kind 'threshold' does not use valid_values")
        return self


class PupilField(BaseModel):
    model_config = _STRICT

    source: SourceName
    unit: Literal["mm"]


class FrameTimes(BaseModel):
    """Where frame times come from: a table file or the video container."""

    model_config = _STRICT

    kind: Literal["file", "video_container"]
    file: FilePattern | None = None
    timestamp: TimeField | None = None
    container_origin: Literal["gaze_zero", "first_gaze_sample"] = "gaze_zero"

    @model_validator(mode="after")
    def _kind_fields(self) -> FrameTimes:
        if self.kind == "file":
            if self.file is None or self.file.reader is None:
                raise ValueError("frame_times kind 'file' needs a file pattern with a table reader")
            if self.timestamp is None:
                raise ValueError("frame_times kind 'file' needs a timestamp field")
        else:
            if self.file is not None or self.timestamp is not None:
                raise ValueError("frame_times kind 'video_container' takes no file or timestamp")
        return self


class Mappings(BaseModel):
    model_config = _STRICT

    timestamp: TimeField
    gaze: GazePoint
    validity: Validity = Field(default_factory=lambda: Validity(kind="point_present"))
    left_pupil: PupilField | None = None
    right_pupil: PupilField | None = None


class CustomImportRule(BaseModel):
    """One custom device import rule as stored in the project."""

    model_config = _STRICT

    schema_version: Literal["hmet-custom-import/1"]
    adapter_id: Annotated[str, StringConstraints(pattern=r"^custom_[a-z0-9]{8}$")]
    display_name: ShortText
    vendor_name: ShortText
    model_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    rule_version: int = Field(default=1, ge=1)
    created_at: UtcTimestamp
    updated_at: UtcTimestamp
    generated_by: Literal["assistant_and_user", "user"] = "user"
    gaze_file: FilePattern
    scene_video: FilePattern
    frame_times: FrameTimes
    mappings: Mappings
    optional_files: list[Pattern] = Field(default_factory=list, max_length=32)
    ignored_fields: list[SourceName] = Field(default_factory=list, max_length=64)

    @field_validator("adapter_id")
    @classmethod
    def _adapter_id_format(cls, value: str) -> str:
        if not _ADAPTER_ID.match(value):
            raise ValueError("adapter_id must look like custom_xxxxxxxx (8 lowercase letters or digits)")
        return value

    @model_validator(mode="after")
    def _cross_field_rules(self) -> CustomImportRule:
        if self.gaze_file.reader is None:
            raise ValueError("gaze_file needs a table reader")
        if self.scene_video.reader is not None:
            raise ValueError("scene_video must not have a table reader (it is a video)")
        return self


def new_adapter_id() -> str:
    """Return a fresh ``custom_xxxxxxxx`` adapter id."""
    return f"custom_{secrets.token_hex(4)}"


def parse_rule(data: Any) -> CustomImportRule:
    """Validate a decoded JSON object as a rule, raising CustomImportError."""
    try:
        return CustomImportRule.model_validate(data)
    except ValidationError as exc:
        errors = [
            {"loc": ".".join(str(part) for part in err["loc"]), "msg": err["msg"]}
            for err in exc.errors()
        ]
        summary = "; ".join(f"{err['loc'] or '(root)'}: {err['msg']}" for err in errors)
        raise CustomImportError(
            "rule_invalid", f"Rule validation failed: {summary}", {"errors": errors}
        ) from exc


def load_rule(path: Path) -> CustomImportRule:
    """Read and validate a rule JSON file."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise CustomImportError(
            "rule_unreadable", f"Cannot read rule file: {exc}", {"path": str(path)}
        ) from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CustomImportError("rule_not_json", f"Rule file is not JSON: {exc}") from exc
    return parse_rule(data)


def dump_rule(rule: CustomImportRule) -> str:
    """Serialise a rule as JSON with sorted keys and two-space indent."""
    payload = rule.model_dump(mode="json")
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def rule_json_schema() -> dict[str, Any]:
    """JSON Schema of the rule document (for documentation and LLM prompts)."""
    return CustomImportRule.model_json_schema()
