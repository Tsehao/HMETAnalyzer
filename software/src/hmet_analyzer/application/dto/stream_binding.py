"""Bridge views for project stream rules (batch binding, B5).

Profiles and clock alignments are passed through as plain JSON dicts: the UI
shows and edits them through the binding dialog and never interprets them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class StreamRuleView:
    role: str
    # "recording" (inside each recording folder) or "workspace" (below the data folder).
    base: str
    # POSIX pattern; {participant} and {recording} are filled in per recording.
    pattern: str
    profile: dict[str, Any] | None = field(default=None, hash=False, compare=True)
    alignment: dict[str, Any] | None = field(default=None, hash=False, compare=True)
    auto_apply: bool = True
    saved_at_utc: str | None = None


@dataclass(frozen=True)
class StreamRuleCheckView:
    recording_id: str
    participant_id: str
    # Stream status now: native, bound, missing, detached, broken.
    current_status: str
    # no_match | ambiguous | unchanged | found | ready | warning | blocked | error
    status: str
    files: tuple[str, ...] = ()
    file: str | None = None
    issues: tuple[str, ...] = ()
    dependents: tuple[str, ...] = ()
    rows_in_recording: int | None = None
    inside_ratio: float | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class StreamRuleOutcomeView:
    recording_id: str
    # bound | skipped | failed
    status: str
    file: str | None = None
    reason: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class StreamStateView:
    role: str
    # native | bound | missing | detached | broken
    status: str
    origin: str | None = None
    file_name: str | None = None
    reason: str | None = None
    stale_kinds: tuple[str, ...] = ()
    can_unbind: bool = False


@dataclass(frozen=True)
class StreamCandidateFileView:
    path: str
    file_name: str
    size_bytes: int = 0
    likeness: float | None = None
    looks_like: str | None = None
    detached_role: str | None = None


@dataclass(frozen=True)
class StreamColumnView:
    name: str
    inferred_type: str = ""
    sample_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class StreamFieldView:
    key: str
    required: bool
    kind: str
    units: tuple[str, ...] = ()
    column: str | None = None
    unit: str | None = None
    confidence: str = "low"


@dataclass(frozen=True)
class StreamInspectionView:
    role: str
    file_name: str
    columns: tuple[StreamColumnView, ...] = ()
    fields: tuple[StreamFieldView, ...] = ()
    # Suggested profile as JSON (reader, columns, units); None for a video.
    profile: dict[str, Any] | None = field(default=None, hash=False, compare=True)
    timeline_available: bool = False
    recording_duration_s: float | None = None
    recording_start_utc_known: bool = False
    video_width: int | None = None
    video_height: int | None = None
    video_duration_s: float | None = None


@dataclass(frozen=True)
class StreamPreviewView:
    rows_read: int
    rows_written: int
    rows_in_recording: int
    inside_ratio: float
    recording_coverage: float
    rate_hz: float | None = None
    # (code, severity) pairs; severity is blocking or warning.
    issues: tuple[tuple[str, str], ...] = ()
    blocking: bool = False
    dependents: tuple[str, ...] = ()
    skipped: tuple[tuple[str, int], ...] = ()
    sample_rows: tuple[tuple[tuple[str, str], ...], ...] = ()
    stream_first_s: float | None = None
    stream_last_s: float | None = None
    recording_start_s: float | None = None
    recording_end_s: float | None = None


__all__ = [
    "StreamCandidateFileView",
    "StreamColumnView",
    "StreamFieldView",
    "StreamInspectionView",
    "StreamPreviewView",
    "StreamRuleCheckView",
    "StreamRuleOutcomeView",
    "StreamRuleView",
    "StreamStateView",
]
