"""A recording's external camera video chosen by hand.

Some recordings keep the external video under a name the automatic search does
not know. The user then picks the file once; the recording stores the path
relative to its own folder in ``external_video_link.json``. Every reader finds
the video through :mod:`headgaze_v01.application.media_resolver`, which puts
this file first.

Like imported media, the file has to stay below the data root (the workspace),
so moving the whole root, or a drive letter change, keeps the link working.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.relative_media import VIDEO_EXTENSIONS
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.domain.validation import utc_now_iso

LINK_FILE_NAME = "external_video_link.json"


class ExternalVideoLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    # POSIX path from the recording folder to the video, e.g. ``../../../raw/x.mp4``.
    relative_path: str
    file_name: str
    size_bytes: int
    mtime_ns: int
    linked_at_utc: str


def load_external_video_link(recording_dir: Path | None) -> ExternalVideoLink | None:
    if recording_dir is None:
        return None
    path = Path(recording_dir) / LINK_FILE_NAME
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return ExternalVideoLink.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _linked_path(recording_dir: Path, link: ExternalVideoLink) -> Path | None:
    relative = str(link.relative_path or "")
    if not relative or "\\" in relative or ":" in relative or relative.startswith("/"):
        return None
    return Path(os.path.normpath(Path(recording_dir) / Path(*relative.split("/"))))


def linked_external_video(recording_dir: Path | None) -> Path | None:
    """The video chosen for this recording, or ``None`` when there is none or it is gone."""
    link = load_external_video_link(recording_dir)
    if link is None or recording_dir is None:
        return None
    path = _linked_path(Path(recording_dir), link)
    try:
        return path if path is not None and path.is_file() and not path.is_symlink() else None
    except OSError:
        return None


def missing_external_video_name(recording_dir: Path | None) -> str | None:
    """The file name of a chosen video that can no longer be found."""
    link = load_external_video_link(recording_dir)
    if link is None or linked_external_video(recording_dir) is not None:
        return None
    return link.file_name


def _has_symlink_component(path: Path) -> bool:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            if current.is_symlink() or bool(getattr(current, "is_junction", lambda: False)()):
                return True
        except OSError:
            return True
    return False


class ExternalVideoLinkService:
    """Store or remove the hand-picked external video of one recording."""

    def __init__(self, store: Any) -> None:
        self._store = store

    def link(self, project_id: str, recording_id: str, video_path: str | Path) -> ExternalVideoLink:
        recording_dir = self._store.recording_path(project_id, recording_id)
        candidate = Path(os.path.abspath(Path(video_path).expanduser()))
        if candidate.suffix.casefold() not in VIDEO_EXTENSIONS or not candidate.is_file():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Choose a video file (for example .mp4 or .mov).")),
                recoverable=True,
            )
        workspace = Path(os.path.abspath(self._store.workspace_root))
        try:
            candidate.relative_to(workspace)
            inside = not _has_symlink_component(candidate)
        except ValueError:
            inside = False
        if not inside:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(
                    QT_TRANSLATE_NOOP("HeadGazeCore", "The video must be inside the data folder {folder}, like the recordings themselves. Move or copy it there, then choose it again."),
                    folder=str(workspace),
                ),
                recoverable=True,
            )
        try:
            candidate.relative_to(Path(os.path.abspath(self._store.project_path(project_id))))
            in_project = True
        except ValueError:
            in_project = False
        if in_project:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Choose the original video, not a file inside the project folder.")),
                recoverable=True,
            )
        from headgaze_v01.infrastructure.media_probe import FrameCountPolicy, probe_media_file

        probe = probe_media_file(candidate, frame_count_policy=FrameCountPolicy.METADATA_ONLY)
        if not (getattr(probe, "width", None) or 0) or not (getattr(probe, "height", None) or 0):
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This video cannot be read. Check that the file is complete.")),
                recoverable=True,
            )
        stat = candidate.stat()
        self._require_same_video_if_results(
            project_id, recording_id, recording_dir, (int(stat.st_size), int(stat.st_mtime_ns))
        )
        link = ExternalVideoLink(
            relative_path=Path(os.path.relpath(candidate, recording_dir)).as_posix(),
            file_name=candidate.name,
            size_bytes=int(stat.st_size),
            mtime_ns=int(stat.st_mtime_ns),
            linked_at_utc=utc_now_iso(),
        )
        self._store.write_json_atomic(recording_dir / LINK_FILE_NAME, link)
        return link

    def unlink(self, project_id: str, recording_id: str) -> None:
        recording_dir = self._store.recording_path(project_id, recording_id)
        path = recording_dir / LINK_FILE_NAME
        if not path.is_file():
            return
        if self._has_sync_results(project_id, recording_id, recording_dir):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording already has sync results made with this video. Delete them in the data panel first.")),
                recoverable=True,
            )
        path.unlink()

    def has_sync_results(self, project_id: str, recording_id: str) -> bool:
        """Whether alignments, gaze transfers or a ready synced source exist."""
        recording_dir = self._store.recording_path(project_id, recording_id)
        return self._has_sync_results(project_id, recording_id, recording_dir)

    def require_same_video_if_results(
        self, project_id: str, recording_id: str, identity: tuple[int, int]
    ) -> None:
        """Refuse a different video (size, modified time) while sync results exist."""
        recording_dir = self._store.recording_path(project_id, recording_id)
        self._require_same_video_if_results(project_id, recording_id, recording_dir, identity)

    def _has_sync_results(self, project_id: str, recording_id: str, recording_dir: Path) -> bool:
        from headgaze_v01.application.sync_artifact_queries import has_ready_analysis_source
        from headgaze_v01.application.sync_result_files import (
            _transfer_dirs,
            recording_sync_roots,
            saved_alignments,
        )

        roots = recording_sync_roots(self._store, project_id, recording_id, recording_dir)
        return bool(
            saved_alignments(roots).folders
            or _transfer_dirs(roots)
            or has_ready_analysis_source(recording_dir)
        )

    def _require_same_video_if_results(
        self,
        project_id: str,
        recording_id: str,
        recording_dir: Path,
        identity: tuple[int, int],
    ) -> None:
        """Saved alignments belong to one video; only that same file may be linked again.

        A moved file keeps its size and modified time, so it can be linked again
        after its folder was renamed.
        """
        if not self._has_sync_results(project_id, recording_id, recording_dir):
            return
        if identity in self._known_identities(recording_dir):
            return
        raise HeadGazeError(
            ErrorCode.INVALID_ARGUMENT,
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This recording already has sync results for another external video. Choose that same video file, or delete the sync results in the data panel first.")),
            recoverable=True,
        )

    @staticmethod
    def _known_identities(recording_dir: Path) -> set[tuple[int, int]]:
        known: set[tuple[int, int]] = set()
        link = load_external_video_link(recording_dir)
        if link is not None:
            known.add((link.size_bytes, link.mtime_ns))
        # A video bound through the stream bindings (stream_bindings.json).
        try:
            payload = json.loads((recording_dir / "stream_bindings.json").read_text(encoding="utf-8"))
            bound = payload["bindings"]["external_video"]
            if bound.get("state") == "bound":
                known.add((int(bound["size_bytes"]), int(bound["mtime_ns"])))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # The video's metadata cache records the file the results were made with.
        try:
            payload = json.loads(
                (recording_dir / "derived" / "media_cache" / "action.json").read_text(encoding="utf-8")
            )
            video = payload["signature"]["video"]
            known.add((int(video["size"]), int(video["mtime_ns"])))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return known
