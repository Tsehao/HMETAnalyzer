"""Optional data streams of one recording, bound by hand or found by name.

A recording's gaze table and scene video are fixed. Its optional streams (GPS,
IMU, experiment markers, an external camera video) are found under the file
names the device usually writes. When a device names them differently, the
user binds a file to the stream by hand, and may also unbind a stream so the
analysis no longer uses it, even when the device wrote it under the usual name.

The choices live in ``stream_bindings.json`` in the recording folder. Paths are
POSIX paths relative to the recording folder, so moving the whole data folder
keeps them working. :func:`resolve_stream` is the single place that answers
"which file is this recording's GPS?"; it only checks files and JSON and never
parses data, so it is cheap enough for overview tables.

Order: the recording's binding (bound or detached) -> the older
``external_video_link.json`` (external video only) -> the device file name.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from headgaze_v01.application.external_video_link import (
    linked_external_video,
    load_external_video_link,
)
from headgaze_v01.application.media_resolver import named_external_video_candidates
from headgaze_v01.application.relative_media import VIDEO_EXTENSIONS
from headgaze_v01.conversion.marker_converter import discover_marker_candidates
from headgaze_v01.domain.validation import utc_now_iso

BINDINGS_FILE_NAME = "stream_bindings.json"

STREAM_GPS = "gps"
STREAM_IMU = "imu"
STREAM_MARKERS = "markers"
STREAM_EXTERNAL_VIDEO = "external_video"
#: Streams that can be bound or unbound. Gaze and scene video are not streams.
STREAM_ROLES: tuple[str, ...] = (STREAM_GPS, STREAM_IMU, STREAM_MARKERS, STREAM_EXTERNAL_VIDEO)

#: File types each stream accepts.
_TABLE_EXTENSIONS = frozenset({".csv", ".tsv", ".txt"})
ROLE_EXTENSIONS: dict[str, frozenset[str]] = {
    STREAM_GPS: _TABLE_EXTENSIONS,
    STREAM_IMU: _TABLE_EXTENSIONS,
    STREAM_MARKERS: _TABLE_EXTENSIONS | {".json"},
    STREAM_EXTERNAL_VIDEO: frozenset(VIDEO_EXTENSIONS),
}

StreamStatus = Literal["native", "bound", "missing", "detached", "broken"]


class StreamBinding(BaseModel):
    """One stream's choice: a bound file, or ``detached`` (do not use any file)."""

    model_config = ConfigDict(extra="forbid")

    state: Literal["bound", "detached"]
    relative_path: str | None = None
    file_name: str | None = None
    size_bytes: int | None = None
    mtime_ns: int | None = None
    # "user" = picked in the binding dialog, "rule" = matched by a project rule.
    origin: Literal["user", "rule"] = "user"
    # Column map, units and clock alignment; filled once those steps exist.
    profile: dict[str, Any] = Field(default_factory=dict)
    # Recording-relative path of the converted copy the analysis reads.
    normalized_path: str | None = None
    changed_at_utc: str


class StaleResults(BaseModel):
    """Results made before a stream changed; kept, but no longer match the stream."""

    model_config = ConfigDict(extra="forbid")

    # e.g. "gps_epochs", "marker_epochs", "gaze_mapping"
    kinds: list[str] = Field(default_factory=list)
    changed_at_utc: str


class StreamBindings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    bindings: dict[str, StreamBinding] = Field(default_factory=dict)
    stale: dict[str, StaleResults] = Field(default_factory=dict)


@dataclass(frozen=True)
class StreamSource:
    """Where one stream of one recording comes from right now."""

    role: str
    status: StreamStatus
    path: Path | None = None
    # "binding", "legacy_link" or "device"; None when nothing is used.
    origin: str | None = None
    # The file the user bound, also when it can no longer be found.
    file_name: str | None = None
    # For "broken": "missing" (file gone), "changed" (size or time differ) or
    # "standard_missing" (the converted copy is gone).
    reason: str | None = None
    # The converted copy with standard columns and recording time, when the
    # binding has one; readers prefer it over ``path``.
    standard_path: Path | None = None

    @property
    def usable(self) -> bool:
        return self.status in ("native", "bound")


class StreamBindingError(ValueError):
    """A file that cannot be bound to a stream; ``code`` names the reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _check_role(role: str) -> None:
    if role not in STREAM_ROLES:
        raise StreamBindingError("unknown_stream", f"'{role}' is not an optional data stream.")


def load_stream_bindings(recording_dir: Path | None) -> StreamBindings:
    """The recording's bindings; an absent or unreadable file means none."""
    if recording_dir is None:
        return StreamBindings()
    path = Path(recording_dir) / BINDINGS_FILE_NAME
    try:
        if path.is_symlink() or not path.is_file():
            return StreamBindings()
        loaded = StreamBindings.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return StreamBindings()
    # Drop roles this version does not know instead of failing the whole file.
    return loaded.model_copy(
        update={
            "bindings": {k: v for k, v in loaded.bindings.items() if k in STREAM_ROLES},
            "stale": {k: v for k, v in loaded.stale.items() if k in STREAM_ROLES},
        }
    )


