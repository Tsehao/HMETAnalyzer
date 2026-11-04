"""Resolve the application's workspace root without changing explicit callers."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path


def resolve_workspace_root(
    workspace_root: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    frozen: bool | None = None,
) -> Path:
    """Resolve an explicit root, a source-development root, or the cwd default.

    ``HMET_WORKSPACE_ROOT`` is set by the project development launcher. Frozen
    builds ignore it and retain their existing current-directory default.
    """
    if workspace_root:
        return Path(workspace_root).resolve()

    if environ is None:
        environ = os.environ
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))

    if not frozen:
        development_root = environ.get("HMET_WORKSPACE_ROOT", "").strip()
        if development_root:
            return Path(development_root).resolve()

    return Path.cwd().resolve()


def source_app_project_path_map(
    explicit_workspace_root: str | Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    frozen: bool | None = None,
) -> Path | None:
    """Return the opt-in recent-project map for the source app's default workspace.

    Explicit workspace callers and frozen applications never use this map.
    The development launcher sets both environment variables only for source
    app launches.
    """
    if explicit_workspace_root:
        return None
    if environ is None:
        environ = os.environ
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen or not environ.get("HMET_WORKSPACE_ROOT", "").strip():
        return None

    map_value = environ.get("HMET_PROJECT_PATH_MAP", "").strip()
    if not map_value:
        return None
    map_path = Path(map_value).expanduser()
    if not map_path.is_absolute():
        return None
    return map_path


def resolve_recent_project_path(
    project_path: str | Path,
    *,
    mapping_file: str | Path | None = None,
    repository_root: str | Path | None = None,
    frozen: bool | None = None,
) -> Path:
    """Resolve one persisted recent path, applying only an approved source map.

    The map is read-only and accepts exact absolute source keys. A mapped target
    must exist as a directory inside the supplied repository root. Invalid,
    absent, unknown, or unsafe entries leave the persisted path unchanged.
    """
    candidate = Path(project_path).expanduser().resolve()
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if frozen or mapping_file is None or repository_root is None:
        return candidate

    try:
        repo = Path(repository_root).expanduser().resolve()
        map_path = Path(mapping_file).expanduser().resolve()
        if not map_path.is_relative_to(repo):
            return candidate
        document = json.loads(map_path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            return candidate
        if document.get("schema_version") != "project-path-migrations/v1":
            return candidate
        paths = document.get("paths")
        if not isinstance(paths, dict):
            return candidate

        for old_value, new_value in paths.items():
            if not isinstance(old_value, str) or not isinstance(new_value, str):
                continue
            old_path = Path(old_value).expanduser()
            new_path = Path(new_value).expanduser()
            if not old_path.is_absolute() or not new_path.is_absolute():
                continue
            if old_path.resolve(strict=False) != candidate:
                continue
            target = new_path.resolve(strict=False)
            if target == repo or not target.is_relative_to(repo) or not target.is_dir():
                return candidate
            return target
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return candidate

    return candidate
