from __future__ import annotations

import time
import hashlib
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
import logging
import shutil
import uuid
from typing import Callable, Optional

from headgaze_v01.api.contracts import (
    ImportStoragePreflightRequest,
    ImportStoragePreflightResponse,
    InspectSourceRequest,
    JobSummary,
    ProgressEvent,
    SourceInspection,
    StartImportRequest,
)
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.application.jobs import CancellationToken, ProgressSink
from headgaze_v01.application.mappers import map_adapter_inspection_to_dto
from headgaze_v01.application.media_resolver import iter_external_video_candidates
from headgaze_v01.conversion.canonical_projection import apply_canonical_projections
from headgaze_v01.conversion.frame_mapper import build_frame_timeline
from headgaze_v01.conversion.gaze_converter import GazeConverter
from headgaze_v01.conversion.gaze_field_reader import get_field_reader
from headgaze_v01.domain.enums import JobStatus, PackageStatus
from headgaze_v01.domain.ids import ProjectId, new_import_run_id, new_recording_id
from headgaze_v01.domain.manifests import (
    ImportRunRecord,
    RecordingManifest,
    SourceFileRecord,
    SourceFilesManifest,
    SourceSummary,
    RelativeMediaFileRecord,
    RelativeMediaManifest,
)
from headgaze_v01.application.relative_media import (
    MEDIA_MANIFEST_NAME,
    _has_any_symlink_component,
    create_relative_symlink,
    is_relative_linked_media,
    is_video_media,
    media_role_for_path,
)
from headgaze_v01.infrastructure.atomic_package import StagingPackage
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.hashing import (
    copy_with_sha256,
    link_with_sha256,
    sha256_file,
)
from headgaze_v01.infrastructure.media_probe import FrameCountPolicy, probe_media_file
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.adapters.base import AdapterError
from headgaze_v01.adapters.mindlink_mapping import discover_mindlink_segments
from headgaze_v01.adapters.registry import AdapterRegistry, get_global_registry
from headgaze_v01.conversion.mindlink_staging import ensure_mindlink_merged_video
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)

_MAX_UNCLASSIFIED_COPY_BYTES = 64 * 1024 * 1024
_SNAPSHOT_INPUT_EXTENSIONS = frozenset(
    {
        ".csv",
        ".tsv",
        ".json",
        ".ndjson",
        ".yaml",
        ".yml",
        ".xml",
        ".ini",
        ".cfg",
        ".conf",
        ".toml",
        ".txt",
        ".log",
        ".parquet",
    }
)


def _validate_relative_link_copy_inventory(
    inventory: list[tuple[Path, str, os.stat_result]],
) -> None:
    """Reject large opaque binaries until a read-only consumer is declared."""
    oversized = [
        (relative, int(file_stat.st_size))
        for path, relative, file_stat in inventory
        if int(file_stat.st_size) > _MAX_UNCLASSIFIED_COPY_BYTES
        and Path(path).suffix.casefold() not in _SNAPSHOT_INPUT_EXTENSIONS
    ]
    if not oversized:
        return
    preview = ", ".join(
        f"{relative} ({size / (1024 * 1024):.1f} MiB)"
        for relative, size in oversized[:5]
    )
    extra = len(oversized) - 5
    if extra > 0:
        preview += CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", ", and {extra} more file(s)"), extra=extra)
    raise HeadGazeError(
        ErrorCode.INVALID_ARGUMENT,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Relative-link import cannot handle unrecognized binary attachments larger than 64 MiB yet. Move them out and try again: {preview}. Videos are linked relatively; CSV, JSON, config and table snapshots are copied and verified."), preview=preview),
        recoverable=True,
        suggested_action=(
            CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Confirm the attachments are not inputs of this recording, then move them out of the recording folder. If they must travel with the project, implement and verify read-only reference support for that attachment type first."))
        ),
    )

_EXCLUDED_SOURCE_DIRS = frozenset(
    {"projects", ".staging", "staging", ".hmet_staging", "__pycache__", ".cache"}
)


def _inventory_source_files(source_dir: Path) -> list[tuple[Path, Path, os.stat_result]]:
    """Inventory ordinary raw files without entering app-generated folders."""

    files: list[tuple[Path, Path, os.stat_result]] = []
    for root, directory_names, file_names in os.walk(source_dir, topdown=True, followlinks=False):
        current = Path(root)
        kept_directories: list[str] = []
        for name in sorted(directory_names, key=str.casefold):
            child = current / name
            if name.casefold() in _EXCLUDED_SOURCE_DIRS:
                continue
            if child.is_symlink() or bool(getattr(child, "is_junction", lambda: False)()):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Symlinked directories are not allowed in source data: '{child}'",
                )
            kept_directories.append(name)
        directory_names[:] = kept_directories

        for name in sorted(file_names, key=str.casefold):
            path = current / name
            try:
                file_stat = path.lstat()
            except OSError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Could not read source file metadata for '{path}': {error}",
                ) from error
            if stat.S_ISLNK(file_stat.st_mode):
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Symlinks are not allowed in source directory: '{path}'",
                )
            if stat.S_ISREG(file_stat.st_mode):
                files.append((path, path.relative_to(source_dir), file_stat))
    files.sort(key=lambda entry: entry[1].as_posix().casefold())
    return files


