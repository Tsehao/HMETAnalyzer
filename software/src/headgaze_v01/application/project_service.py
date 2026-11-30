from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import shutil

from headgaze_v01.api.contracts import (
    CreateProjectRequest,
    GetProjectRequest,
    ListProjectsRequest,
    MoveProjectReceipt,
    MoveProjectRequest,
    ProjectListResponse,
    ProjectSummary,
)
from headgaze_v01.api.errors import HeadGazeError, ErrorCode
from headgaze_v01.domain.ids import ProjectId, new_project_id, new_ulid
from headgaze_v01.domain.manifests import ProjectManifest, RecordingManifest
from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
from headgaze_v01.infrastructure.path_policy import ensure_path_budget
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

_PROJECT_DIRECTORY_NAME_BUDGET = 80
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{digit}" for digit in range(1, 10)}
    | {f"LPT{digit}" for digit in range(1, 10)}
)

def sanitize_project_directory_name(name: str) -> str:
    """Derive a Windows-safe folder name from a user-entered project name.

    Unicode characters (e.g. Chinese) are kept verbatim; only characters that
    Windows forbids in directory names are replaced.  Unlike the ASCII display
    slug, this keeps the folder readable for the user.
    """
    cleaned = "".join(
        "_" if (char in '<>:"/\\|?*' or ord(char) < 0x20 or char == "\x7f") else char
        for char in name.strip()
    )
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned[:_PROJECT_DIRECTORY_NAME_BUDGET].rstrip(" .")
    stem = cleaned.split(".")[0].upper()
    if stem in _WINDOWS_RESERVED_DEVICE_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned or "project"

