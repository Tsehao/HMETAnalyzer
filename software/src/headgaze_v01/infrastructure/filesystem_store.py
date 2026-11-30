from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
from typing import Type, TypeVar
from pydantic import BaseModel

from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.ids import IdKind, ProjectId, RecordingId, validate_id
from headgaze_v01.infrastructure.path_policy import create_sibling_temp_path, ensure_path_budget

T = TypeVar("T", bound=BaseModel)

_LOGGER = logging.getLogger(__name__)

_PROJECT_DIRECTORIES_FILENAME = "project_directories.json"
_PROJECT_DIRECTORIES_SCHEMA = "project-directories/v1"

class FilesystemStore:
    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        if not self.workspace_root.exists():
            ensure_path_budget((self.workspace_root,), operation="create workspace root")
            self.workspace_root.mkdir(parents=True, exist_ok=True)
        self._directory_registry_lock = threading.Lock()
        self._directory_registry_cache: dict[str, str] | None = None

    @staticmethod
    def _validated_project_id(project_id: ProjectId | str) -> str:
        try:
            return validate_id(str(project_id), IdKind.PROJECT)
        except ValueError as e:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(e)) from e

    @staticmethod
    def _validated_recording_id(recording_id: RecordingId | str) -> str:
        try:
            return validate_id(str(recording_id), IdKind.RECORDING)
        except ValueError as e:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, str(e)) from e

    def _ensure_within_workspace(self, path: Path) -> Path:
        resolved = path.resolve()
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: path '{path}' is outside workspace root '{self.workspace_root}'",
            )
        return resolved

    def _ensure_within_parent(self, parent: Path, path: Path, entity_name: str) -> Path:
        parent_res = parent.resolve()
        path_res = path.resolve()
        try:
            rel = path_res.relative_to(parent_res)
            if rel == Path(".") or ".." in rel.parts:
                raise ValueError()
        except ValueError:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: {entity_name} path '{path}' escapes parent directory '{parent}'",
            )
        return self._ensure_within_workspace(path_res)

    def projects_dir(self) -> Path:
        p = self.workspace_root / "projects"
        ensure_path_budget((p,), operation="create projects directory")
        p.mkdir(parents=True, exist_ok=True)
        return self._ensure_within_workspace(p)

    @staticmethod
    def _is_safe_directory_component(name: object) -> bool:
        """Return whether ``name`` is a single, non-escaping directory component."""
        if not isinstance(name, str) or not name or name in {".", ".."}:
            return False
        if "/" in name or "\\" in name or ":" in name:
            return False
        return Path(name).name == name

    def _project_directories_path(self) -> Path:
        return self.workspace_root / "projects" / _PROJECT_DIRECTORIES_FILENAME

    def _load_project_directories_locked(self) -> dict[str, str]:
        """Return the parsed id→directory-name registry (call under the lock).

        A missing or unreadable registry behaves as an empty mapping so that
        legacy id-named project directories keep resolving.  The parsed result
        is cached per store instance until explicitly invalidated.
        """
        if self._directory_registry_cache is not None:
            return self._directory_registry_cache
        mapping: dict[str, str] = {}
        path = self._project_directories_path()
        try:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                directories = raw.get("directories") if isinstance(raw, dict) else None
                if isinstance(directories, dict):
                    for key, value in directories.items():
                        if isinstance(key, str) and isinstance(value, str) and value:
                            mapping[key] = value
        except (OSError, ValueError) as exc:
            _LOGGER.warning(
                "Ignoring unreadable project directory registry '%s': %s", path, exc
            )
            mapping = {}
        self._directory_registry_cache = mapping
        return mapping

    def _write_project_directories_locked(self, mapping: dict[str, str]) -> None:
        """Atomically replace the registry file (call under the lock)."""
        projects_root = self.projects_dir()
        path = projects_root / _PROJECT_DIRECTORIES_FILENAME
        payload = {
            "schema_version": _PROJECT_DIRECTORIES_SCHEMA,
            "directories": dict(mapping),
        }
        ensure_path_budget((path,), operation="write project directory registry")
        tmp_path = create_sibling_temp_path(
            path, operation="write project directory registry"
        )
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def invalidate_project_directory_cache(self) -> None:
        """Drop the cached id→directory-name mapping; the next read reloads it."""
        with self._directory_registry_lock:
            self._directory_registry_cache = None

    def register_project_directory(self, project_id: ProjectId | str, dir_name: str) -> None:
        """Map ``project_id`` to a human-readable directory name under projects/."""
        valid_pid = self._validated_project_id(project_id)
        if not self._is_safe_directory_component(dir_name):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid project directory name: '{dir_name}'",
            )
        with self._directory_registry_lock:
            mapping = dict(self._load_project_directories_locked())
            mapping[valid_pid] = dir_name
            self._write_project_directories_locked(mapping)
        self.invalidate_project_directory_cache()

    def unregister_project_directory(self, project_id: ProjectId | str) -> None:
        """Remove the directory mapping for ``project_id`` if one is recorded."""
        valid_pid = self._validated_project_id(project_id)
        with self._directory_registry_lock:
            mapping = dict(self._load_project_directories_locked())
            if valid_pid not in mapping:
                return
            del mapping[valid_pid]
            self._write_project_directories_locked(mapping)
        self.invalidate_project_directory_cache()

    def registered_project_ids(self) -> tuple[str, ...]:
        """Return every project id that has a registered directory name, sorted."""
        with self._directory_registry_lock:
            return tuple(sorted(self._load_project_directories_locked()))

    def project_directory_name(self, project_id: ProjectId | str) -> str | None:
        """Return the registered directory name for ``project_id``, if any."""
        valid_pid = self._validated_project_id(project_id)
        with self._directory_registry_lock:
            name = self._load_project_directories_locked().get(valid_pid)
        if name is None:
            return None
        if not self._is_safe_directory_component(name):
            _LOGGER.warning(
                "Ignoring unsafe registered directory name for project '%s': '%s'",
                valid_pid,
                name,
            )
            return None
        return name

    def project_path(self, project_id: ProjectId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        projects_root = self.workspace_root / "projects"
        registered = self.project_directory_name(valid_pid)
        dir_name = registered if registered is not None else valid_pid
        target = projects_root / dir_name
        ensure_path_budget((projects_root, target), operation="resolve project directory")
        projects_root = self.projects_dir()
        return self._ensure_within_parent(projects_root, projects_root / dir_name, "Project")

    def project_derived_runs_root(self, project_id: ProjectId | str) -> Path:
        """Resolve the canonical project-local home for external run artifacts."""
        valid_pid = self._validated_project_id(project_id)
        registered = self.project_directory_name(valid_pid)
        expected_dir_name = registered if registered is not None else valid_pid
        logical_project_runs = (
            self.workspace_root / "projects" / expected_dir_name / "derived_runs"
        )
        if self._contains_symlink_component(logical_project_runs):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project derived-runs path '{logical_project_runs}' crosses a symlink.",
            )
        project_dir = self.project_path(valid_pid)
        projects_root = self.projects_dir()
        if (
            project_dir.parent != projects_root
            or project_dir.name != expected_dir_name
            or project_dir.is_symlink()
        ):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project '{valid_pid}' is not a direct project directory.",
            )
        target = project_dir / "derived_runs"
        ensure_path_budget((target,), operation="resolve project derived runs directory")
        if target.is_symlink():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project derived-runs path '{target}' is a symlink.",
            )
        resolved = self._ensure_within_parent(project_dir, target, "Project derived-runs directory")
        if resolved.parent != project_dir or resolved.name != "derived_runs":
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project derived-runs path '{target}' is not a direct child.",
            )
        return resolved

    def project_derived_runs_recording_dir(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
    ) -> Path:
        valid_rid = self._validated_recording_id(recording_id)
        root = self.project_derived_runs_root(project_id)
        target = root / valid_rid
        ensure_path_budget((target,), operation="resolve recording derived-runs directory")
        if target.is_symlink():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: recording derived-runs path '{target}' is a symlink.",
            )
        resolved = self._ensure_within_parent(root, target, "Recording derived-runs directory")
        if resolved.parent != root or resolved.name != valid_rid:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: recording derived-runs path '{target}' is not a direct child.",
            )
        return resolved

    def project_derived_runs_recording_path(
        self,
        project_id: ProjectId | str,
        recording_id: RecordingId | str,
        *parts: str,
    ) -> Path:
        """Resolve a non-symlinked output path inside one recording's run tree."""
        root = self.project_derived_runs_recording_dir(project_id, recording_id)
        target = root
        for part in parts:
            if not isinstance(part, str) or not part or Path(part).name != part or part in {".", ".."}:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Invalid project derived-runs path component: '{part}'.",
                )
            target = target / part
            if target.is_symlink():
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Access denied: project derived-runs path '{target}' is a symlink.",
                )
        ensure_path_budget((target,), operation="resolve project processing output")
        resolved = self._ensure_within_parent(root, target, "Project processing output")
        expected_relative = Path(*parts)
        try:
            actual_relative = resolved.relative_to(root)
        except ValueError as error:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project processing output '{target}' escapes its recording run tree.",
            ) from error
        if actual_relative != expected_relative:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                f"Access denied: project processing output '{target}' crosses a symlink or junction.",
            )
        return resolved

    def legacy_project_derived_runs_roots(self, project_id: ProjectId | str) -> tuple[Path, ...]:
        """Return the two historical per-project output locations for fallback reads."""
        valid_pid = self._validated_project_id(project_id)
        return (
            self.workspace_root / "derived_runs" / valid_pid,
            self.workspace_root / "projects" / "derived_runs" / valid_pid,
        )

    def project_delete_targets(
        self, project_id: ProjectId | str
    ) -> tuple[tuple[Path, Path], ...]:
        """Return exact parent/child pairs owned by deleting one project."""
        valid_pid = self._validated_project_id(project_id)
        registered = self.project_directory_name(valid_pid)
        project_dir_name = registered if registered is not None else valid_pid
        projects_root = self.workspace_root / "projects"
        workspace_runs_root = self.workspace_root / "derived_runs"
        projects_runs_root = projects_root / "derived_runs"
        return (
            (projects_root, projects_root / project_dir_name),
            (workspace_runs_root, workspace_runs_root / valid_pid),
            (projects_runs_root, projects_runs_root / valid_pid),
        )

    def prepare_project_derived_runs(self, project_id: ProjectId | str) -> Path:
        """Migrate a legacy tree by rename when the canonical target is absent.

        A legacy root or parent with a symlink, an unsafe path, or an existing
        canonical destination stays in place so compatibility readers can
        continue to use it.  The rename is all-or-nothing and never merges or
        overwrites an existing project-local artifact tree.  Rename does not
        traverse children; output writers separately reject symlinked output
        path components, and project deletion removes symlink entries without
        following their targets.
        """
        valid_pid = self._validated_project_id(project_id)
        canonical = self.project_derived_runs_root(valid_pid)
        project_dir = self.project_path(valid_pid)
        if not project_dir.is_dir() or project_dir.is_symlink() or canonical.exists():
            return canonical

        for legacy in self.legacy_project_derived_runs_roots(valid_pid):
            if not self._safe_legacy_project_runs_dir(legacy, valid_pid):
                continue
            try:
                # The project directory exists, and the canonical destination
                # was confirmed absent above.  Path.rename fails rather than
                # replacing an existing destination on supported platforms.
                legacy.rename(canonical)
            except OSError:
                # Keep the intact legacy tree available to fallback readers.
                continue
            break
        return canonical

    def _safe_legacy_project_runs_dir(self, candidate: Path, project_id: str) -> bool:
        if not candidate.is_dir() or candidate.is_symlink():
            return False
        try:
            parent = candidate.parent
            relative_parent = parent.relative_to(self.workspace_root)
            current = self.workspace_root
            for part in relative_parent.parts:
                current = current / part
                if current.is_symlink():
                    return False
            parent_resolved = parent.resolve(strict=True)
            candidate_resolved = candidate.resolve(strict=True)
            parent_resolved.relative_to(self.workspace_root)
            return (
                parent_resolved == parent.absolute()
                and candidate_resolved == candidate.absolute()
                and candidate_resolved.parent == parent_resolved
                and candidate_resolved.name == project_id
            )
        except (OSError, ValueError):
            return False

    def _contains_symlink_component(self, path: Path) -> bool:
        try:
            relative = path.relative_to(self.workspace_root)
        except ValueError:
            return True
        current = self.workspace_root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                return True
        return False

    def project_manifest_path(self, project_id: ProjectId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        target = self.workspace_root / "projects" / valid_pid / "project.json"
        ensure_path_budget((target,), operation="resolve project manifest")
        return self._ensure_within_workspace(self.project_path(valid_pid) / "project.json")

    def recordings_dir(self, project_id: ProjectId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        target = self.workspace_root / "projects" / valid_pid / "recordings"
        ensure_path_budget((target,), operation="create recordings directory")
        p = self.project_path(valid_pid) / "recordings"
        p.mkdir(parents=True, exist_ok=True)
        return self._ensure_within_parent(self.project_path(valid_pid), p, "Recordings directory")

    def recording_path(self, project_id: ProjectId | str, recording_id: RecordingId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        valid_rid = self._validated_recording_id(recording_id)
        projects_root = self.workspace_root / "projects"
        recordings_root = projects_root / valid_pid / "recordings"
        target = recordings_root / valid_rid
        ensure_path_budget((projects_root, recordings_root, target), operation="resolve recording directory")
        recordings_root = self.recordings_dir(valid_pid)
        return self._ensure_within_parent(recordings_root, recordings_root / valid_rid, "Recording")

    def recording_manifest_path(self, project_id: ProjectId | str, recording_id: RecordingId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        valid_rid = self._validated_recording_id(recording_id)
        target = self.workspace_root / "projects" / valid_pid / "recordings" / valid_rid / "manifest.json"
        ensure_path_budget((target,), operation="resolve recording manifest")
        return self._ensure_within_workspace(self.recording_path(valid_pid, valid_rid) / "manifest.json")

    def staging_dir(self, project_id: ProjectId | str) -> Path:
        valid_pid = self._validated_project_id(project_id)
        target = self.workspace_root / "projects" / valid_pid / ".staging"
        ensure_path_budget((target,), operation="create project staging directory")
        p = self.project_path(valid_pid) / ".staging"
        p.mkdir(parents=True, exist_ok=True)
        return self._ensure_within_parent(self.project_path(valid_pid), p, "Staging directory")

    def staging_path(self, project_id: ProjectId | str, job_id: str) -> Path:
        if not isinstance(job_id, str) or not job_id or "/" in job_id or "\\" in job_id or ".." in job_id:
            raise HeadGazeError(ErrorCode.INVALID_ARGUMENT, f"Invalid job_id format: '{job_id}'")
        valid_pid = self._validated_project_id(project_id)
        target = self.workspace_root / "projects" / valid_pid / ".staging" / job_id
        ensure_path_budget(
            (target, target / "source", target / "manifest.json"),
            operation="resolve staging job directory",
        )
        staging_root = self.staging_dir(valid_pid)
        return self._ensure_within_parent(staging_root, staging_root / job_id, "Staging job")

    def staging_job_path(self, project_id: ProjectId | str, job_id: str) -> Path:
        return self.staging_path(project_id, job_id)

    def write_json_atomic(self, path: Path, payload: BaseModel) -> None:
        self._ensure_within_workspace(path)
        tmp_path = create_sibling_temp_path(path, operation="write project package metadata")
        json_data = payload.model_dump_json(indent=2)
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(json_data)
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def read_json_model(self, path: Path, model_cls: Type[T]) -> T:
        self._ensure_within_workspace(path)
        if not path.exists():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"File not found: '{path}'",
            )
        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            return model_cls.model_validate_json(content)
        except Exception as e:
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_READABLE,
                f"Failed to parse JSON file '{path}': {e}",
            ) from e
