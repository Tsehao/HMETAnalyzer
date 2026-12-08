"""Shared external-video resolver for the V01 application layer.

Every consumer used to carry its own hardcoded basename list with different
case handling, so the same recording could resolve to different files (or no
file at all) depending on which service asked first.  This module is the
single source for external-video discovery:

- one unified basename list (extension-less stems), case-insensitive matching;
- deterministic priority order, ``source/`` before the recording root;
- working video symlinks are followed directly without identity manifests;
- explicit bindings always win — callers must check manifest-pinned /
  READY-source identities *before* consulting this resolver (plan §4.2).

The frozen gaze-transfer pipeline keeps its internal lookup; services may
pass the resolved paths explicitly through the pipeline ``Config`` fields
added in the same change (absent fields keep the legacy behaviour untouched).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from headgaze_v01.application.external_video_link import linked_external_video
from headgaze_v01.application.relative_media import resolve_declared_media_path

# Canonical priority order.  `sceneaction` first matches the historical
# default so existing recordings resolve exactly as before.
DEFAULT_EXTERNAL_VIDEO_STEMS: tuple[str, ...] = (
    "sceneaction",
    "actionview",
    "action",
    "external",
    "external_camera",
)


def stems_from_provider(provider: object) -> tuple[str, ...] | None:
    """Resolve the configured stems from a wired provider callable.

    Contract shared by every consumer (settings batch B):

    - no provider (or a non-callable) → ``None``: the caller keeps the
      built-in :data:`DEFAULT_EXTERNAL_VIDEO_STEMS`;
    - a provider returning a tuple → that tuple verbatim.  An **empty
      tuple means auto-discovery is disabled** (``video.
      auto_discover_external_video`` off, or an intentionally cleared
      search-name list) and the resolver must find nothing — it must not
      silently fall back to the defaults.
    """
    if callable(provider):
        return tuple(provider() or ())
    return None


@dataclass(frozen=True)
class ExternalVideoResolution:
    """Detailed outcome for one recording directory.

    ``candidates`` lists every matching file in deterministic priority order;
    a directory with more than one distinct video is ``ambiguous`` and must
    be resolved by an explicit user binding rather than a silent first pick.
    """

    candidates: tuple[Path, ...]
    recording_dir: Path | None

    @property
    def status(self) -> str:
        if not self.candidates:
            return "NOT_FOUND"
        if len({path.name.lower() for path in self.candidates}) > 1:
            return "AMBIGUOUS"
        return "FOUND"

    @property
    def path(self) -> Path | None:
        """The deterministic pick (highest-priority candidate), or ``None``."""
        return self.candidates[0] if self.candidates else None


@dataclass(frozen=True)
class ExternalVideoCandidateMatch:
    """One candidate file plus the reason it matched (settings §4.2 dry run).

    ``stem`` is the configured (lowercased) basename that matched and
    ``location`` is ``"source"`` or ``"root"`` — the search order root the
    file was found under.
    """

    path: Path
    stem: str
    location: str


def _iter_candidate_matches(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None,
) -> list[ExternalVideoCandidateMatch]:
    if recording_dir is None:
        return []
    directory = Path(recording_dir)
    if not directory.is_dir():
        return []
    # None = no configured list (built-in defaults); an explicit empty tuple
    # means discovery is disabled (see stems_from_provider).
    if stems is None:
        stems = DEFAULT_EXTERNAL_VIDEO_STEMS
    elif not stems:
        return []
    matches: list[ExternalVideoCandidateMatch] = []
    seen: set[str] = set()
    for location_name, parent in (("source", directory / "source"), ("root", directory)):
        try:
            if not parent.is_dir():
                continue
            entries = frozenset(entry.name for entry in parent.iterdir())
        except OSError:
            continue
        for stem in stems:
            lowered_stem = str(stem or "").strip().lower()
            if not lowered_stem or any(
                separator in lowered_stem for separator in ("/", "\\", ":")
            ):
                continue
            for entry in sorted(entries):
                lowered = entry.lower()
                for extension in (".mp4", ".mov", ".m4v"):
                    if lowered == f"{lowered_stem}{extension}":
                        candidate = parent / entry
                        if candidate.is_symlink():
                            try:
                                project_relative = candidate.relative_to(directory).as_posix()
                            except ValueError:
                                break
                            declared = resolve_declared_media_path(
                                directory, project_relative
                            )
                            if declared is None:
                                break
                            candidate = declared
                        elif not candidate.is_file():
                            break
                        resolved = os.path.normcase(os.path.abspath(candidate))
                        if resolved not in seen:
                            seen.add(resolved)
                            matches.append(
                                ExternalVideoCandidateMatch(
                                    candidate, lowered_stem, location_name
                                )
                            )
                        break
    return matches


def iter_external_video_candidates(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None = None,
) -> tuple[Path, ...]:
    """Return every external-video candidate under ``recording_dir``.

    Search order: ``recording_dir/source`` first, then the recording root.
    Matching is extension-case-insensitive across common video extensions.
    Working symlinks are returned without an identity-validation prerequisite.
    A video the user chose for this recording wins and is the only candidate,
    even when the name search is turned off. A stream binding comes first: a
    bound video is the only candidate, and an unbound stream, or a bound video
    that is missing or has changed, has none.
    """
    # Imported here: stream_bindings imports this module.
    from headgaze_v01.application.stream_bindings import (
        STREAM_EXTERNAL_VIDEO,
        load_stream_bindings,
        resolve_stream,
    )

    bindings = load_stream_bindings(recording_dir)
    if STREAM_EXTERNAL_VIDEO in bindings.bindings:
        stream = resolve_stream(recording_dir, STREAM_EXTERNAL_VIDEO, bindings=bindings)
        return (stream.path,) if stream.status == "bound" and stream.path is not None else ()
    linked = linked_external_video(recording_dir)
    if linked is not None:
        return (linked,)
    return tuple(match.path for match in _iter_candidate_matches(recording_dir, stems))


def named_external_video_candidates(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None = None,
) -> tuple[Path, ...]:
    """Candidates found by file name only, ignoring any hand-picked video."""
    return tuple(match.path for match in _iter_candidate_matches(recording_dir, stems))


def describe_external_video_candidates(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None = None,
) -> tuple[ExternalVideoCandidateMatch, ...]:
    """Read-only dry run: candidates plus the reason each one matched.

    Same search order and priority as :func:`iter_external_video_candidates`
    (the first stem hitting a file is reported); used by the settings-page
    discovery dry run and any future diagnostics surface.
    """
    return tuple(_iter_candidate_matches(recording_dir, stems))


def resolve_external_video(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None = None,
) -> Path | None:
    """Return the deterministic external-video pick, or ``None``.

    Legacy-compatible helper for consumers whose public API returns a single
    path.  Deterministic priority keeps existing single-candidate recordings
    on exactly the same file as before.
    """
    candidates = iter_external_video_candidates(recording_dir, stems)
    return candidates[0] if candidates else None


def resolve_external_video_detailed(
    recording_dir: Path | None,
    stems: tuple[str, ...] | None = None,
) -> ExternalVideoResolution:
    """Full status resolution (FOUND / AMBIGUOUS / NOT_FOUND)."""
    directory = Path(recording_dir) if recording_dir is not None else None
    return ExternalVideoResolution(
        candidates=iter_external_video_candidates(directory, stems),
        recording_dir=directory,
    )
