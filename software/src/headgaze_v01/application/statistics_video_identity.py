"""Scene-video fingerprint resolution pinned by Statistics sources.

Relative-link recordings are fingerprinted only through their verified media
manifest; legacy recordings may fall back to a bounded local hash.  The
functions return plain strings and never build DTOs.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from headgaze_v01.application.relative_media import (
    load_relative_media_manifest,
    relative_source_identity_status,
    resolve_declared_media_path,
)
from headgaze_v01.domain.manifests import RecordingManifest


def is_sha256_digest(value: object) -> bool:
    """Return whether a source-provided fingerprint is a complete SHA-256."""
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(character in "0123456789abcdef" for character in value.casefold())


def resolve_scene_video_fingerprint(recording_dir: Path) -> str:
    """Resolve a trusted video fingerprint without rehashing relative media.

    Relative-link imports are fingerprinted only by their verified source
    identity. Pending or failed identity stays empty so Statistics keeps
    blocking snapshots that lack a trustworthy video fingerprint.
    """
    candidates = (
        recording_dir / "source" / "sceneview.mp4",
        recording_dir / "sceneview.mp4",
        recording_dir / "source" / "scene_video.mp4",
    )
    relative_manifest = load_relative_media_manifest(recording_dir)
    if relative_manifest is not None:
        if relative_source_identity_status(recording_dir, relative_manifest) != "verified":
            return ""
        for path in candidates:
            try:
                relative_path = path.relative_to(recording_dir).as_posix()
            except ValueError:
                continue
            entry = next(
                (
                    item
                    for item in relative_manifest.files
                    if item.project_relative_path == relative_path
                    and item.media_role == "scene"
                ),
                None,
            )
            if entry is None:
                continue
            digest = str(entry.sha256 or "").strip().casefold()
            if (
                entry.source_identity_status != "verified"
                or entry.hash_status != "verified"
                or not is_sha256_digest(digest)
                or resolve_declared_media_path(
                    recording_dir, relative_path, media_role="scene"
                ) is None
            ):
                return ""
            return digest
        return ""

    # A missing or malformed media_links.json must not turn a relative
    # recording into a legacy copy-all input. The recording manifest is
    # the independent storage-mode authority, and even an orphaned media
    # manifest marker is enough to fail closed.
    media_manifest_path = recording_dir / "media_links.json"
    if media_manifest_path.exists() or media_manifest_path.is_symlink():
        return ""
    try:
        recording_manifest = RecordingManifest.model_validate_json(
            (recording_dir / "manifest.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError, TypeError):
        recording_manifest = None
    if (
        recording_manifest is not None
        and recording_manifest.source_summary.storage_mode == "relative_link"
    ):
        return ""
    # Without a valid relative manifest, never follow an unowned scene
    # symlink into the raw-data tree and hash its full contents.
    if any(path.is_symlink() for path in candidates):
        return ""
    for path in candidates:
        if path.exists():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()
    return ""
