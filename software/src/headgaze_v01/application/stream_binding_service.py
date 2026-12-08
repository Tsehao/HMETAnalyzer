"""Bind, unbind and check a recording's optional data streams (B4).

This is the one place that changes ``stream_bindings.json``. It ties together
the pieces of the binding work:

- :mod:`stream_bindings` (what is bound, and how readers find it),
- :mod:`stream_conversion` (standard columns),
- :mod:`stream_alignment` (recording time and the overlap check),
- the marker revisions (a bound marker file becomes a marker revision; an
  unbound one becomes an ABSENT revision),
- results made from the stream before it changed.

Rules for results that already use a stream:

- GPS Epochs, marker Epochs and gaze mapping runs are kept and recorded as
  stale in ``stream_bindings.json``; the call must say ``accept_stale=True``.
- Sync results are tied frame by frame to one external video, so changing or
  unbinding the external video is refused while they exist, as before.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.custom_import.errors import CustomImportError
from headgaze_v01.application.external_video_link import (
    LINK_FILE_NAME,
    ExternalVideoLinkService,
    _has_symlink_component,
)
from headgaze_v01.application.marker_models import MarkerRevision
from headgaze_v01.application.stream_alignment import (
    AlignmentCheck,
    AlignmentError,
    ClockAlignment,
    RecordingTimeline,
    SessionMapping,
    check_alignment,
    read_recording_timeline,
)
from headgaze_v01.application.stream_bindings import (
    STREAM_EXTERNAL_VIDEO,
    STREAM_GPS,
    STREAM_IMU,
    STREAM_MARKERS,
    ROLE_EXTENSIONS,
    STREAM_ROLES,
    StaleResults,
    StreamBindingError,
    StreamBindings,
    device_stream_file,
    load_stream_bindings,
    make_binding,
    resolve_stream,
    resolve_streams,
    unbind,
    with_binding,
    write_stream_bindings,
)
from headgaze_v01.application.stream_conversion import (
    STANDARD_DIR,
    STREAM_FIELDS,
    ConversionReport,
    ProfileSuggestion,
    StreamProfile,
    check_profile,
    convert_stream,
    sniff_stream_file,
    suggest_profile,
    write_standard_copy,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.domain.validation import utc_now_iso

ORIGINAL_SOURCE = "original_scene"

#: Kind of result that each stream feeds.
DEPENDENT_KIND = {
    STREAM_GPS: "gps_epochs",
    STREAM_MARKERS: "marker_epochs",
    STREAM_IMU: "gaze_mapping",
    STREAM_EXTERNAL_VIDEO: "sync_results",
}
_EPOCH_ORIGIN = {STREAM_GPS: "gps_geofence", STREAM_MARKERS: "marker_generated"}

# The standard marker table read back as a marker file: times are already
# microseconds on the recording timeline, which is the scene video's own clock.
_STANDARD_MARKER_PROFILE = {
    "profile_id": "stream_binding",
    "column_map": {"marker_code": "label", "marker_label": "label", "timestamp": "t_session_us"},
    "time_unit": "us",
    "clock_domain": "source_relative",
}


@dataclass(frozen=True)
class StreamState:
    role: str
    status: str
    origin: str | None
    file_name: str | None
    reason: str | None
    stale_kinds: tuple[str, ...] = ()
    # The analysis currently uses a file for this stream that can be unbound.
    can_unbind: bool = False


@dataclass(frozen=True)
class StreamFileInspection:
    role: str
    file_name: str
    # Table streams: the sniffed table and the suggested profile.
    suggestion: ProfileSuggestion | None = None
    # The recording timeline, or None when the recording has no gaze table.
    timeline: RecordingTimeline | None = None
    # External video: picture size and length.
    video_width: int | None = None
    video_height: int | None = None
    video_duration_s: float | None = None


@dataclass(frozen=True)
class StreamCandidateFile:
    """A file in the recording's source folder that the analysis does not use yet."""

    path: Path
    file_name: str
    size_bytes: int
    # Share (0-1) of this stream's required fields found in the header, or None
    # when the file was not read (too many files, or not a table).
    likeness: float | None = None
    # The table stream the file looks most like, when any required field matched.
    looks_like: str | None = None
    # The file belongs to a stream the user unbound (a device file kept on disk).
    detached_role: str | None = None