def write_stream_bindings(store: Any, recording_dir: Path, bindings: StreamBindings) -> None:
    """Save through the store's atomic writer; no bindings removes the file."""
    path = Path(recording_dir) / BINDINGS_FILE_NAME
    if not bindings.bindings and not bindings.stale:
        path.unlink(missing_ok=True)
        return
    store.write_json_atomic(path, bindings)


def _relative_to_recording(recording_dir: Path, file_path: Path) -> str:
    try:
        relative = os.path.relpath(file_path, recording_dir)
    except ValueError as error:  # another drive on Windows
        raise StreamBindingError(
            "other_drive", "The file must be on the same drive as the project."
        ) from error
    return Path(relative).as_posix()


def _bound_path(recording_dir: Path, relative: str | None) -> Path | None:
    text = str(relative or "")
    if not text or "\\" in text or ":" in text or text.startswith("/"):
        return None
    return Path(os.path.normpath(Path(recording_dir) / Path(*text.split("/"))))


def make_binding(
    recording_dir: Path,
    role: str,
    file_path: Path | str,
    *,
    origin: Literal["user", "rule"] = "user",
    profile: dict[str, Any] | None = None,
) -> StreamBinding:
    """A ``bound`` entry for ``file_path``; checks the file type, not its content."""
    _check_role(role)
    candidate = Path(os.path.abspath(Path(file_path).expanduser()))
    if candidate.suffix.casefold() not in ROLE_EXTENSIONS[role]:
        raise StreamBindingError(
            "wrong_file_type", f"A {role} stream cannot use a '{candidate.suffix}' file."
        )
    try:
        if candidate.is_symlink() or not candidate.is_file():
            raise StreamBindingError("not_a_file", f"'{candidate.name}' is not a file.")
        stat = candidate.stat()
    except OSError as error:
        raise StreamBindingError("not_a_file", f"'{candidate.name}' cannot be read.") from error
    return StreamBinding(
        state="bound",
        relative_path=_relative_to_recording(Path(os.path.abspath(recording_dir)), candidate),
        file_name=candidate.name,
        size_bytes=int(stat.st_size),
        mtime_ns=int(stat.st_mtime_ns),
        origin=origin,
        profile=dict(profile or {}),
        changed_at_utc=utc_now_iso(),
    )


def detached_binding() -> StreamBinding:
    """An entry that keeps the device's file out of the analysis."""
    return StreamBinding(state="detached", changed_at_utc=utc_now_iso())


def with_binding(bindings: StreamBindings, role: str, binding: StreamBinding) -> StreamBindings:
    _check_role(role)
    return bindings.model_copy(update={"bindings": {**bindings.bindings, role: binding}})


def without_binding(bindings: StreamBindings, role: str) -> StreamBindings:
    """Forget the choice for ``role``; the device file, if any, is used again."""
    _check_role(role)
    return bindings.model_copy(
        update={"bindings": {k: v for k, v in bindings.bindings.items() if k != role}}
    )


def unbind(recording_dir: Path, bindings: StreamBindings, role: str) -> StreamBindings:
    """What "Unbind" does in the overview.

    A bound file is forgotten; if the device also wrote this stream, that file
    is used again. A stream that only comes from the device is marked detached.
    """
    _check_role(role)
    current = bindings.bindings.get(role)
    if current is not None and current.state == "bound":
        bindings = without_binding(bindings, role)
        if role == STREAM_EXTERNAL_VIDEO and load_external_video_link(recording_dir) is not None:
            # The older link would take over again; keep the stream unbound.
            return with_binding(bindings, role, detached_binding())
        return bindings
    if current is not None:
        return bindings  # already detached
    if role == STREAM_EXTERNAL_VIDEO and load_external_video_link(recording_dir) is not None:
        return with_binding(bindings, role, detached_binding())
    if device_stream_file(recording_dir, role) is not None:
        return with_binding(bindings, role, detached_binding())
    return bindings


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _size(path: Path) -> int:
    try:
        return int(path.stat().st_size) if path.is_file() else -1
    except OSError:
        return -1


