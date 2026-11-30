"""Read-only media links to original recordings.

Playback follows working project-side links directly. Optional manifests
record provenance but do not gate video discovery or source availability.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from headgaze_v01.domain.manifests import RelativeMediaManifest
from headgaze_v01.domain.manifests import RecordingManifest


VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mpg", ".mpeg", ".ts"}
)
AUDIO_EXTENSIONS = frozenset(
    {".aac", ".wav", ".m4a", ".mp3", ".flac", ".ogg"}
)
MEDIA_MANIFEST_NAME = "media_links.json"


def is_video_media(path: Path) -> bool:
    return Path(path).suffix.casefold() in VIDEO_EXTENSIONS


def is_audio_media(path: Path) -> bool:
    return Path(path).suffix.casefold() in AUDIO_EXTENSIONS


def is_relative_linked_media(path: Path) -> bool:
    return is_video_media(path) or is_audio_media(path)


def media_role_for_path(path: Path) -> str:
    if is_audio_media(path):
        return "audio"
    stem = Path(path).stem.casefold().replace("-", "_")
    if stem in {"scene", "sceneview", "scene_video", "world", "session_merged"}:
        return "scene"
    if stem in {"eye", "eyevideo", "eye_video", "pupil", "pupil_video"}:
        return "eye"
    if stem in {"eye_left", "left_eye", "lefteye"}:
        return "eye_left"
    if stem in {"eye_right", "right_eye", "righteye"}:
        return "eye_right"
    if stem in {"sceneaction", "action", "actionview", "external", "external_camera"}:
        return "external"
    return "video"


def _safe_relative(value: str, *, allow_parent: bool) -> Path | None:
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
    ):
        return None
    pure = PurePosixPath(value)
    if pure.is_absolute() or pure.drive or any(part in {"", "."} for part in pure.parts):
        return None
    if not allow_parent and ".." in pure.parts:
        return None
    return Path(*pure.parts)


def load_relative_media_manifest(recording_dir: Path) -> RelativeMediaManifest | None:
    recording = Path(recording_dir)
    manifest_path = recording / MEDIA_MANIFEST_NAME
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return None
    try:
        return RelativeMediaManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError, TypeError):
        return None


def relative_source_identity_status(
    recording_dir: Path,
    relative_manifest: RelativeMediaManifest | None = None,
) -> str:
    """Return the strict global identity state for a relative-link recording.

    Both manifests must agree before consumers can treat source identity as
    verified. This keeps a crash between the two atomic file replacements
    safely pending.
    """
    media_manifest = relative_manifest or load_relative_media_manifest(recording_dir)
    if media_manifest is None:
        return "verified"
    recording_manifest_path = Path(recording_dir) / "manifest.json"
    try:
        recording_manifest = RecordingManifest.model_validate_json(
            recording_manifest_path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError, TypeError):
        return "failed"
    states = (
        media_manifest.source_identity_status,
        recording_manifest.source_summary.source_identity_status,
    )
    if "failed" in states:
        return "failed"
    if states == ("verified", "verified"):
        return "verified"
    return "pending"


def _has_symlink_component(root: Path, candidate: Path) -> bool:
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in relative.parts:
        current = current / part
        try:
            if current.is_symlink() or bool(
                getattr(current, "is_junction", lambda: False)()
            ):
                return True
        except OSError:
            return True
    return False


def _absolute_without_resolving(path: Path) -> Path:
    """Normalize dot segments while preserving symlink components for checks."""

    return Path(os.path.abspath(os.fspath(path)))


def _has_any_symlink_component(candidate: Path) -> bool:
    absolute = _absolute_without_resolving(candidate)
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            if current.is_symlink() or bool(
                getattr(current, "is_junction", lambda: False)()
            ):
                return True
        except OSError:
            return True
    return False


def resolve_declared_media_path(
    recording_dir: Path,
    project_relative_path: str,
    *,
    media_role: str | None = None,
    relative_manifest: RelativeMediaManifest | None = None,
) -> Path | None:
    """Return a working media link without requiring an identity manifest.

    The project-relative name must stay inside the recording. The operating
    system follows the link to the original video; imported size, mtime,
    hash state and historical target declarations do not gate media reads.
    ``media_role`` and ``relative_manifest`` remain accepted for callers
    that also use the optional provenance metadata.
    """
    recording = _absolute_without_resolving(Path(recording_dir))
    project_rel = _safe_relative(project_relative_path, allow_parent=False)
    if project_rel is None:
        return None
    link_path = recording / project_rel
    try:
        if not recording.is_dir() or _has_symlink_component(recording, link_path.parent):
            return None
        if not link_path.is_symlink() or not link_path.is_file():
            return None
        return link_path
    except (OSError, ValueError, RuntimeError):
        return None


def create_relative_symlink(
    source_file: Path,
    link_path: Path,
    *,
    link_base: Path | None = None,
) -> None:
    """Create one direct relative file symlink; never fall back to copying."""

    source_input = Path(source_file)
    if source_input.is_symlink():
        raise OSError(f"Media source is a symbolic link: {source_file}")
    source = source_input.resolve(strict=True)
    if not source.is_file():
        raise OSError(f"Media source is not an ordinary file: {source_file}")
    link = Path(link_path)
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        if link.is_symlink():
            link.unlink()
        else:
            raise FileExistsError(f"Refusing to replace non-link media path: {link}")
    base_link = Path(link_base) if link_base is not None else link
    relative_target = os.path.relpath(source, base_link.parent.resolve())
    link.symlink_to(relative_target, target_is_directory=False)