MAX_CANDIDATE_FILES = 40
_TABLE_ROLES = (STREAM_GPS, STREAM_IMU, STREAM_MARKERS)


@dataclass(frozen=True)
class StreamPreview:
    report: ConversionReport
    check: AlignmentCheck
    # Results that would be marked stale by binding this file.
    dependents: tuple[str, ...] = ()
    # First standard rows, for the dialog's sample table.
    sample_rows: tuple[dict[str, str], ...] = field(default_factory=tuple)
    # The recording's time axis, for the overlap bar.
    timeline: RecordingTimeline | None = None


def _error(code: ErrorCode, template: str, /, **params: Any) -> HeadGazeError:
    return HeadGazeError(code, CoreText(template, **params), message_params=params or None, recoverable=True)


class StreamBindingService:
    """Change and inspect the optional streams of one recording."""

    def __init__(self, store: Any, marker_service: Any, resource_service: Any = None) -> None:
        self._store = store
        self._markers = marker_service
        self._videos = ExternalVideoLinkService(store)
        # RecordingResourceService; keeps recording_resources.json in step.
        self._resources = resource_service

    def _changed(self, project_id: str, recording_id: str, role: str) -> StreamState:
        if self._resources is not None:
            self._resources.refresh_stream_resources(project_id, recording_id)
        return self._state(project_id, recording_id, role)

    # ------------------------------------------------------------ queries

    def _recording_dir(self, project_id: str, recording_id: str) -> Path:
        return Path(self._store.recording_path(project_id, recording_id))

    def list_streams(self, project_id: str, recording_id: str) -> list[StreamState]:
        recording_dir = self._recording_dir(project_id, recording_id)
        bindings = load_stream_bindings(recording_dir)
        states = []
        for role, source in resolve_streams(recording_dir).items():
            stale = bindings.stale.get(role)
            states.append(
                StreamState(
                    role=role,
                    status=source.status,
                    origin=source.origin,
                    file_name=source.file_name,
                    reason=source.reason,
                    stale_kinds=tuple(stale.kinds) if stale else (),
                    can_unbind=source.status in ("native", "bound", "broken"),
                )
            )
        return states

    def _state(self, project_id: str, recording_id: str, role: str) -> StreamState:
        return next(item for item in self.list_streams(project_id, recording_id) if item.role == role)

    def dependents(self, project_id: str, recording_id: str, role: str) -> tuple[str, ...]:
        """Kinds of result made from this stream that exist now (empty when none)."""
        self._check_role(role)
        recording_dir = self._recording_dir(project_id, recording_id)
        if role in _EPOCH_ORIGIN:
            found = self._epochs_with_origin(recording_dir, _EPOCH_ORIGIN[role])
        elif role == STREAM_IMU:
            found = self._has_gaze_mapping(project_id, recording_id, recording_dir)
        else:
            found = self._videos.has_sync_results(project_id, recording_id)
        return (DEPENDENT_KIND[role],) if found else ()

    @staticmethod
    def _epochs_with_origin(recording_dir: Path, origin: str) -> bool:
        root = recording_dir / "derived" / "e2" / "r"
        if not root.is_dir():
            return False
        for revision in root.iterdir():
            path = revision / "section_origins.json"
            try:
                entries = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
            except (OSError, ValueError):
                continue
            if any(isinstance(item, dict) and item.get("origin") == origin for item in entries or []):
                return True
        return False

    def _has_gaze_mapping(self, project_id: str, recording_id: str, recording_dir: Path) -> bool:
        from headgaze_v01.application.sync_result_files import _transfer_dirs, recording_sync_roots

        return bool(_transfer_dirs(recording_sync_roots(self._store, project_id, recording_id, recording_dir)))

    def candidate_files(self, project_id: str, recording_id: str, role: str) -> list[StreamCandidateFile]:
        """Files in ``source/`` this stream could use, most likely first.

        Files another stream uses now are left out. External video is never
        offered from here: the source folder sits inside the project, and a
        bound video must be the original file.
        """
        self._check_role(role)
        if role == STREAM_EXTERNAL_VIDEO:
            return []
        recording_dir = self._recording_dir(project_id, recording_id)
        source = recording_dir / "source"
        if not source.is_dir():
            return []
        sources = resolve_streams(recording_dir)
        in_use = {
            Path(os.path.abspath(item.path))
            for item in sources.values()
            if item.path is not None and item.status in ("native", "bound")
        }
        detached: dict[Path, str] = {}
        for other in STREAM_ROLES:
            if sources[other].status == "detached":
                native = device_stream_file(recording_dir, other)
                if native is not None:
                    detached[Path(os.path.abspath(native))] = other
        allowed = ROLE_EXTENSIONS[role]
        files = []
        try:
            entries = sorted(source.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            return []
        for entry in entries:
            if entry.suffix.casefold() not in allowed or entry.is_symlink() or not entry.is_file():
                continue
            path = Path(os.path.abspath(entry))
            if path in in_use:
                continue
            files.append(path)
        found = []
        for index, path in enumerate(files):
            likeness, looks_like = (None, None)
            if index < MAX_CANDIDATE_FILES:
                likeness, looks_like = self._likeness(role, path)
            try:
                size = int(path.stat().st_size)
            except OSError:
                size = 0
            found.append(
                StreamCandidateFile(
                    path=path,
                    file_name=path.name,
                    size_bytes=size,
                    likeness=likeness,
                    looks_like=looks_like,
                    detached_role=detached.get(path),
                )
            )
        found.sort(key=lambda item: (-(item.likeness or 0.0), item.file_name.casefold()))
        return found

    @staticmethod
    def _likeness(role: str, path: Path) -> tuple[float | None, str | None]:
        """How well the header fits ``role``, and which table stream it fits best."""
        if path.suffix.casefold() == ".json":
            return (None, None)
        try:
            table = sniff_stream_file(path)
        except (CustomImportError, OSError, ValueError):
            return (None, None)
        scores = {}
        for other in _TABLE_ROLES:
            suggestion = suggest_profile(other, table)
            required = [spec.key for spec in STREAM_FIELDS[other] if spec.required]
            hits = sum(1 for key in required if suggestion.fields[key].confidence != "low" and suggestion.fields[key].column)
            scores[other] = hits / len(required) if required else 0.0
        best = max(scores, key=lambda key: scores[key])
        # The time column alone matches almost any table; ask for more than that.
        looks_like = best if scores[best] > 0.5 else None
        return (scores.get(role), looks_like)

    # ------------------------------------------------------ file checks

    @staticmethod
    def _check_role(role: str) -> None:
        if role not in STREAM_ROLES:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "Unknown data stream {role}."), role=role)

    def _checked_path(self, project_id: str, role: str, file_path: str | Path) -> Path:
        candidate = Path(os.path.abspath(Path(file_path).expanduser()))
        if not candidate.is_file():
            raise _error(ErrorCode.SOURCE_NOT_FOUND, QT_TRANSLATE_NOOP("HeadGazeCore", "The file {name} was not found."), name=candidate.name)
        workspace = Path(os.path.abspath(self._store.workspace_root))
        try:
            candidate.relative_to(workspace)
            inside = not _has_symlink_component(candidate)
        except ValueError:
            inside = False
        if not inside:
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "The file must be inside the data folder {folder}, like the recordings themselves. Move or copy it there, then choose it again."),
                folder=str(workspace),
            )
        if role == STREAM_EXTERNAL_VIDEO:
            try:
                candidate.relative_to(Path(os.path.abspath(self._store.project_path(project_id))))
                in_project = True
            except ValueError:
                in_project = False
            if in_project:
                raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "Choose the original video, not a file inside the project folder."))
        return candidate

    def _timeline(self, recording_dir: Path) -> RecordingTimeline:
        timeline = read_recording_timeline(recording_dir)
        if timeline is None:
            raise _error(
                ErrorCode.SOURCE_NOT_FOUND,
                QT_TRANSLATE_NOOP("HeadGazeCore", "This recording has no converted gaze data yet, so other data cannot be placed on its time line."),
            )
        return timeline

    @staticmethod
    def _profile_or_error(role: str, profile: StreamProfile, path: Path) -> None:
        try:
            columns = [column.name for column in sniff_stream_file(path).columns]
        except CustomImportError as error:
            raise _error(ErrorCode.SOURCE_NOT_READABLE, QT_TRANSLATE_NOOP("HeadGazeCore", "The file {name} cannot be read."), name=path.name) from error
        issues = check_profile(role, profile, columns)
        if issues:
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "Choose a column and unit for every required field ({fields})."),
                fields=", ".join(sorted({issue.field for issue in issues})),
            )

    def _session(self, alignment: ClockAlignment, timeline: RecordingTimeline) -> SessionMapping:
        try:
            return SessionMapping(alignment, timeline)
        except AlignmentError as error:
            if error.code == "utc_start_unknown":
                raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "This recording does not store its start time in UTC. Enter the start time, or choose another way to match the clocks.")) from error
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "The recording start time is not a valid date and time.")) from error

    def inspect_file(self, project_id: str, recording_id: str, role: str, file_path: str | Path) -> StreamFileInspection:
        """Read a candidate file: suggested columns, or video size for a video."""
        self._check_role(role)
        path = self._checked_path(project_id, role, file_path)
        recording_dir = self._recording_dir(project_id, recording_id)
        if role == STREAM_EXTERNAL_VIDEO:
            probe = self._probe_video(path)
            return StreamFileInspection(
                role=role,
                file_name=path.name,
                video_width=int(getattr(probe, "width", 0) or 0),
                video_height=int(getattr(probe, "height", 0) or 0),
                video_duration_s=getattr(probe, "duration_s", None),
            )
        try:
            make_binding(recording_dir, role, path)  # file type check
            table = sniff_stream_file(path)
        except StreamBindingError as error:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "This kind of file cannot be used for this data."), code=error.code) from error
        except CustomImportError as error:
            raise _error(ErrorCode.SOURCE_NOT_READABLE, QT_TRANSLATE_NOOP("HeadGazeCore", "The file {name} cannot be read."), name=path.name) from error
        return StreamFileInspection(
            role=role,
            file_name=path.name,
            suggestion=suggest_profile(role, table),
            timeline=read_recording_timeline(recording_dir),
        )

    @staticmethod
    def _probe_video(path: Path) -> Any:
        from headgaze_v01.infrastructure.media_probe import FrameCountPolicy, probe_media_file

        probe = probe_media_file(path, frame_count_policy=FrameCountPolicy.METADATA_ONLY)
        if not (getattr(probe, "width", None) or 0) or not (getattr(probe, "height", None) or 0):
            raise _error(ErrorCode.SOURCE_NOT_READABLE, QT_TRANSLATE_NOOP("HeadGazeCore", "This video cannot be read. Check that the file is complete."))
        return probe

    def preview(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str | Path,
        profile: StreamProfile,
        alignment: ClockAlignment,
    ) -> StreamPreview:
        """Convert into a temporary folder and check, without changing the recording."""
        self._check_role(role)
        if role == STREAM_EXTERNAL_VIDEO:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "A video has no columns to check."))
        path = self._checked_path(project_id, role, file_path)
        recording_dir = self._recording_dir(project_id, recording_id)
        self._profile_or_error(role, profile, path)
        timeline = self._timeline(recording_dir)
        session = self._session(alignment, timeline)
        scratch = recording_dir / STANDARD_DIR / ".preview"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            out = Path(folder) / "preview.csv"
            try:
                report = convert_stream(role, path, profile, out, session=session)
            except CustomImportError as error:
                raise _error(ErrorCode.SOURCE_NOT_READABLE, QT_TRANSLATE_NOOP("HeadGazeCore", "The file {name} cannot be read."), name=path.name) from error
            rows = self._first_rows(out, 5)
        return StreamPreview(
            report=report,
            check=check_alignment(role, report, timeline, alignment),
            dependents=self.dependents(project_id, recording_id, role),
            sample_rows=rows,
            timeline=timeline,
        )

    @staticmethod
    def _first_rows(path: Path, count: int) -> tuple[dict[str, str], ...]:
        import csv

        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            return tuple(row for _, row in zip(range(count), reader))

    # ------------------------------------------------------------ changes

    def _require_accepted(self, dependents: tuple[str, ...], accept_stale: bool) -> None:
        if dependents and not accept_stale:
            raise _error(
                ErrorCode.STREAM_BINDING_HAS_RESULTS,
                QT_TRANSLATE_NOOP("HeadGazeCore", "Results already use this data ({kinds}). Confirm to keep them marked as out of date."),
                kinds=", ".join(dependents),
            )

    @staticmethod
    def _with_stale(bindings: StreamBindings, role: str, dependents: tuple[str, ...]) -> StreamBindings:
        if not dependents:
            return bindings
        return bindings.model_copy(
            update={"stale": {**bindings.stale, role: StaleResults(kinds=list(dependents), changed_at_utc=utc_now_iso())}}
        )

    def bind(
        self,
        project_id: str,
        recording_id: str,
        role: str,
        file_path: str | Path,
        profile: StreamProfile | None = None,
        alignment: ClockAlignment | None = None,
        *,
        accept_stale: bool = False,
        origin: str = "user",
    ) -> StreamState:
        """Bind a file to a stream, replacing any earlier choice for it.

        ``origin`` is "rule" when a project rule found the file (B5).
        """
        self._check_role(role)
        path = self._checked_path(project_id, role, file_path)
        recording_dir = self._recording_dir(project_id, recording_id)
        if role == STREAM_EXTERNAL_VIDEO:
            return self._bind_video(project_id, recording_id, recording_dir, path, origin)
        if profile is None or alignment is None:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "Choose the columns and how the times match the recording first."))
        self._profile_or_error(role, profile, path)
        timeline = self._timeline(recording_dir)
        self._session(alignment, timeline)  # fails early on a missing UTC start
        dependents = self.dependents(project_id, recording_id, role)
        self._require_accepted(dependents, accept_stale)
        try:
            relative, report = write_standard_copy(recording_dir, role, path, profile, alignment, timeline)
        except CustomImportError as error:
            raise _error(ErrorCode.SOURCE_NOT_READABLE, QT_TRANSLATE_NOOP("HeadGazeCore", "The file {name} cannot be read."), name=path.name) from error
        check = check_alignment(role, report, timeline, alignment)
        if check.blocking:
            shutil.rmtree(recording_dir / Path(relative).parent, ignore_errors=True)
            raise _error(
                ErrorCode.STREAM_ALIGNMENT_BLOCKED,
                QT_TRANSLATE_NOOP("HeadGazeCore", "None of the rows fall inside the recording. Check the time unit and how the times match the recording."),
                issues=",".join(issue.code for issue in check.issues),
            )
        binding = make_binding(
            recording_dir,
            role,
            path,
            origin=origin,
            profile={"table": profile.model_dump(mode="json"), "alignment": alignment.model_dump(mode="json")},
        ).model_copy(update={"normalized_path": relative})
        bindings = with_binding(load_stream_bindings(recording_dir), role, binding)
        write_stream_bindings(self._store, recording_dir, self._with_stale(bindings, role, dependents))
        if role == STREAM_MARKERS:
            self._import_markers(project_id, recording_id, recording_dir / relative)
        return self._changed(project_id, recording_id, role)

    def _bind_video(self, project_id: str, recording_id: str, recording_dir: Path, path: Path, origin: str = "user") -> StreamState:
        if path.suffix.casefold() not in {".mp4", ".mov", ".m4v", ".avi", ".mkv"}:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "Choose a video file (for example .mp4 or .mov)."))
        self._probe_video(path)
        stat = path.stat()
        self._videos.require_same_video_if_results(project_id, recording_id, (int(stat.st_size), int(stat.st_mtime_ns)))
        try:
            binding = make_binding(recording_dir, STREAM_EXTERNAL_VIDEO, path, origin=origin)
        except StreamBindingError as error:
            raise _error(ErrorCode.INVALID_ARGUMENT, QT_TRANSLATE_NOOP("HeadGazeCore", "Choose a video file (for example .mp4 or .mov)."), code=error.code) from error
        bindings = with_binding(load_stream_bindings(recording_dir), STREAM_EXTERNAL_VIDEO, binding)
        write_stream_bindings(self._store, recording_dir, bindings)
        # The binding replaces the older single-purpose link file.
        (recording_dir / LINK_FILE_NAME).unlink(missing_ok=True)
        return self._changed(project_id, recording_id, STREAM_EXTERNAL_VIDEO)

    def _import_markers(self, project_id: str, recording_id: str, standard_csv: Path) -> MarkerRevision:
        from headgaze_v01.conversion.marker_converter import MarkerProfile

        return self._markers.import_from_file(
            project_id,
            recording_id,
            ORIGINAL_SOURCE,
            "",
            standard_csv,
            MarkerProfile.model_validate(_STANDARD_MARKER_PROFILE),
        )

    def unbind(self, project_id: str, recording_id: str, role: str, *, accept_stale: bool = False) -> StreamState:
        """Stop using this stream's file. Files are never deleted."""
        self._check_role(role)
        recording_dir = self._recording_dir(project_id, recording_id)
        if role == STREAM_EXTERNAL_VIDEO and self._videos.has_sync_results(project_id, recording_id):
            raise _error(
                ErrorCode.INVALID_ARGUMENT,
                QT_TRANSLATE_NOOP("HeadGazeCore", "This recording already has sync results made with this video. Delete them in the data panel first."),
            )
        dependents = () if role == STREAM_EXTERNAL_VIDEO else self.dependents(project_id, recording_id, role)
        self._require_accepted(dependents, accept_stale)
        before = load_stream_bindings(recording_dir)
        after = self._with_stale(unbind(recording_dir, before, role), role, dependents)
        if after != before:
            write_stream_bindings(self._store, recording_dir, after)
        if role == STREAM_MARKERS:
            # Whatever the analysis used before, it now has no markers from a file.
            if resolve_stream(recording_dir, role, bindings=after).usable is False:
                self._markers.clear_markers(project_id, recording_id, ORIGINAL_SOURCE)
        return self._changed(project_id, recording_id, role)

    def dismiss_stale(self, project_id: str, recording_id: str, role: str) -> StreamState:
        """Forget the out-of-date note, e.g. after the results were made again."""
        self._check_role(role)
        recording_dir = self._recording_dir(project_id, recording_id)
        bindings = load_stream_bindings(recording_dir)
        if role in bindings.stale:
            stale = {k: v for k, v in bindings.stale.items() if k != role}
            write_stream_bindings(self._store, recording_dir, bindings.model_copy(update={"stale": stale}))
        return self._changed(project_id, recording_id, role)


__all__ = [
    "DEPENDENT_KIND",
    "StreamCandidateFile",
    "StreamBindingService",
    "StreamFileInspection",
    "StreamPreview",
    "StreamState",
]