def device_streams_in_folder(
    folder: Path | None,
    *,
    external_video_stems: tuple[str, ...] | None = None,
) -> dict[str, str]:
    """Streams a raw recording folder carries under the device's usual names.

    For the import preview: the folder is read as it will sit in ``source/``
    after import, with the same names ``device_stream_file`` looks for.
    Returns role -> file name, in ``STREAM_ROLES`` order; only names are read.
    """
    if folder is None or not _is_dir(Path(folder)):
        return {}
    directory = Path(folder)
    found: dict[str, Path | None] = {
        STREAM_GPS: directory / "gps.csv" if _is_file(directory / "gps.csv") else None,
        STREAM_IMU: directory / "imu.csv" if _size(directory / "imu.csv") > 200 else None,
        STREAM_MARKERS: next(iter(discover_marker_candidates(directory)), None),
        STREAM_EXTERNAL_VIDEO: next(iter(named_external_video_candidates(directory, external_video_stems)), None),
    }
    return {role: path.name for role, path in found.items() if path is not None}


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def device_stream_file(
    recording_dir: Path | None,
    role: str,
    *,
    external_video_stems: tuple[str, ...] | None = None,
) -> Path | None:
    """The file the device wrote for ``role`` under its usual name, if any.

    Uses the same names the readers use today, so "native" in the overview
    means the analysis really picks the file up.
    """
    _check_role(role)
    if recording_dir is None:
        return None
    directory = Path(recording_dir)
    source = directory / "source"
    if role == STREAM_GPS:
        candidates = [source / "gps.csv"]
    elif role == STREAM_IMU:
        # The gaze-transfer lookup: source/ first, then the recording root;
        # files of 200 bytes or less are skipped there as empty.
        candidates = [
            path for path in (source / "imu.csv", directory / "imu.csv") if _size(path) > 200
        ]
    elif role == STREAM_MARKERS:
        candidates = list(discover_marker_candidates(source))
    else:
        candidates = list(named_external_video_candidates(directory, external_video_stems))
    return next((path for path in candidates if _is_file(path)), None)


def _resolve_bound(recording_dir: Path, role: str, binding: StreamBinding) -> StreamSource:
    path = _bound_path(recording_dir, binding.relative_path)
    if path is None or not _is_file(path) or path.is_symlink():
        return StreamSource(role, "broken", None, "binding", binding.file_name, "missing")
    try:
        stat = path.stat()
    except OSError:
        return StreamSource(role, "broken", None, "binding", binding.file_name, "missing")
    if (binding.size_bytes, binding.mtime_ns) != (int(stat.st_size), int(stat.st_mtime_ns)):
        return StreamSource(role, "broken", path, "binding", binding.file_name, "changed")
    standard: Path | None = None
    if binding.normalized_path:
        standard = _bound_path(recording_dir, binding.normalized_path)
        if standard is None or not _is_file(standard):
            return StreamSource(role, "broken", path, "binding", binding.file_name, "standard_missing")
    return StreamSource(role, "bound", path, "binding", binding.file_name, standard_path=standard)


def resolve_stream(
    recording_dir: Path | None,
    role: str,
    *,
    bindings: StreamBindings | None = None,
    external_video_stems: tuple[str, ...] | None = None,
) -> StreamSource:
    """Where ``role`` comes from for this recording; never parses the data."""
    _check_role(role)
    if recording_dir is None:
        return StreamSource(role, "missing")
    directory = Path(recording_dir)
    if bindings is None:
        bindings = load_stream_bindings(directory)
    binding = bindings.bindings.get(role)
    if binding is not None:
        if binding.state == "detached":
            return StreamSource(role, "detached")
        return _resolve_bound(directory, role, binding)
    if role == STREAM_EXTERNAL_VIDEO:
        legacy = load_external_video_link(directory)
        if legacy is not None:
            linked = linked_external_video(directory)
            if linked is None:
                return StreamSource(role, "broken", None, "legacy_link", legacy.file_name, "missing")
            return StreamSource(role, "bound", linked, "legacy_link", legacy.file_name)
    device = device_stream_file(directory, role, external_video_stems=external_video_stems)
    if device is not None:
        return StreamSource(role, "native", device, "device", device.name)
    return StreamSource(role, "missing")


def resolve_streams(
    recording_dir: Path | None,
    *,
    external_video_stems: tuple[str, ...] | None = None,
) -> dict[str, StreamSource]:
    """Every optional stream of one recording, reading the bindings once."""
    bindings = load_stream_bindings(recording_dir)
    return {
        role: resolve_stream(
            recording_dir, role, bindings=bindings, external_video_stems=external_video_stems
        )
        for role in STREAM_ROLES
    }


__all__ = [
    "BINDINGS_FILE_NAME",
    "ROLE_EXTENSIONS",
    "STREAM_EXTERNAL_VIDEO",
    "STREAM_GPS",
    "STREAM_IMU",
    "STREAM_MARKERS",
    "STREAM_ROLES",
    "StreamBinding",
    "StreamBindingError",
    "StreamBindings",
    "StaleResults",
    "StreamSource",
    "detached_binding",
    "device_stream_file",
    "load_stream_bindings",
    "make_binding",
    "resolve_stream",
    "resolve_streams",
    "unbind",
    "with_binding",
    "without_binding",
    "write_stream_bindings",
]