def _relative_posix(path: Path) -> str:
    return Path(path).as_posix()


def _preflight_relative_link_capability(
    source_file: Path,
    workspace_root: Path,
    destination_dir: Path,
) -> None:
    """Verify file-symlink creation on the destination volume without copying data."""

    probe_link: Path | None = None
    try:
        source_device = os.stat(source_file).st_dev
        workspace_device = os.stat(workspace_root).st_dev
        destination_root = destination_dir if destination_dir.exists() else workspace_root
        destination_device = os.stat(destination_root).st_dev
        if source_device != workspace_device or destination_device != workspace_device:
            raise OSError("source and project folders are on different volumes")

        probe_link = destination_root / f".relative-link-check-{uuid.uuid4().hex}"
        relative_source = os.path.relpath(source_file, probe_link.parent)
        probe_link.symlink_to(relative_source, target_is_directory=False)
        if (
            not probe_link.is_symlink()
            or probe_link.resolve(strict=True) != source_file.resolve(strict=True)
        ):
            raise OSError("created link did not resolve to the source file")
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            message = (
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "This Windows process has no permission to create file symbolic links (WinError 1314). Relative-link import stopped and did not fall back to copying."))
            )
            suggested_action = (
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Turn on Developer Mode in Windows Settings, or ask an administrator to grant this account permission to create symbolic links, then check again and retry."))
            )
        else:
            message = (
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The required relative file links cannot be created at this storage location; the import stopped and did not fall back to copying. Details: {error}"), error=error)
            )
            suggested_action = (
                CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Make sure the source data and the project are on the same volume and that this account can create file symbolic links in the project workspace."))
            )
        raise HeadGazeError(
            ErrorCode.IMPORT_STORAGE_PREFLIGHT_FAILED,
            message,
            recoverable=True,
            suggested_action=suggested_action,
        ) from error
    finally:
        if probe_link is not None:
            try:
                probe_link.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove relative-link preflight probe %s", probe_link)


def _first_regular_source_file(source_dir: Path) -> Path | None:
    """Find a real source file for a short capability probe without reading it."""

    for root, directory_names, file_names in os.walk(
        source_dir, topdown=True, followlinks=False
    ):
        current = Path(root)
        directory_names[:] = [
            name
            for name in sorted(directory_names, key=str.casefold)
            if name.casefold() not in _EXCLUDED_SOURCE_DIRS
            and not (current / name).is_symlink()
            and not bool(getattr(current / name, "is_junction", lambda: False)())
        ]
        for name in sorted(file_names, key=str.casefold):
            candidate = current / name
            try:
                mode = candidate.lstat().st_mode
            except OSError:
                continue
            if stat.S_ISREG(mode):
                return candidate
    return None

