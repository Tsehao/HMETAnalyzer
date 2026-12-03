"""List of downloaded components that live outside the install and user folders.

The Windows uninstaller removes the folders the app creates beside the program
and, if the user agrees, the per-user data folder. Components the user chose to
download into another folder (a custom download root or a linked component
tree) cannot be found from there, so the app keeps their paths in
``external_components.txt`` in the user data folder. The uninstaller shows these
paths so the user can remove them; it never deletes them by itself, because
such a folder may also hold the user's own files.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from hmet_analyzer.infrastructure.logging import default_log_dir

MANIFEST_FILE_NAME = "external_components.txt"

# Folders the downloads create below a download root (see the third-party
# catalogue ``relative_root`` values and ``runtime/pytorch``).
DOWNLOAD_SUBFOLDERS: tuple[str, ...] = (
    "tools/ffmpeg",
    "runtime/pytorch",
    "assets/checkpoints",
    "assets/third_party",
    "materials/sync_mapping/mast3r",
    "materials/sync_mapping/co-tracker",
)


def user_data_root() -> Path:
    """Per-user HMET folder (``%LOCALAPPDATA%\\HMET Analyzer`` when installed).

    Same parent as the log folder, so development runs stay under the project TMP.
    """
    return default_log_dir().parent


def manifest_path(root: Path | None = None) -> Path:
    return (root or user_data_root()) / MANIFEST_FILE_NAME


def _is_inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def external_component_paths(
    download_root: str,
    linked_paths: Iterable[str],
    *,
    excluded_roots: Iterable[Path],
) -> list[str]:
    """Return existing component folders outside the folders the uninstaller cleans."""
    excluded = [Path(p).resolve() for p in excluded_roots]
    candidates: list[Path] = []
    root_text = str(download_root or "").strip()
    if root_text:
        root = Path(root_text).expanduser()
        candidates.extend(root / sub for sub in DOWNLOAD_SUBFOLDERS)
        candidates.append(root / "runtime" / ".hmet_pending_pytorch")
    candidates.extend(Path(p).expanduser() for p in linked_paths if str(p or "").strip())
    result: list[str] = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if not resolved.exists() or any(_is_inside(resolved, ex) for ex in excluded):
            continue
        text = str(resolved)
        if text not in result:
            result.append(text)
    return result


def write_manifest(paths: Iterable[str], root: Path | None = None) -> Path | None:
    """Replace the manifest with ``paths`` (UTF-8, one per line); remove it when empty.

    Returns the manifest path, or ``None`` when it could not be written.
    """
    target = manifest_path(root)
    lines = [str(p) for p in paths]
    try:
        if not lines:
            if target.exists():
                target.unlink()
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        # UTF-8 with BOM so the Inno Setup uninstaller reads non-ASCII paths.
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        os.replace(tmp, target)
        return target
    except OSError:
        return None
