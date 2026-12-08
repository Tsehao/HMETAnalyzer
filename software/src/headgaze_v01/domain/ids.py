from __future__ import annotations

from enum import Enum
import secrets
import re
import time
from typing import NewType

ProjectId = NewType("ProjectId", str)
RecordingId = NewType("RecordingId", str)
ImportRunId = NewType("ImportRunId", str)
EventRunId = NewType("EventRunId", str)
PreprocessRunId = NewType("PreprocessRunId", str)

class IdKind(str, Enum):
    PROJECT = "project"
    RECORDING = "recording"
    IMPORT_RUN = "import_run"
    EVENT_RUN = "event_run"
    PREPROCESS_RUN = "preprocess_run"

_ULID_PATTERN = re.compile(r"^[0-7][0-9abcdefghjkmnpqrstvwxyz]{25}$")
_PROJECT_ID_PATTERN = re.compile(r"^prj_(?:[a-z0-9_-]+|[0-7][0-9abcdefghjkmnp-tv-z]{25})$")
_LEGACY_UUID_PATTERN = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"
_UUID_ID_PATTERNS = {
    # Recordings: legacy UUID, 26-character ULID (before 0.2.1) or the short 10-character form.
    IdKind.RECORDING: re.compile(
        rf"^rec_(?:{_LEGACY_UUID_PATTERN}|[0-7][0-9abcdefghjkmnp-tv-z]{{25}}|[0-9abcdefghjkmnp-tv-z]{{10}})$"
    ),
    IdKind.IMPORT_RUN: re.compile(rf"^imp_(?:{_LEGACY_UUID_PATTERN}|[0-7][0-9abcdefghjkmnp-tv-z]{{25}})$"),
    IdKind.EVENT_RUN: re.compile(rf"^evt_(?:{_LEGACY_UUID_PATTERN}|[0-7][0-9abcdefghjkmnp-tv-z]{{25}})$"),
    IdKind.PREPROCESS_RUN: re.compile(rf"^prep_(?:{_LEGACY_UUID_PATTERN}|[0-7][0-9abcdefghjkmnp-tv-z]{{25}})$"),
}

_CROCKFORD_BASE32 = "0123456789abcdefghjkmnpqrstvwxyz"


def new_ulid() -> str:
    """Return a lowercase, time-sortable 26-character ULID.

    The 48-bit timestamp is followed by 80 cryptographically random bits.
    Lowercase Crockford Base32 keeps IDs safe for case-insensitive filesystems.
    """

    timestamp_ms = int(time.time() * 1000)
    value = (timestamp_ms << 80) | secrets.randbits(80)
    chars = ["0"] * 26
    for index in range(25, -1, -1):
        chars[index] = _CROCKFORD_BASE32[value & 0x1F]
        value >>= 5
    result = "".join(chars)
    if not _ULID_PATTERN.fullmatch(result):
        raise ValueError("Generated ULID is outside the valid 128-bit range")
    return result

SHORT_ID_LENGTH = 10


def new_short_id(length: int = SHORT_ID_LENGTH) -> str:
    """Return a short random lowercase Crockford Base32 ID (10 characters = 50 bits).

    Used for folder names inside a project (recordings, sync transfer runs), where the
    26-character ULID made paths exceed the Windows path limit. Callers that create a
    folder from it still check that the folder does not exist yet.
    """

    return "".join(_CROCKFORD_BASE32[secrets.randbelow(32)] for _ in range(int(length)))


def validate_id(value: str, kind: IdKind) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid {kind.value} ID: value must be a non-empty string")
    
    if kind == IdKind.PROJECT:
        if not _PROJECT_ID_PATTERN.match(value):
            raise ValueError(f"Invalid Project ID format: '{value}'. Expected pattern 'prj_<slug>'")
    else:
        pattern = _UUID_ID_PATTERNS[kind]
        if not pattern.match(value):
            raise ValueError(f"Invalid {kind.value} ID format: '{value}'")
    return value

def new_project_id(slug: str | None = None) -> ProjectId:
    """Generate a bounded storage ID; ``slug`` remains accepted for callers.

    The project name/slug is display metadata and no longer determines the
    physical directory name.
    """

    del slug
    raw_id = f"prj_{new_ulid()}"
    return ProjectId(validate_id(raw_id, IdKind.PROJECT))

def new_recording_id() -> RecordingId:
    # Short form: the recording ID is a folder name in two places of every derived path.
    raw_id = f"rec_{new_short_id()}"
    return RecordingId(validate_id(raw_id, IdKind.RECORDING))

def new_import_run_id() -> ImportRunId:
    raw_id = f"imp_{new_ulid()}"
    return ImportRunId(validate_id(raw_id, IdKind.IMPORT_RUN))

def new_event_run_id() -> EventRunId:
    raw_id = f"evt_{new_ulid()}"
    return EventRunId(validate_id(raw_id, IdKind.EVENT_RUN))

def new_preprocess_run_id() -> PreprocessRunId:
    raw_id = f"prep_{new_ulid()}"
    return PreprocessRunId(validate_id(raw_id, IdKind.PREPROCESS_RUN))
