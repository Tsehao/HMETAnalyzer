"""On-demand full identity verification for relative-link imports.

The import path intentionally avoids reading video payloads.  Strict
provenance consumers can call this cancellable service before using those
media as fingerprinted inputs.  Only manifest-declared links are opened, and
the original path is resolved through the narrow relative-media resolver.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Callable

from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.application.relative_media import (
    MEDIA_MANIFEST_NAME,
    _has_any_symlink_component,
    load_relative_media_manifest,
    resolve_declared_media_path,
)
from headgaze_v01.domain.manifests import (
    RecordingManifest,
    RelativeMediaManifest,
    SourceFilesManifest,
)
from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore


@dataclass(frozen=True)
class RelativeMediaIdentityResult:
    project_id: str
    recording_id: str
    total_files: int
    total_bytes: int
    source_hash_sha256: str
    media_files_verified: int
    copied_files_verified: int


class _IdentityChanged(Exception):
    def __init__(self, message: str, project_relative_path: str | None = None) -> None:
        super().__init__(message)
        self.project_relative_path = project_relative_path


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _stable_stat_signature(value: os.stat_result) -> tuple[int, int, int, int]:
    return (
        int(value.st_dev),
        int(value.st_ino),
        int(value.st_size),
        int(value.st_mtime_ns),
    )


def _safe_source_snapshot_path(recording_dir: Path, relative_path: str) -> Path:
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or "\\" in relative_path
        or ":" in relative_path
    ):
        raise _IdentityChanged(f"Unsafe source snapshot path: {relative_path!r}")
    pure = PurePosixPath(relative_path)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise _IdentityChanged(f"Unsafe source snapshot path: {relative_path!r}")
    path = recording_dir / "source" / Path(*pure.parts)
    if _has_any_symlink_component(path):
        raise _IdentityChanged(f"Source snapshot contains a symbolic link: {relative_path}")
    try:
        path.resolve(strict=True).relative_to(recording_dir.resolve(strict=True))
        info = path.lstat()
    except (OSError, ValueError) as error:
        raise _IdentityChanged(f"Source snapshot is missing or outside its recording: {relative_path}") from error
    if not stat.S_ISREG(info.st_mode):
        raise _IdentityChanged(f"Source snapshot is not an ordinary file: {relative_path}")
    return path


def _resolve_identity_media_path(recording_dir: Path, entry) -> Path | None:
    """Keep strict provenance checks local to explicit identity verification.

    Normal media playback follows a working symlink directly. This optional
    legacy verification API must still prove that the bytes it fingerprints
    belong to the declared original file, rather than a retargeted link.
    """
    logical = resolve_declared_media_path(recording_dir, entry.project_relative_path)
    if logical is None:
        return None
    try:
        declared_source = (recording_dir / entry.source_relative_path).resolve(strict=True)
        declared_recording = (recording_dir / entry.source_recording_relative_path).resolve(strict=True)
        manifest = load_relative_media_manifest(recording_dir)
        if manifest is None or entry.source_recording_relative_path != manifest.source_recording_relative_path:
            return None
        common_root = (recording_dir / manifest.common_root_relative_path).resolve(strict=True)
        declared_recording.relative_to(common_root)
        declared_source.relative_to(declared_recording)
        if (
            declared_recording == common_root
            or _has_any_symlink_component(recording_dir / entry.source_recording_relative_path)
            or _has_any_symlink_component(recording_dir / entry.source_relative_path)
            or Path(os.readlink(logical)).is_absolute()
            or logical.resolve(strict=True) != declared_source
            or entry.link_status != "linked"
        ):
            return None
        return logical
    except (OSError, ValueError, RuntimeError, IndexError):
        return None


def _hash_stable_file(
    path: Path,
    *,
    expected_size: int,
    expected_mtime_ns: int | None,
    cancellation: CancellationToken | None,
    progress: Callable[[int], None],
    project_relative_path: str | None = None,
) -> tuple[str, int, tuple[int, int, int, int]]:
    """Hash one file and reject replacement or mutation during the read."""

    try:
        path_stat_before = path.stat()
        if (
            int(path_stat_before.st_size) != int(expected_size)
            or (
                expected_mtime_ns is not None
                and int(path_stat_before.st_mtime_ns) != int(expected_mtime_ns)
            )
        ):
            raise _IdentityChanged(
                f"Source changed since import: {path}", project_relative_path
            )
        if not stat.S_ISREG(path_stat_before.st_mode):
            raise _IdentityChanged(
                f"Source is not an ordinary file: {path}", project_relative_path
            )
        digest = hashlib.sha256()
        total = 0
        with path.open("rb") as stream:
            opened_before = os.fstat(stream.fileno())
            signature_before = _stable_stat_signature(opened_before)
            if signature_before != _stable_stat_signature(path_stat_before):
                raise _IdentityChanged(
                    f"Source was replaced while verification started: {path}",
                    project_relative_path,
                )
            if cancellation is not None and cancellation.is_cancelled():
                raise HeadGazeError(
                    ErrorCode.JOB_CANCELLED,
                    "Source identity verification was cancelled.",
                    recoverable=True,
                )
            while chunk := stream.read(8 * 1024 * 1024):
                if cancellation is not None and cancellation.is_cancelled():
                    raise HeadGazeError(
                        ErrorCode.JOB_CANCELLED,
                        "Source identity verification was cancelled.",
                        recoverable=True,
                    )
                digest.update(chunk)
                total += len(chunk)
                progress(len(chunk))
            opened_after = os.fstat(stream.fileno())
        path_stat_after = path.stat()
    except HeadGazeError:
        raise
    except _IdentityChanged:
        raise
    except OSError as error:
        raise _IdentityChanged(
            f"Could not read source while verifying identity: {path}: {error}",
            project_relative_path,
        ) from error

    if (
        total != int(expected_size)
        or _stable_stat_signature(opened_after) != signature_before
        or _stable_stat_signature(path_stat_after) != signature_before
    ):
        raise _IdentityChanged(
            f"Source changed while its identity was being verified: {path}",
            project_relative_path,
        )
    return digest.hexdigest(), total, signature_before


class RelativeMediaIdentityService:
    """Verify all source inputs pinned by one relative-link recording."""

    def __init__(self, store: FilesystemStore) -> None:
        self._store = store

    def verify_recording(
        self,
        project_id: str,
        recording_id: str,
        *,
        cancellation: CancellationToken | None = None,
        progress_callback: Callable[[object], None] | None = None,
    ) -> RelativeMediaIdentityResult:
        job_id = f"relative_identity_{recording_id}"
        sink = ProgressSink(job_id, callback=progress_callback)
        recording_dir = self._store.recording_path(
            ProjectId(project_id), RecordingId(recording_id)
        )
        manifest_path = self._store.recording_manifest_path(
            ProjectId(project_id), RecordingId(recording_id)
        )
        manifest = self._store.read_json_model(manifest_path, RecordingManifest)
        if manifest.source_summary.storage_mode != "relative_link":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Full source identity verification is only needed for relative-link recordings.",
            )
        media_manifest = load_relative_media_manifest(recording_dir)
        if media_manifest is None or media_manifest.recording_id != recording_id:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                "The relative-media manifest is missing or invalid; source identity cannot be verified.",
            )
        if (
            manifest.source_summary.source_identity_status == "verified"
            and media_manifest.source_identity_status == "verified"
        ):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "This recording's source identity is already verified.",
                recoverable=True,
            )
        source_files = self._store.read_json_model(
            recording_dir / "source_files.json", SourceFilesManifest
        ).root

        try:
            if cancellation is not None and cancellation.is_cancelled():
                raise HeadGazeError(
                    ErrorCode.JOB_CANCELLED,
                    "Source identity verification was cancelled.",
                    recoverable=True,
                )
            media_entries_by_source: dict[str, list] = {}
            for entry in media_manifest.files:
                key = entry.source_relative_path.replace("\\", "/").casefold()
                media_entries_by_source.setdefault(key, []).append(entry)

            if len(media_entries_by_source) + len(source_files) != manifest.source_summary.total_files:
                raise _IdentityChanged(
                    "The source manifest file count does not match the imported recording."
                )

            tasks: list[tuple[str, int, str, object]] = []
            seen_snapshot_paths: set[str] = set()
            for record in source_files:
                rel = record.relative_path.replace("\\", "/").casefold()
                if rel in seen_snapshot_paths:
                    raise _IdentityChanged(
                        f"Duplicate copied source entry: {record.relative_path}"
                    )
                seen_snapshot_paths.add(rel)
                if record.hash_status != "verified" or not record.sha256:
                    raise _IdentityChanged(
                        f"Copied source has no verified import hash: {record.relative_path}"
                    )
                tasks.append(("snapshot", int(record.size_bytes), record.relative_path, record))

            for entries in media_entries_by_source.values():
                canonical = entries[0]
                if any(
                    (entry.observed_size_bytes, entry.observed_mtime_ns)
                    != (canonical.observed_size_bytes, canonical.observed_mtime_ns)
                    for entry in entries
                ):
                    raise _IdentityChanged(
                        f"Media aliases disagree about source metadata: {canonical.source_relative_path}",
                        canonical.project_relative_path,
                    )
                tasks.append(
                    ("media", int(canonical.observed_size_bytes), canonical.source_relative_path, entries)
                )

            total_bytes = sum(item[1] for item in tasks)
            if total_bytes != manifest.source_summary.total_bytes:
                raise _IdentityChanged(
                    "The source manifest byte count does not match the imported recording."
                )
            completed_bytes = 0
            digests: list[str] = []
            verified_inputs: list[
                tuple[Path, tuple[int, int, int, int], str | None]
            ] = []
            updated_at = _now_utc()

            for index, (kind, size_bytes, relative_path, payload) in enumerate(tasks, start=1):
                if cancellation is not None and cancellation.is_cancelled():
                    raise HeadGazeError(
                        ErrorCode.JOB_CANCELLED,
                        "Source identity verification was cancelled.",
                        recoverable=True,
                    )
                file_progress = 0

                def on_chunk(delta: int) -> None:
                    nonlocal completed_bytes, file_progress
                    file_progress += int(delta)
                    done = completed_bytes + file_progress
                    percent = min(
                        99.0,
                        100.0 * done / total_bytes if total_bytes > 0 else 0.0,
                    )
                    sink.emit(
                        stage="identity_check",
                        completed_units=done,
                        total_units=total_bytes,
                        unit="bytes",
                        percent=percent,
                        message_code="SOURCE_IDENTITY_VERIFY_PROGRESS",
                        message_params={
                            "file": relative_path,
                            "current": index,
                            "total": len(tasks),
                        },
                    )

                if kind == "snapshot":
                    record = payload
                    path = _safe_source_snapshot_path(recording_dir, record.relative_path)
                    digest, actual_size, signature = _hash_stable_file(
                        path,
                        expected_size=record.size_bytes,
                        expected_mtime_ns=None,
                        cancellation=cancellation,
                        progress=on_chunk,
                    )
                    if digest != record.sha256:
                        raise _IdentityChanged(
                            f"Copied source snapshot hash mismatch: {record.relative_path}"
                        )
                    verified_inputs.append((path, signature, None))
                else:
                    entries = payload
                    resolved_paths: list[tuple[object, Path]] = []
                    for entry in entries:
                        logical_path = _resolve_identity_media_path(recording_dir, entry)
                        if logical_path is None:
                            raise _IdentityChanged(
                                f"Declared source link is missing, changed, or outside its permitted recording: {entry.project_relative_path}",
                                entry.project_relative_path,
                            )
                        resolved_paths.append((entry, logical_path))
                    canonical_entry, path = resolved_paths[0]
                    canonical_target = path.resolve(strict=True)
                    if any(
                        candidate.resolve(strict=True) != canonical_target
                        for _entry, candidate in resolved_paths[1:]
                    ):
                        raise _IdentityChanged(
                            f"Aliases no longer point to one original media file: {canonical_entry.source_relative_path}",
                            canonical_entry.project_relative_path,
                        )
                    digest, actual_size, signature = _hash_stable_file(
                        path,
                        expected_size=canonical_entry.observed_size_bytes,
                        expected_mtime_ns=canonical_entry.observed_mtime_ns,
                        cancellation=cancellation,
                        progress=on_chunk,
                        project_relative_path=canonical_entry.project_relative_path,
                    )
                    for entry, _logical_path in resolved_paths:
                        entry.sha256 = digest
                        entry.hash_status = "verified"
                        entry.source_identity_status = "verified"
                        entry.checked_at_utc = updated_at
                        entry.diagnostic = None
                    verified_inputs.append(
                        (path, signature, canonical_entry.project_relative_path)
                    )

                if actual_size != size_bytes:
                    raise _IdentityChanged(
                        f"Source size changed while verifying: {relative_path}"
                    )
                digests.append(digest)
                completed_bytes += actual_size
                sink.emit(
                    stage="identity_check",
                    completed_units=completed_bytes,
                    total_units=total_bytes,
                    unit="bytes",
                    percent=min(
                        99.0,
                        100.0 * completed_bytes / total_bytes
                        if total_bytes > 0
                        else 0.0,
                    ),
                    message_code="SOURCE_IDENTITY_FILE_VERIFIED",
                    message_params={
                        "file": relative_path,
                        "current": index,
                        "total": len(tasks),
                    },
                )

            if cancellation is not None and cancellation.is_cancelled():
                raise HeadGazeError(
                    ErrorCode.JOB_CANCELLED,
                    "Source identity verification was cancelled.",
                    recoverable=True,
                )

            # A multi-gigabyte batch can spend minutes hashing later files.
            # Recheck every earlier file and declared link immediately before
            # publishing the recording-level identity.
            media_entries = {
                entry.project_relative_path: entry for entry in media_manifest.files
            }
            for path, expected_signature, project_relative_path in verified_inputs:
                try:
                    if _stable_stat_signature(path.stat()) != expected_signature:
                        raise _IdentityChanged(
                            f"Source changed before identity publication: {path}",
                            project_relative_path,
                        )
                    if project_relative_path is not None:
                        entry = media_entries[project_relative_path]
                        current_link = _resolve_identity_media_path(recording_dir, entry)
                        if (
                            current_link is None
                            or current_link.resolve(strict=True)
                            != path.resolve(strict=True)
                        ):
                            raise _IdentityChanged(
                                "Declared source link changed before identity publication: "
                                + project_relative_path,
                                project_relative_path,
                            )
                    else:
                        _safe_source_snapshot_path(
                            recording_dir,
                            path.relative_to(recording_dir / "source").as_posix(),
                        )
                except _IdentityChanged:
                    raise
                except (OSError, KeyError, ValueError) as error:
                    raise _IdentityChanged(
                        f"Source could not be rechecked before identity publication: {path}",
                        project_relative_path,
                    ) from error

            if len(digests) == 1:
                aggregate = digests[0]
            else:
                aggregate_hasher = hashlib.sha256()
                for digest in sorted(digests):
                    aggregate_hasher.update(digest.encode("utf-8"))
                aggregate = aggregate_hasher.hexdigest()

            media_manifest.source_identity_status = "verified"
            self._store.write_json_atomic(recording_dir / MEDIA_MANIFEST_NAME, media_manifest)
            verified_summary = manifest.source_summary.model_copy(
                update={
                    "source_hash_sha256": aggregate,
                    "source_identity_status": "verified",
                }
            )
            verified_manifest = manifest.model_copy(
                update={"source_summary": verified_summary, "updated_at_utc": updated_at}
            )
            self._store.write_json_atomic(manifest_path, verified_manifest)
            sink.emit(
                stage="identity_check",
                completed_units=total_bytes,
                total_units=total_bytes,
                unit="bytes",
                percent=100.0,
                message_code="SOURCE_IDENTITY_VERIFY_COMPLETED",
                message_params={"files": len(tasks), "bytes": total_bytes},
            )
            return RelativeMediaIdentityResult(
                project_id=project_id,
                recording_id=recording_id,
                total_files=len(tasks),
                total_bytes=total_bytes,
                source_hash_sha256=aggregate,
                media_files_verified=len(media_entries_by_source),
                copied_files_verified=len(source_files),
            )
        except HeadGazeError:
            raise
        except _IdentityChanged as error:
            self._persist_failed_identity(
                recording_dir,
                manifest_path,
                manifest,
                media_manifest,
                error,
            )
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                str(error),
                recoverable=True,
                suggested_action="Restore the original recording unchanged or reopen the project after checking its source path.",
            ) from error
        except Exception as error:
            self._persist_failed_identity(
                recording_dir,
                manifest_path,
                manifest,
                media_manifest,
                _IdentityChanged(f"Source identity verification failed: {error}"),
            )
            if isinstance(error, HeadGazeError):
                raise
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Source identity verification failed: {error}",
                recoverable=True,
            ) from error

    def _persist_failed_identity(
        self,
        recording_dir: Path,
        manifest_path: Path,
        recording_manifest: RecordingManifest,
        media_manifest: RelativeMediaManifest,
        error: _IdentityChanged,
    ) -> None:
        now = _now_utc()
        media_manifest.source_identity_status = "failed"
        if error.project_relative_path:
            for entry in media_manifest.files:
                if entry.project_relative_path == error.project_relative_path:
                    # Keep the declared relationship intact so the operator
                    # can restore the original source and retry. The resolver
                    # independently checks the actual target and its observed
                    # size/mtime on every attempt.
                    entry.hash_status = "failed"
                    entry.source_identity_status = "failed"
                    entry.checked_at_utc = now
                    entry.diagnostic = str(error)
        self._store.write_json_atomic(recording_dir / MEDIA_MANIFEST_NAME, media_manifest)
        failed_summary = recording_manifest.source_summary.model_copy(
            update={"source_hash_sha256": None, "source_identity_status": "failed"}
        )
        failed_manifest = recording_manifest.model_copy(
            update={"source_summary": failed_summary, "updated_at_utc": now}
        )
        self._store.write_json_atomic(manifest_path, failed_manifest)
