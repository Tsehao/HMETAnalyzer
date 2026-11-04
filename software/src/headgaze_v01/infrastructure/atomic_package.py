from __future__ import annotations

from pathlib import Path
import shutil
from typing import Optional
from pathlib import PurePosixPath
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.ids import ProjectId, RecordingId
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.application.relative_media import (
    MEDIA_MANIFEST_NAME,
    create_relative_symlink,
    load_relative_media_manifest,
    resolve_declared_media_path,
)

class StagingPackage:
    def __init__(self, store: FilesystemStore, project_id: ProjectId, job_id: str) -> None:
        self.store = store
        self.project_id = project_id
        self.job_id = job_id
        self.staging_dir = store.staging_job_path(project_id, job_id)
        self.source_dir = self.staging_dir / "source"

    def initialize(self) -> None:
        if self.staging_dir.exists():
            shutil.rmtree(self.staging_dir, ignore_errors=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.source_dir.mkdir(parents=True, exist_ok=True)

    def commit_as_ready(self, recording_id: RecordingId) -> Path:
        target_dir = self.store.recording_path(self.project_id, recording_id)
        if target_dir.exists():
            raise HeadGazeError(
                ErrorCode.PACKAGE_CONFLICT,
                f"Recording directory '{target_dir}' already exists",
            )
        
        manifest_path = self.staging_dir / "manifest.json"
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.IMPORT_JOB_FAILED,
                "Cannot commit staging package: manifest.json is missing in staging directory",
            )

        try:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            self._rebase_relative_media_links(target_dir, recording_id)
            self.staging_dir.rename(target_dir)
            manifest = load_relative_media_manifest(target_dir)
            if manifest is not None:
                unresolved = [
                    entry.project_relative_path
                    for entry in manifest.files
                    if resolve_declared_media_path(
                        target_dir,
                        entry.project_relative_path,
                        media_role=entry.media_role,
                    )
                    is None
                ]
                if unresolved:
                    target_dir.rename(self.staging_dir)
                    raise HeadGazeError(
                        ErrorCode.IMPORT_JOB_FAILED,
                        "Relative-media links failed final-path verification: "
                        + ", ".join(unresolved[:5]),
                    )
            return target_dir
        except Exception as e:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Failed to commit atomic staging package to '{target_dir}': {e}",
            ) from e

    def _rebase_relative_media_links(
        self, target_dir: Path, recording_id: RecordingId
    ) -> None:
        manifest_path = self.staging_dir / MEDIA_MANIFEST_NAME
        if not manifest_path.exists():
            return
        manifest = load_relative_media_manifest(self.staging_dir)
        if manifest is None or manifest.recording_id != str(recording_id):
            raise HeadGazeError(
                ErrorCode.IMPORT_JOB_FAILED,
                "Relative-media manifest is invalid; the recording cannot be committed.",
            )
        common_root = (target_dir / manifest.common_root_relative_path).resolve(strict=True)
        source_recording = (
            target_dir / manifest.source_recording_relative_path
        ).resolve(strict=True)
        try:
            source_recording.relative_to(common_root)
        except ValueError as error:
            raise HeadGazeError(
                ErrorCode.IMPORT_JOB_FAILED,
                "Relative-media source folder escapes the declared common root.",
            ) from error

        for entry in manifest.files:
            project_relative = PurePosixPath(entry.project_relative_path)
            source_relative = PurePosixPath(entry.source_relative_path)
            if (
                project_relative.is_absolute()
                or source_relative.is_absolute()
                or "\\" in entry.project_relative_path
                or "\\" in entry.source_relative_path
                or ":" in entry.project_relative_path
                or ":" in entry.source_relative_path
                or ".." in project_relative.parts
                or not project_relative.parts
                or project_relative.parts[0] != "source"
            ):
                raise HeadGazeError(
                    ErrorCode.IMPORT_JOB_FAILED,
                    "Relative-media manifest contains an unsafe project path.",
                )
            source_path = target_dir.joinpath(*source_relative.parts)
            try:
                source_path = source_path.resolve(strict=True)
                source_path.relative_to(source_recording)
                source_path.relative_to(common_root)
            except (OSError, ValueError) as error:
                raise HeadGazeError(
                    ErrorCode.IMPORT_JOB_FAILED,
                    "Relative-media source file is missing or escapes its declared source folder.",
                ) from error
            source_stat = source_path.stat()
            if (
                int(source_stat.st_size) != entry.observed_size_bytes
                or int(source_stat.st_mtime_ns) != entry.observed_mtime_ns
            ):
                raise HeadGazeError(
                    ErrorCode.IMPORT_JOB_FAILED,
                    f"Relative-media source changed during import: '{entry.source_relative_path}'.",
                )
            project_link = self.staging_dir.joinpath(*project_relative.parts)
            final_link = target_dir.joinpath(*project_relative.parts)
            create_relative_symlink(source_path, project_link, link_base=final_link)
            final_stat = source_path.stat()
            if (
                int(final_stat.st_size) != entry.observed_size_bytes
                or int(final_stat.st_mtime_ns) != entry.observed_mtime_ns
            ):
                raise HeadGazeError(
                    ErrorCode.IMPORT_JOB_FAILED,
                    f"Relative-media source changed during import: '{entry.source_relative_path}'.",
                )

    def fail(self, reason: Optional[str] = None) -> None:
        if self.staging_dir.exists():
            failed_dir = self.staging_dir.parent / f".failed_{self.job_id}"
            try:
                if failed_dir.exists():
                    shutil.rmtree(failed_dir, ignore_errors=True)
                self.staging_dir.rename(failed_dir)
            except Exception:
                shutil.rmtree(self.staging_dir, ignore_errors=True)

    def cancel(self) -> None:
        if self.staging_dir.exists():
            shutil.rmtree(self.staging_dir, ignore_errors=True)