class ImportService:
    def __init__(
        self,
        store: FilesystemStore,
        registry: Optional[AdapterRegistry] = None,
        *,
        scene_video_cache_seed: Callable[..., bool] | None = None,
    ) -> None:
        self.store = store
        self.registry = registry or get_global_registry()
        self._scene_video_cache_seed = scene_video_cache_seed

    def preflight_storage(
        self, request: ImportStoragePreflightRequest
    ) -> ImportStoragePreflightResponse:
        """Check global storage capability before project creation or batch import."""

        if request.storage_mode == "copy_all":
            return ImportStoragePreflightResponse(
                storage_mode=request.storage_mode,
                ready=True,
            )

        source_input = Path(request.source_dir).expanduser()
        if _has_any_symlink_component(source_input):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Relative-link imports require an ordinary source path without symlinked folders.",
            )
        source_dir = source_input.resolve()
        if not source_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Source directory '{request.source_dir}' does not exist",
            )
        try:
            source_dir.relative_to(self.store.workspace_root)
            if source_dir == self.store.workspace_root:
                raise ValueError("source folder is the common root itself")
        except ValueError as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Relative-link imports require the source recording under the project data root.",
            ) from error

        source_file = _first_regular_source_file(source_dir)
        if source_file is None:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"No readable files found in source directory '{source_dir}'",
            )

        logger.info(
            "Relative-link storage preflight started source_dir=%s workspace_root=%s",
            source_dir,
            self.store.workspace_root,
        )
        try:
            _preflight_relative_link_capability(
                source_file,
                self.store.workspace_root,
                self.store.workspace_root,
            )
        except HeadGazeError as error:
            logger.error(
                "Relative-link storage preflight failed source_dir=%s source_file=%s "
                "workspace_root=%s error_code=%s message=%s suggested_action=%s",
                source_dir,
                source_file,
                self.store.workspace_root,
                error.code.value,
                error.message,
                error.suggested_action,
            )
            raise
        logger.info(
            "Relative-link storage preflight passed source_dir=%s workspace_root=%s",
            source_dir,
            self.store.workspace_root,
        )
        return ImportStoragePreflightResponse(
            storage_mode=request.storage_mode,
            ready=True,
        )

    def inspect_source(self, request: InspectSourceRequest) -> SourceInspection:
        source_dir = Path(request.source_dir).resolve()
        logger.info(
            "Source inspection started source_dir=%s adapter_id=%s",
            source_dir,
            request.adapter_id,
        )
        if not source_dir.exists() or not source_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Source directory '{request.source_dir}' does not exist",
            )

        requested_adapter = (request.adapter_id or "").strip()
        if requested_adapter and requested_adapter.casefold() != "auto":
            try:
                adapter = self.registry.get(requested_adapter)
            except (AdapterError, HeadGazeError):
                raise HeadGazeError(
                    ErrorCode.ADAPTER_NOT_RECOGNIZED,
                    f"Specified adapter '{request.adapter_id}' is not recognized",
                )
        else:
            try:
                adapter, _ = self.registry.detect(source_dir)
            except Exception as e:
                raise HeadGazeError(
                    ErrorCode.ADAPTER_NOT_RECOGNIZED,
                    f"No suitable device adapter recognized for '{source_dir}': {e}",
                ) from e

        inspection = adapter.inspect(source_dir)
        result = map_adapter_inspection_to_dto(inspection)
        logger.info(
            "Source inspection completed source_dir=%s matched=%s blocking_issue_count=%s",
            source_dir,
            result.matched,
            len(result.blocking_issues),
        )
        return result

    def execute_import_job(
        self,
        request: StartImportRequest,
        cancellation: Optional[CancellationToken] = None,
        progress_callback: Optional[Callable[[ProgressEvent], None]] = None,
    ) -> JobSummary:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        project_id = ProjectId(request.project_id)
        job_started_perf = time.perf_counter()
        logger.info(
            "Import job started job_id=%s project_id=%s source_dir=%s adapter_id=%s",
            job_id,
            request.project_id,
            request.source_dir,
            request.adapter_id,
        )

        # Confirm project exists
        project_manifest_path = self.store.project_manifest_path(project_id)
        if not project_manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{request.project_id}' does not exist",
            )

        source_input = Path(request.source_dir).expanduser()
        if request.storage_mode == "relative_link" and _has_any_symlink_component(source_input):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Relative-link imports require an ordinary source path without symlinked folders.",
            )
        source_dir = source_input.resolve()
        if not source_dir.exists() or not source_dir.is_dir():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Source directory '{request.source_dir}' does not exist",
            )

        # Reject importing from inside project directory
        project_dir = self.store.project_path(project_id)
        try:
            source_dir.relative_to(project_dir)
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Source directory cannot be located inside the target project directory",
            )
        except ValueError:
            pass

        # Detect adapter and enforce inspection
        requested_adapter = (request.adapter_id or "").strip()
        if requested_adapter and requested_adapter.casefold() != "auto":
            adapter = self.registry.get(requested_adapter)
        else:
            adapter, _ = self.registry.detect(source_dir)

        inspection = adapter.inspect(source_dir)
        if inspection.blocking_issues:
            issues_msg = "; ".join([iss.message for iss in inspection.blocking_issues])
            raise HeadGazeError(
                ErrorCode.REQUIRED_FILE_MISSING,
                f"Cannot import source: blocking issues found during adapter inspection: {issues_msg}",
                suggested_action="Ensure all required files are present in the source directory.",
            )
        if not inspection.matched:
            raise HeadGazeError(
                ErrorCode.ADAPTER_NOT_RECOGNIZED,
                f"Source directory '{source_dir}' does not match adapter '{adapter.descriptor.adapter_id}'",
            )

        sink = ProgressSink(job_id, callback=progress_callback)
        sink.emit(
            stage="inventory",
            completed_units=0,
            total_units=None,
            unit="files",
            percent=0.0,
            message_code="IMPORT_INVENTORY_STARTED",
        )

        # Relative-link mode confines raw inputs to the same common root as
        # projects.  This is the only read boundary expansion: the general
        # filesystem path guard remains unchanged.
        if request.storage_mode == "relative_link":
            try:
                source_dir.relative_to(self.store.workspace_root)
                if source_dir == self.store.workspace_root:
                    raise ValueError("source folder is the common root itself")
            except ValueError as error:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "Relative-link imports require the source recording under the project data root.",
                ) from error

        if adapter.descriptor.adapter_id == "mindlink":
            segments = discover_mindlink_segments(source_dir)
            if len(segments.video_files) > 1:
                sink.emit(
                    stage="inventory",
                    completed_units=0,
                    total_units=None,
                    unit="segments",
                    percent=0.0,
                    message_code="MINDLINK_VIDEO_MERGE_STARTED",
                    message_params={"segments": len(segments.video_files)},
                )
                ensure_mindlink_merged_video(source_dir, segments.video_files)

        source_inventory = _inventory_source_files(source_dir)
        if not source_inventory:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"No readable files found in source directory '{source_dir}'",
            )

        media_inventory = [
            (path, relative, file_stat)
            for path, relative, file_stat in source_inventory
            if request.storage_mode == "relative_link" and is_relative_linked_media(path)
        ]
        copy_inventory = [
            (path, relative, file_stat)
            for path, relative, file_stat in source_inventory
            if not (request.storage_mode == "relative_link" and is_relative_linked_media(path))
        ]
        if request.storage_mode == "relative_link":
            _validate_relative_link_copy_inventory(copy_inventory)
        source_total_bytes = sum(int(entry[2].st_size) for entry in source_inventory)
        required_disk_bytes = sum(int(entry[2].st_size) for entry in copy_inventory)
        linked_bytes = sum(int(entry[2].st_size) for entry in media_inventory)

        if request.storage_mode == "relative_link":
            # Fail before staging/copying if the target volume cannot create
            # file symlinks.  There is deliberately no copy fallback.
            probe_source = media_inventory[0][0] if media_inventory else source_inventory[0][0]
            _preflight_relative_link_capability(
                probe_source,
                self.store.workspace_root,
                project_dir,
            )

        # Check target disk space
        try:
            free_bytes = shutil.disk_usage(project_dir.parent).free
            if free_bytes < required_disk_bytes * 2:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Insufficient disk space: required {required_disk_bytes * 2} bytes, but only {free_bytes} bytes free",
                    recoverable=True,
                    suggested_action="Free up disk space on target volume and try again.",
                )
        except OSError:
            pass

        logger.info(
            "Import inventory complete job_id=%s files=%s bytes=%s elapsed_s=%.3f",
            job_id,
            len(source_inventory),
            source_total_bytes,
            time.perf_counter() - job_started_perf,
        )

        recording_id = new_recording_id()
        target_recording_dir = self.store.recording_path(project_id, recording_id)
        # Short recording IDs are random: never reuse a folder a recording (or a
        # deleted recording's run results) already has.
        for _attempt in range(20):
            if not target_recording_dir.exists() and not self.store.project_derived_runs_recording_dir(
                project_id, recording_id
            ).exists():
                break
            recording_id = new_recording_id()
            target_recording_dir = self.store.recording_path(project_id, recording_id)
        planned_paths: list[Path] = [
            target_recording_dir / "manifest.json",
            target_recording_dir / "import_run.json",
            target_recording_dir / "source_files.json",
            target_recording_dir / "gaze_samples.parquet",
        ]
        planned_paths.extend(
            target_recording_dir / "source" / relative
            for _src_file, relative, _file_stat in source_inventory
        )
        ensure_path_budget(planned_paths, operation="import recording")

        # Create Staging Package
        staging = StagingPackage(self.store, project_id, job_id)
        staging.initialize()

        started_at = datetime.now(timezone.utc)
        total_files = len(source_inventory)
        copied_bytes = 0  # bytes processed; drives progress
        hard_linked_bytes = 0
        file_hashes: list[str] = []
        source_records: list[SourceFileRecord] = []
        relative_media_manifest: RelativeMediaManifest | None = None

        try:
            # Copy progress is based on bytes for both storage modes.  File
            # counts are never mixed into the percentage denominator.
            copy_started_perf = time.perf_counter()
            last_byte_emit_perf: Optional[float] = None
            bytes_since_last_emit = 0

            # 1. Copy all small source inputs (or every input for the legacy
            # copy_all API).  Video media in relative_link mode is linked in
            # the next phase without reading its payload.
            total_copy_files = len(copy_inventory)
            for current_copy_file, (src_file, rel_path, file_stat) in enumerate(
                copy_inventory, start=1
            ):
                if cancellation and cancellation.is_cancelled():
                    staging.cancel()
                    logger.warning("Import job cancelled job_id=%s", job_id)
                    return JobSummary(
                        job_id=job_id,
                        status=JobStatus.CANCELLED,
                        project_id=request.project_id,
                        started_at_utc=started_at,
                        completed_at_utc=datetime.now(timezone.utc),
                        error_code=ErrorCode.JOB_CANCELLED.value,
                        error_message="Import job cancelled by user",
                    )

                if ".." in rel_path.parts:
                    raise HeadGazeError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"Path traversal detected in file path: '{rel_path}'",
                    )

                target_file = staging.source_dir / rel_path
                file_size_bytes = int(file_stat.st_size)
                file_copied_bytes = 0

                def on_copy_progress(delta_bytes: int) -> None:
                    nonlocal file_copied_bytes, bytes_since_last_emit
                    nonlocal last_byte_emit_perf
                    file_copied_bytes += delta_bytes
                    bytes_since_last_emit += delta_bytes
                    now_perf = time.perf_counter()
                    if (
                        last_byte_emit_perf is not None
                        and now_perf - last_byte_emit_perf < 1.0
                        and bytes_since_last_emit < 256 * 1024 * 1024
                    ):
                        return
                    last_byte_emit_perf = now_perf
                    bytes_since_last_emit = 0
                    progress_bytes = copied_bytes + file_copied_bytes
                    percent = (
                        50.0 * progress_bytes / required_disk_bytes
                        if required_disk_bytes > 0
                        else 0.0
                    )
                    sink.emit(
                        stage="copy",
                        completed_units=progress_bytes,
                        total_units=required_disk_bytes,
                        unit="bytes",
                        percent=percent,
                        message_code="IMPORT_COPY_PROGRESS",
                        message_params={
                            "file": src_file.name,
                            "current": current_copy_file,
                            "total": total_copy_files,
                            "bytes_current": file_copied_bytes,
                            "bytes_total": file_size_bytes,
                            "bytes_copied": progress_bytes,
                            "bytes_to_copy": required_disk_bytes,
                        },
                    )

                # Relative-link projects hard-link table/config inputs: same
                # bytes and same SHA-256 record, without rewriting them.  Any
                # volume or filesystem that cannot link falls back to a copy.
                copy_result = (
                    link_with_sha256(
                        source=src_file,
                        target=target_file,
                        cancellation=cancellation,
                    )
                    if request.storage_mode == "relative_link"
                    else None
                )
                if copy_result is not None:
                    hard_linked_bytes += copy_result.size_bytes
                else:
                    copy_result = copy_with_sha256(
                        source=src_file,
                        target=target_file,
                        cancellation=cancellation,
                        progress_callback=on_copy_progress,
                    )

                copied_bytes += copy_result.size_bytes
                file_hashes.append(copy_result.sha256)
                source_records.append(
                    SourceFileRecord(
                        relative_path=str(rel_path),
                        size_bytes=copy_result.size_bytes,
                        sha256=copy_result.sha256,
                        file_kind="source",
                    )
                )

                percent = (
                    50.0 * copied_bytes / required_disk_bytes
                    if required_disk_bytes > 0
                    else 50.0
                )
                sink.emit(
                    stage="copy",
                    completed_units=copied_bytes,
                    total_units=required_disk_bytes,
                    unit="bytes",
                    percent=percent,
                    message_code="IMPORT_COPY_PROGRESS",
                    message_params={
                        "file": src_file.name,
                        "current": current_copy_file,
                        "total": total_copy_files,
                        "bytes_copied": copied_bytes,
                        "bytes_to_copy": required_disk_bytes,
                    },
                )

            if required_disk_bytes == 0:
                sink.emit(
                    stage="copy",
                    completed_units=0,
                    total_units=0,
                    unit="bytes",
                    percent=50.0,
                    message_code="IMPORT_COPY_PROGRESS",
                    message_params={"bytes_copied": 0, "bytes_to_copy": 0},
                )

            link_started_perf = time.perf_counter()
            relative_media_files: dict[str, RelativeMediaFileRecord] = {}
            if request.storage_mode == "relative_link":
                common_root_relative = _relative_posix(
                    Path(os.path.relpath(self.store.workspace_root, target_recording_dir))
                )
                source_recording_relative = _relative_posix(
                    Path(os.path.relpath(source_dir, target_recording_dir))
                )
                for source_file, rel_path, file_stat in media_inventory:
                    if cancellation and cancellation.is_cancelled():
                        staging.cancel()
                        logger.warning("Import job cancelled job_id=%s", job_id)
                        return JobSummary(
                            job_id=job_id,
                            status=JobStatus.CANCELLED,
                            project_id=request.project_id,
                            started_at_utc=started_at,
                            completed_at_utc=datetime.now(timezone.utc),
                            error_code=ErrorCode.JOB_CANCELLED.value,
                            error_message="Import job cancelled by user",
                        )
                    project_relative = f"source/{rel_path.as_posix()}"
                    link_path = staging.source_dir / rel_path
                    create_relative_symlink(source_file, link_path)
                    relative_media_files[project_relative] = RelativeMediaFileRecord(
                        project_relative_path=project_relative,
                        source_relative_path=_relative_posix(
                            Path(os.path.relpath(source_file, target_recording_dir))
                        ),
                        source_recording_relative_path=source_recording_relative,
                        media_role=media_role_for_path(source_file),
                        observed_size_bytes=int(file_stat.st_size),
                        observed_mtime_ns=max(int(file_stat.st_mtime_ns), 0),
                    )

                def record_canonical_media_alias(source: Path, target: Path) -> None:
                    original = source.resolve(strict=True)
                    file_stat = original.stat()
                    project_relative = target.relative_to(staging.staging_dir).as_posix()
                    target_role = media_role_for_path(target)
                    resolved_role = (
                        target_role
                        if target_role != "video"
                        else media_role_for_path(original)
                    )
                    relative_media_files[project_relative] = RelativeMediaFileRecord(
                        project_relative_path=project_relative,
                        source_relative_path=_relative_posix(
                            Path(os.path.relpath(original, target_recording_dir))
                        ),
                        source_recording_relative_path=source_recording_relative,
                        media_role=resolved_role,
                        observed_size_bytes=int(file_stat.st_size),
                        observed_mtime_ns=max(int(file_stat.st_mtime_ns), 0),
                    )

                relative_media_manifest = RelativeMediaManifest(
                    recording_id=str(recording_id),
                    common_root_relative_path=common_root_relative,
                    source_recording_relative_path=source_recording_relative,
                    source_identity_status="pending",
                    files=list(relative_media_files.values()),
                )

            link_elapsed_s = time.perf_counter() - link_started_perf
            logger.info(
                "Import media-link phase complete job_id=%s links=%s bytes=%s elapsed_s=%.3f",
                job_id,
                len(media_inventory),
                linked_bytes,
                link_elapsed_s,
            )

            copy_elapsed_s = time.perf_counter() - copy_started_perf
            logger.info(
                "Import copy complete job_id=%s files=%s bytes=%s elapsed_s=%.3f throughput_bytes_per_s=%.0f storage_mode=%s",
                job_id,
                len(copy_inventory),
                copied_bytes,
                copy_elapsed_s,
                copied_bytes / copy_elapsed_s if copy_elapsed_s > 0 else 0.0,
                request.storage_mode,
            )

            # A copy_all import retains its historical full inventory digest.
            # A relative_link import leaves source identity pending and stores
            # a separate digest of the manifest snapshot for row provenance.
            if request.storage_mode == "relative_link":
                manifest_snapshot = {
                    "source_files": [record.model_dump(mode="json") for record in source_records],
                    "relative_media": (
                        relative_media_manifest.model_dump(mode="json")
                        if relative_media_manifest is not None
                        else None
                    ),
                }
                source_manifest_sha256 = hashlib.sha256(
                    json.dumps(
                        manifest_snapshot, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                ).hexdigest()
                source_hash = None
            else:
                if total_files == 1:
                    source_hash = sha256_file(
                        staging.source_dir / source_inventory[0][1]
                    )
                else:
                    hasher = hashlib.sha256()
                    for h in sorted(file_hashes):
                        hasher.update(h.encode("utf-8"))
                    source_hash = hasher.hexdigest()
                source_manifest_sha256 = source_hash

            source_summary = SourceSummary(
                total_files=total_files,
                total_bytes=source_total_bytes,
                source_hash_sha256=source_hash,
                source_identity_status=(
                    "pending" if request.storage_mode == "relative_link" else "verified"
                ),
                storage_mode=request.storage_mode,
                copied_bytes=copied_bytes - hard_linked_bytes,
                linked_bytes=linked_bytes + hard_linked_bytes,
            )

            # 1b. Stage canonical project files declared by the adapter
            # (e.g. AIS scene_frames.csv -> video_timestamp.csv, scene.mp4 ->
            # sceneview.mp4).  Runs after the verbatim copy and hash so the
            # derived aliases never alter the recorded source inventory.
            conversion_plan = adapter.build_conversion_plan(staging.source_dir)
            projection_warnings = apply_canonical_projections(
                conversion_plan,
                staging.source_dir,
                relative_media=request.storage_mode == "relative_link",
                media_alias_callback=(
                    record_canonical_media_alias
                    if request.storage_mode == "relative_link"
                    else None
                ),
            )
            # 1c. Adapters that generate canonical files from a vendor export
            # (custom import rules) write them here. The generated names are
            # new, so the verbatim inventory and hash above are unchanged, and
            # the files are staged like the projections above.
            stage_canonical = getattr(adapter, "stage_canonical_files", None)
            if callable(stage_canonical):
                try:
                    projection_warnings = [
                        *projection_warnings,
                        *stage_canonical(staging.source_dir),
                    ]
                except AdapterError as error:
                    raise HeadGazeError(
                        ErrorCode.SOURCE_SCHEMA_UNSUPPORTED,
                        f"Custom import could not stage canonical files ({error.code}): {error.message}",
                        suggested_action=(
                            error.suggested_action
                            or "Check the custom import rule against this recording."
                        ),
                    ) from error
            if relative_media_manifest is not None:
                relative_media_manifest.files = list(relative_media_files.values())
                self.store.write_json_atomic(
                    staging.staging_dir / MEDIA_MANIFEST_NAME,
                    relative_media_manifest,
                )
                manifest_snapshot = {
                    "source_files": [record.model_dump(mode="json") for record in source_records],
                    "relative_media": relative_media_manifest.model_dump(mode="json"),
                }
                source_manifest_sha256 = hashlib.sha256(
                    json.dumps(
                        manifest_snapshot, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                ).hexdigest()

            # 2. Run Gaze Conversion Pipeline (CP4)
            convert_started_perf = time.perf_counter()
            sink.emit(
                stage="convert",
                completed_units=0,
                total_units=1,
                unit="table",
                percent=55.0,
                message_code="CONVERSION_STARTED",
            )

            participant_label = request.participant_label or source_dir.name
            output_parquet_path = staging.staging_dir / "gaze_samples.parquet"

            # Probe scene dimensions dynamically from copied video file (B2, B3)
            scene_video_path = staging.source_dir / "sceneview.mp4"
            record_info_path = (
                staging.source_dir / conversion_plan.record_info_file
                if conversion_plan.record_info_file
                else None
            )
            media_info = probe_media_file(
                scene_video_path,
                record_info_path=record_info_path if record_info_path is not None and record_info_path.exists() else None,
            )

            import_warnings: list[str] = []
            import_warnings.extend(projection_warnings)
            bounds_verified = True
            if media_info.width is not None and media_info.height is not None:
                scene_width = media_info.width
                scene_height = media_info.height
                # ffprobe is the trusted primary source; record_info.json is a
                # secondary metadata fallback.
                dimension_source = "ffprobe" if (
                    scene_video_path.exists() and shutil.which("ffprobe")
                ) else "record_info"
            else:
                scene_width = media_info.width or 1328
                scene_height = media_info.height or 1200
                dimension_source = "fallback"
                bounds_verified = False
                import_warnings.append(
                    "MEDIA_DIMENSION_FALLBACK: "
                    f"scene dimensions could not be probed from video or record_info.json; "
                    f"using {scene_width}x{scene_height} defaults, 2D bounds are unverified."
                )

            # Determine actual scene frame count from video_timestamp.csv
            video_csv_path = staging.source_dir / conversion_plan.video_timestamp_file
            scene_frames_total: Optional[int] = None
            frame_index_base = 0
            if video_csv_path.exists():
                try:
                    timeline_for_count = build_frame_timeline(video_csv_path)
                    scene_frames_total = int(len(timeline_for_count.frame_indices))
                    frame_index_base = int(timeline_for_count.frame_indices[0])
                except HeadGazeError as e:
                    import_warnings.append(
                        f"FRAME_TIMELINE_PARSE_FAILED: {e.message}"
                    )
                    logger.warning(
                        "Frame timeline parse failed for recording '%s': %s",
                        recording_id, e.message,
                    )

            converter = GazeConverter()
            gaze_rows = converter.convert_to_parquet(
                recording_id=str(recording_id),
                participant_label=participant_label,
                source_dir=staging.source_dir,
                output_parquet_path=output_parquet_path,
                scene_width=scene_width,
                scene_height=scene_height,
                adapter_id=adapter.descriptor.adapter_id,
                adapter_version=adapter.descriptor.adapter_version,
                source_manifest_sha256=source_manifest_sha256,
                dimension_source=dimension_source,
                bounds_verified=bounds_verified,
                cancellation=cancellation,
                progress_sink=sink,
                gaze_source_file=conversion_plan.gaze_source_file,
                video_timestamp_file=conversion_plan.video_timestamp_file,
                field_reader=get_field_reader(
                    adapter.descriptor.adapter_id, staging.source_dir
                ),
            )

            sink.emit(
                stage="convert",
                completed_units=1,
                total_units=1,
                unit="table",
                percent=90.0,
                message_code="CONVERSION_COMPLETED",
            )
            logger.info(
                "Import conversion complete job_id=%s rows=%s elapsed_s=%.3f",
                job_id,
                gaze_rows,
                time.perf_counter() - convert_started_perf,
            )

            import_run_id = new_import_run_id()
            import_run = ImportRunRecord(
                import_run_id=str(import_run_id),
                started_at_utc=started_at,
                completed_at_utc=datetime.now(timezone.utc),
                gaze_rows_total=gaze_rows,
                scene_frames_total=scene_frames_total,
                scene_width_px=scene_width,
                scene_height_px=scene_height,
                dimension_source=dimension_source,
                frame_index_base=frame_index_base,
                import_warnings=import_warnings,
            )

            manifest = RecordingManifest(
                manifest_version=(
                    "1.1.0" if request.storage_mode == "relative_link" else "1.0.0"
                ),
                project_id=request.project_id,
                recording_id=str(recording_id),
                participant_id=participant_label,
                status=PackageStatus.READY,
                adapter_id=adapter.descriptor.adapter_id,
                adapter_version=adapter.descriptor.adapter_version,
                created_at_utc=started_at,
                updated_at_utc=datetime.now(timezone.utc),
                source_summary=source_summary,
                import_run=import_run,
            )

            source_files_manifest = SourceFilesManifest(source_records)

            # Optional experiment-marker revision.  Parsed inside the staging
            # package so the revision publishes atomically with the
            # recording; ABSENT/EMPTY/INVALID never block the import and the
            # placeholder is not part of the source hash or the source file
            # inventory.
            try:
                from headgaze_v01.application.marker_models import MarkerAvailability
                from headgaze_v01.application.marker_service import MarkerService
                from headgaze_v01.infrastructure.marker_store import MarkerStore

                marker_revision, marker_raw = MarkerService(self.store).build_import_revision(
                    str(project_id), str(recording_id), staging.source_dir,
                )
                MarkerStore(self.store).write_revision_into_staging(
                    staging.staging_dir, marker_revision, raw_file=marker_raw,
                )
                if marker_revision.availability in {MarkerAvailability.PARTIAL, MarkerAvailability.INVALID}:
                    import_warnings.append(
                        f"MARKER_{marker_revision.availability.value}: experiment marker file needs attention; "
                        "open Epoch labeling to inspect or reload it."
                    )
            except Exception as marker_error:
                import_warnings.append(f"MARKER_REVISION_FAILED: {marker_error}")
                logger.warning(
                    "Marker revision build failed during import job=%s recording=%s",
                    job_id, recording_id, exc_info=True,
                )

            # Write manifest, source_files.json and import_run.json into staging
            self.store.write_json_atomic(staging.staging_dir / "manifest.json", manifest)
            self.store.write_json_atomic(staging.staging_dir / "import_run.json", import_run)
            self.store.write_json_atomic(staging.staging_dir / "source_files.json", source_files_manifest)

            # Commit atomic staging package as ready
            commit_started_perf = time.perf_counter()
            staging.commit_as_ready(recording_id)
            commit_elapsed_s = time.perf_counter() - commit_started_perf
            logger.info(
                "Import job committed job_id=%s project_id=%s recording_id=%s files=%s bytes=%s elapsed_s=%.3f total_elapsed_s=%.3f",
                job_id,
                request.project_id,
                recording_id,
                total_files,
                copied_bytes,
                commit_elapsed_s,
                time.perf_counter() - job_started_perf,
            )

            if self._scene_video_cache_seed is not None:
                scene_video_source_name = conversion_plan.scene_video_file.replace("\\", "/").casefold()
                scene_video_record = next(
                    (
                        record
                        for record in source_records
                        if record.relative_path.replace("\\", "/").casefold()
                        == scene_video_source_name
                    ),
                    None,
                )
                if scene_video_record is not None:
                    try:
                        recording_path = self.store.recording_path(
                            project_id, recording_id
                        )
                        cache_seeded = self._scene_video_cache_seed(
                            project_id=str(project_id),
                            recording_id=str(recording_id),
                            recording_path=recording_path,
                            video_path=recording_path / "source" / "sceneview.mp4",
                            media_info=media_info,
                            video_sha256=scene_video_record.sha256,
                            scene_frames_total=scene_frames_total,
                        )
                    except Exception:
                        # The READY package has already been committed. A
                        # playback cache miss can rebuild this derived entry.
                        logger.warning(
                            "Could not seed imported scene media cache project_id=%s recording_id=%s",
                            request.project_id,
                            recording_id,
                            exc_info=True,
                        )
                    else:
                        if not cache_seeded:
                            logger.debug(
                                "Imported scene media cache was not written project_id=%s recording_id=%s",
                                request.project_id,
                                recording_id,
                            )

            if self._scene_video_cache_seed is not None:
                # Seed the action/external video the same way so the first
                # video-pair lookup does not cold-hash the whole file.  The
                # shared resolver over the committed package (source/ first,
                # then the recording root) picks the same file playback will
                # resolve, and only inventory-verified digests are seeded.
                recording_root = self.store.recording_path(project_id, recording_id)
                action_candidate = next(
                    iter(iter_external_video_candidates(recording_root, None)),
                    None,
                )
                action_record = None
                if action_candidate is not None:
                    try:
                        action_relative = action_candidate.relative_to(
                            (recording_root / "source").resolve()
                        )
                    except ValueError:
                        action_relative = None
                    if action_relative is not None:
                        action_source_name = str(action_relative).replace(
                            "\\", "/"
                        ).casefold()
                        action_record = next(
                            (
                                record
                                for record in source_records
                                if record.relative_path.replace("\\", "/").casefold()
                                == action_source_name
                            ),
                            None,
                        )
                if action_candidate is not None and action_record is None:
                    # Canonical aliases created after the verbatim inventory
                    # have no copy-verified digest and cannot be seeded.
                    logger.debug(
                        "Action video candidate skipped media cache seeding job_id=%s recording_id=%s candidate=%s",
                        job_id,
                        recording_id,
                        action_candidate,
                    )
                if action_record is not None:
                    try:
                        action_video_path = recording_root / "source" / action_relative
                        action_media_info = probe_media_file(
                            action_video_path,
                            frame_count_policy=FrameCountPolicy.METADATA_ONLY,
                        )
                        action_cache_seeded = self._scene_video_cache_seed(
                            project_id=str(project_id),
                            recording_id=str(recording_id),
                            recording_path=recording_root,
                            video_path=action_video_path,
                            media_info=action_media_info,
                            video_sha256=action_record.sha256,
                            scene_frames_total=None,
                            cache_role="action",
                        )
                    except Exception:
                        # Same tolerance as the scene seed above: the READY
                        # package stands and a cache miss can rebuild this
                        # derived entry.
                        logger.warning(
                            "Could not seed imported action media cache project_id=%s recording_id=%s",
                            request.project_id,
                            recording_id,
                            exc_info=True,
                        )
                    else:
                        if not action_cache_seeded:
                            logger.debug(
                                "Imported action media cache was not written project_id=%s recording_id=%s",
                                request.project_id,
                                recording_id,
                            )

            sink.emit(
                stage="commit",
                completed_units=1,
                total_units=1,
                unit="package",
                percent=100.0,
                message_code="IMPORT_COMMITTED",
            )

            return JobSummary(
                job_id=job_id,
                status=JobStatus.SUCCEEDED,
                project_id=request.project_id,
                recording_id=str(recording_id),
                started_at_utc=started_at,
                completed_at_utc=datetime.now(timezone.utc),
            )

        except Exception as e:
            staging.fail(reason=str(e))
            logger.exception("Import job failed job_id=%s project_id=%s", job_id, request.project_id)
            if isinstance(e, HeadGazeError):
                raise
            raise HeadGazeError(
                ErrorCode.IMPORT_JOB_FAILED,
                f"Import job '{job_id}' failed: {e}",
            ) from e