class ProjectService:
    def __init__(self, store: FilesystemStore) -> None:
        self.store = store
        self._summary_cache: dict[str, tuple[tuple[int, int, int], ProjectSummary]] = {}

    def invalidate_cache(self, project_id: str | None = None) -> None:
        """Invalidate cached project summary entries."""
        if project_id is None:
            self._summary_cache.clear()
            return
        try:
            project_dir = self.store.project_path(ProjectId(str(project_id)))
            self._summary_cache.pop(str(project_dir), None)
        except Exception:
            self._summary_cache.clear()

    def _read_project_summary_cached(
        self, project_dir: Path, manifest_path: Path
    ) -> ProjectSummary:
        m_stat = manifest_path.stat()
        rec_dir = project_dir / "recordings"
        try:
            r_mtime_ns = rec_dir.stat().st_mtime_ns if rec_dir.exists() else 0
        except OSError:
            r_mtime_ns = 0
        cache_token = (int(m_stat.st_mtime_ns), int(m_stat.st_size), int(r_mtime_ns))
        cache_key = str(project_dir)
        cached = self._summary_cache.get(cache_key)
        if cached is not None and cached[0] == cache_token:
            return cached[1]

        manifest = self.store.read_json_model(manifest_path, ProjectManifest)
        rec_count = 0
        if rec_dir.exists():
            for child in rec_dir.iterdir():
                if child.is_dir() and (child / "manifest.json").exists():
                    rec_count += 1
        summary = ProjectSummary(
            project_id=manifest.project_id,
            name=manifest.name,
            slug=manifest.slug,
            description=manifest.description,
            created_at_utc=manifest.created_at_utc,
            recording_count=rec_count,
            last_active_recording_id=manifest.last_active_recording_id,
        )
        self._summary_cache[cache_key] = (cache_token, summary)
        return summary

    def project_name_exists(self, name: str) -> bool:
        """Return whether a display name is already used in this workspace.

        This read-only preflight deliberately does not create ``projects/``;
        opening the new-project form must not write a workspace package.
        """
        normalized_name = name.strip().casefold()
        projects_dir = self.store.workspace_root / "projects"
        if not normalized_name or not projects_dir.is_dir():
            return False
        for child in projects_dir.iterdir():
            manifest_path = child / "project.json"
            if not manifest_path.is_file():
                continue
            try:
                existing = self.store.read_json_model(manifest_path, ProjectManifest)
            except HeadGazeError:
                continue
            if existing.name.strip().casefold() == normalized_name:
                return True
        return False

    def _allocate_project_directory_name(self, requested_name: str) -> str:
        """Return a sanitized folder name that does not collide on disk.

        Two different display names can sanitize to the same folder name; the
        existence check appends ``-2``, ``-3``, ... until a free name is found.
        The comparison is case-insensitive so case-insensitive filesystems
        (Windows/macOS) also stay collision-free.
        """
        base = sanitize_project_directory_name(requested_name)
        projects_root = self.store.workspace_root / "projects"
        taken: set[str] = set()
        if projects_root.is_dir():
            for child in projects_root.iterdir():
                taken.add(child.name.casefold())
        candidate = base
        counter = 2
        while candidate.casefold() in taken:
            tail = f"-{counter}"
            candidate = f"{base[:_PROJECT_DIRECTORY_NAME_BUDGET - len(tail)]}{tail}"
            counter += 1
        return candidate

    def create_project(self, request: CreateProjectRequest) -> ProjectSummary:
        requested_name = request.project_name.strip()
        if not requested_name:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Project name cannot be empty",
            )

        if self.project_name_exists(requested_name):
            raise HeadGazeError(
                ErrorCode.PROJECT_ALREADY_EXISTS,
                f"Project name '{requested_name}' already exists in this workspace",
                message_params={"project_name": requested_name},
            )

        display_slug = request.project_slug or requested_name
        display_slug = re.sub(r"[^a-z0-9_-]+", "_", display_slug.strip().lower())
        display_slug = display_slug.strip("_-")[:80] or "project"
        project_id: ProjectId | None = None
        project_dir: Path | None = None
        folder_name = self._allocate_project_directory_name(requested_name)
        for _ in range(5):
            candidate_id = new_project_id()
            try:
                self.store.register_project_directory(candidate_id, folder_name)
                candidate_dir = self.store.project_path(candidate_id)
                ensure_path_budget(
                    (candidate_dir / "project.json", candidate_dir / "recordings"),
                    operation="create project",
                )
                try:
                    candidate_dir.mkdir(parents=True, exist_ok=False)
                except FileExistsError:
                    self.store.unregister_project_directory(candidate_id)
                    folder_name = self._allocate_project_directory_name(requested_name)
                    continue
            except Exception:
                self.store.unregister_project_directory(candidate_id)
                raise
            project_id = candidate_id
            project_dir = candidate_dir
            break
        if project_id is None or project_dir is None:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                "Could not allocate a unique project storage ID.",
                recoverable=True,
                suggested_action="Retry project creation.",
            )

        now = datetime.now(timezone.utc)
        manifest = ProjectManifest(
            project_id=str(project_id),
            name=requested_name,
            slug=display_slug,
            description=request.description,
            created_at_utc=now,
            updated_at_utc=now,
            recording_count=0,
        )

        # Atomic directory & manifest creation
        self.store.recordings_dir(project_id) # ensure recordings directory
        self.store.write_json_atomic(self.store.project_manifest_path(project_id), manifest)
        self.invalidate_cache(str(project_id))

        return ProjectSummary(
            project_id=str(project_id),
            name=manifest.name,
            slug=manifest.slug,
            description=manifest.description,
            created_at_utc=manifest.created_at_utc,
            recording_count=manifest.recording_count,
            last_active_recording_id=manifest.last_active_recording_id,
        )

    def get_project(self, request: GetProjectRequest) -> ProjectSummary:
        project_id = ProjectId(request.project_id)
        manifest_path = self.store.project_manifest_path(project_id)
        
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{request.project_id}' not found",
                message_params={"project_id": request.project_id},
            )
        
        project_dir = self.store.project_path(project_id)
        return self._read_project_summary_cached(project_dir, manifest_path)

    def list_projects(self, request: ListProjectsRequest) -> ProjectListResponse:
        projects_base = self.store.projects_dir()
        summaries: list[ProjectSummary] = []

        if projects_base.exists():
            for child in sorted(projects_base.iterdir()):
                if child.is_dir():
                    manifest_path = child / "project.json"
                    if manifest_path.exists():
                        try:
                            summaries.append(
                                self._read_project_summary_cached(child, manifest_path)
                            )
                        except Exception:
                            # Skip corrupted project directory
                            continue

        total_count = len(summaries)
        paginated = summaries[request.offset : request.offset + request.limit]
        return ProjectListResponse(projects=paginated, total_count=total_count)

    def set_active_recording(self, project_id: ProjectId | str, recording_id: str) -> None:
        p_id = ProjectId(str(project_id))
        manifest_path = self.store.project_manifest_path(p_id)
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{project_id}' not found",
                message_params={"project_id": str(project_id)},
            )
        manifest = self.store.read_json_model(manifest_path, ProjectManifest)
        updated_manifest = manifest.model_copy(
            update={
                "last_active_recording_id": str(recording_id),
                "updated_at_utc": datetime.now(timezone.utc),
            }
        )
        self.store.write_json_atomic(manifest_path, updated_manifest)
        self.invalidate_cache(str(p_id))

    def update_project(
        self, project_id: ProjectId | str, name: str | None = None, description: str | None = None
    ) -> ProjectSummary:
        p_id = ProjectId(str(project_id))
        manifest_path = self.store.project_manifest_path(p_id)
        if not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{project_id}' not found",
                message_params={"project_id": str(project_id)},
            )
        manifest = self.store.read_json_model(manifest_path, ProjectManifest)
        updates: dict[str, str | datetime] = {"updated_at_utc": datetime.now(timezone.utc)}
        if name is not None:
            updates["name"] = name
        if description is not None:
            updates["description"] = description
        updated_manifest = manifest.model_copy(update=updates)
        self.store.write_json_atomic(manifest_path, updated_manifest)
        self.invalidate_cache(str(p_id))
        return self.get_project(GetProjectRequest(project_id=str(project_id)))

    def move_project(self, request: MoveProjectRequest) -> MoveProjectReceipt:
        """Safely move one V01 project package to a different workspace root.

        The final rename within the destination ``projects`` directory is
        atomic.  Cross-volume transfer itself cannot be atomic, so source data
        remains intact until the copied package has been validated and placed
        at the final destination.
        """
        p_id = ProjectId(request.project_id)
        source_root = self.store.workspace_root.resolve()
        destination_root = Path(request.destination_workspace_root).expanduser().resolve()
        if destination_root == source_root:
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Destination workspace must differ from the current workspace",
            )
        if source_root.is_symlink() or destination_root.is_symlink():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Project migration does not permit symbolic-link workspace roots",
            )

        source_dir = self.store.project_path(p_id)
        manifest_path = self.store.project_manifest_path(p_id)
        if not source_dir.exists() or not manifest_path.exists():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{request.project_id}' not found",
                message_params={"project_id": request.project_id},
            )
        # Relative links point from this project into sibling raw recordings.
        # Moving only the project would strand those links, so require callers
        # to move the whole common data root as one unit.
        for recording_manifest_path in (source_dir / "recordings").glob("*/manifest.json"):
            try:
                recording_manifest = self.store.read_json_model(
                    recording_manifest_path, RecordingManifest
                )
            except Exception:
                continue
            if recording_manifest.source_summary.storage_mode == "relative_link":
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    "This project uses relative links to raw recordings. Move the entire data folder so projects and recordings stay together, then open the project from its new location.",
                    suggested_action=(
                        "Move the common folder containing both projects and recordings, then open the project again."
                    ),
                )
        if source_dir.is_symlink() or any(path.is_symlink() for path in source_dir.rglob("*")):
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Project migration does not permit symbolic links inside a project package",
            )

        destination_store = FilesystemStore(destination_root)
        destination_projects = destination_store.projects_dir()
        if destination_projects.is_symlink():
            raise HeadGazeError(
                ErrorCode.INVALID_ARGUMENT,
                "Project migration does not permit a symbolic-link projects directory",
            )
        registered_dir_name = self.store.project_directory_name(p_id)
        source_dir_name = registered_dir_name if registered_dir_name is not None else str(p_id)

        destination_store.register_project_directory(str(p_id), source_dir_name)
        try:
            final_dir = destination_store.project_path(p_id)
            if final_dir.exists():
                raise HeadGazeError(
                    ErrorCode.PROJECT_ALREADY_EXISTS,
                    f"Project '{request.project_id}' already exists at destination '{final_dir}'",
                    message_params={"project_id": request.project_id},
                )
        except Exception:
            destination_store.unregister_project_directory(str(p_id))
            raise

        staging_dir = destination_projects / f".migration_{new_ulid()}"
        try:
            shutil.copytree(source_dir, staging_dir, symlinks=False)
            destination_store.read_json_model(staging_dir / "project.json", ProjectManifest)
            staging_dir.replace(final_dir)
        except Exception as exc:
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            destination_store.unregister_project_directory(str(p_id))
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Failed to copy project '{request.project_id}' to destination: {exc}",
                recoverable=True,
                suggested_action="The source project remains unchanged. Verify the destination and retry.",
            ) from exc

        try:
            shutil.rmtree(source_dir)
        except Exception as exc:
            raise HeadGazeError(
                ErrorCode.INTERNAL_ERROR,
                f"Project copied to '{final_dir}', but the original source could not be removed: {exc}",
                recoverable=True,
                suggested_action=(
                    "Both copies are intact. Verify the destination package, then remove the old source manually."
                ),
            ) from exc

        self.store.unregister_project_directory(p_id)
        self.invalidate_cache(str(p_id))
        return MoveProjectReceipt(
            project_id=str(p_id),
            old_workspace_root=str(source_root),
            new_workspace_root=str(destination_root),
        )

    def delete_project(self, project_id: ProjectId | str) -> None:
        p_id = self.store._validated_project_id(project_id)
        targets = self.store.project_delete_targets(p_id)
        project_dir = targets[0][1]
        if not project_dir.exists() and not project_dir.is_symlink():
            raise HeadGazeError(
                ErrorCode.PROJECT_NOT_FOUND,
                f"Project '{p_id}' does not exist in this workspace.",
            )

        safe_targets: list[Path] = []
        registered_dir_name = self.store.project_directory_name(p_id)
        expected_dir_name = registered_dir_name if registered_dir_name is not None else str(p_id)
        expected_names = (expected_dir_name, str(p_id), str(p_id))
        for (parent, candidate), expected_name in zip(targets, expected_names):
            if not candidate.exists() and not candidate.is_symlink():
                continue
            safe_target = self._safe_project_delete_target(parent, candidate, expected_name)
            if safe_target is None:
                raise HeadGazeError(
                    ErrorCode.INVALID_ARGUMENT,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "The folder or linked result paths of project '{p_id}' failed the safety check, so deletion was cancelled. Check whether the folder is a symbolic link, a junction or an unusual path, then try again."), p_id=p_id),
                    recoverable=True,
                    suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Make sure the project folder and linked result folders are inside the current workspace, then delete again.")),
                )
            safe_targets.append(safe_target)

        # Remove legacy outputs first and the project package last. If the
        # filesystem refuses a deletion, the project card remains available
        # whenever possible so the user can see the failed operation and retry.
        for target in (*safe_targets[1:], safe_targets[0]):
            shutil.rmtree(target)
            if target.exists() or target.is_symlink():
                raise HeadGazeError(
                    ErrorCode.INTERNAL_ERROR,
                    CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Folder '{target}' of project '{p_id}' could not be deleted completely."), p_id=p_id, target=target),
                    recoverable=True,
                    suggested_action=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Close programs that use the project files, then delete the project again.")),
                )
        self.store.unregister_project_directory(p_id)
        self.invalidate_cache(str(p_id))

    def _safe_project_delete_target(
        self, parent: Path, candidate: Path, expected_name: str
    ) -> Path | None:
        """Resolve one exact project-owned child without crossing a symlink."""
        workspace_root = self.store.workspace_root
        try:
            relative_parent = parent.relative_to(workspace_root)
            current = workspace_root
            for part in relative_parent.parts:
                current = current / part
                if current.is_symlink():
                    return None
            if candidate.is_symlink() or not parent.is_dir() or not candidate.is_dir():
                return None
            parent_resolved = parent.resolve(strict=True)
            candidate_resolved = candidate.resolve(strict=True)
            parent_resolved.relative_to(workspace_root)
            if (
                parent_resolved != parent.absolute()
                or candidate_resolved.parent != parent_resolved
                or candidate_resolved.name != expected_name
            ):
                return None
            return candidate_resolved
        except (OSError, ValueError):
            return None
