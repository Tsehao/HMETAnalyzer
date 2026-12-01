"""Find one recording's saved time alignments and files left by deleted datasets.

A method folder such as ``motion_dtw`` holds the alignment files *and* the
``gaze_transfer`` datasets, so an alignment is never simply the whole folder.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALIGNMENT_FILE = "alignment_result.json"
CONFIRMED_PREFIX = "confirmed_"
TRANSFER_DIR = "gaze_transfer"
# Intermediate results of a transfer: ``gaze_transfer/postfix/<transfer_run_id>``.
SIDECAR_DIR = "postfix"
_SNAPSHOT_FILE = "temporal_alignment_snapshot.json"
_DATASET_MARKERS = ("manifest.json", "gaze_transfer_results.csv", "checkpoints/run_status.json")
_OWNER_FILES = (
    "manifest.json",
    "transfer_manifest.json",
    "postfix_manifest.json",
    "post_fixation_mapping_lineage.json",
    "checkpoints/run_status.json",
)


@dataclass(frozen=True)
class SyncFile:
    """One file or folder to move, with a name that is unique in the trash."""

    path: Path
    label: str


@dataclass(frozen=True)
class SavedAlignments:
    files: tuple[SyncFile, ...]
    folders: tuple[Path, ...]  # folders that hold an alignment_result.json
    confirmed: bool


def recording_sync_roots(
    store: Any, project_id: str, recording_id: str, recording_dir: Path
) -> tuple[Path, ...]:
    """Return every place a reader may find this recording's sync results."""

    candidates = [
        store.project_derived_runs_recording_dir(project_id, recording_id) / "sync",
        recording_dir / "derived" / "sync",
        *(
            root / recording_id / "sync"
            for root in store.legacy_project_derived_runs_roots(project_id)
        ),
    ]
    return tuple(
        root
        for root in candidates
        if root.is_dir() and not any(p.is_symlink() for p in (root, root.parent, root.parent.parent))
    )


def _folders(parent: Path) -> list[Path]:
    if not parent.is_dir() or parent.is_symlink():
        return []
    return sorted(
        path for path in parent.iterdir() if path.is_dir() and not path.is_symlink()
    )


def saved_alignments(roots: tuple[Path, ...]) -> SavedAlignments:
    """List the automatic and confirmed alignments, without any dataset."""

    files: list[SyncFile] = []
    folders: list[Path] = []
    confirmed = False
    for index, root in enumerate(roots):
        prefix = f"{index}_" if index else ""
        for folder in _folders(root):
            is_confirmed = folder.name.startswith(CONFIRMED_PREFIX)
            has_result = (folder / ALIGNMENT_FILE).is_file()
            if not (has_result or is_confirmed) or any(
                (folder / name).exists() for name in _DATASET_MARKERS
            ):
                continue
            if has_result:
                folders.append(folder)
                confirmed = confirmed or is_confirmed
            if not (folder / TRANSFER_DIR).exists():
                files.append(SyncFile(folder, f"{prefix}{folder.name}"))
                continue
            files.extend(
                SyncFile(child, f"{prefix}{folder.name}_{child.name}")
                for child in sorted(folder.iterdir())
                if child.name != TRANSFER_DIR and not child.is_symlink()
            )
    return SavedAlignments(tuple(files), tuple(folders), confirmed)


def _transfer_dirs(roots: tuple[Path, ...]) -> list[Path]:
    found: list[Path] = []
    for root in roots:
        for parent in (root, *_folders(root)):
            transfer = parent / TRANSFER_DIR
            if transfer.is_dir() and not transfer.is_symlink():
                found.append(transfer)
    return found


def _datasets(transfer_dir: Path) -> list[Path]:
    return [transfer_dir, *(f for f in _folders(transfer_dir) if f.name != SIDECAR_DIR)]


def datasets_need_alignment(roots: tuple[Path, ...]) -> bool:
    """Whether an old dataset has no alignment copy of its own.

    Rebuilding such a dataset reads the saved alignment, and would silently
    assume a zero offset without it.
    """

    return any(
        (folder / "gaze_transfer_results.csv").is_file()
        and not (folder / _SNAPSHOT_FILE).is_file()
        for transfer_dir in _transfer_dirs(roots)
        for folder in _datasets(transfer_dir)
    )


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    except OSError:
        return ""


def orphaned_sidecars(roots: tuple[Path, ...]) -> tuple[SyncFile, ...]:
    """List intermediate results whose dataset has been deleted."""

    found: list[SyncFile] = []
    for index, transfer_dir in enumerate(_transfer_dirs(roots)):
        sidecars = _folders(transfer_dir / SIDECAR_DIR)
        if not sidecars:
            continue
        datasets = _datasets(transfer_dir)
        owners = "\n".join(
            _read_text(folder / name) for folder in datasets for name in _OWNER_FILES
        )
        names = {folder.name for folder in datasets}
        prefix = f"{index}_" if index else ""
        found.extend(
            SyncFile(folder, f"{prefix}{folder.name}")
            for folder in sidecars
            if folder.name not in names and folder.name not in owners
        )
    return tuple(found)


def dataset_sidecar(dataset_dir: Path) -> Path | None:
    """Return the intermediate results that belong to one transfer dataset."""

    if dataset_dir.parent.name != TRANSFER_DIR:
        return None
    for name in ("manifest.json", "checkpoints/run_status.json"):
        try:
            run_id = json.loads(_read_text(dataset_dir / name) or "{}").get("transfer_run_id")
        except (ValueError, AttributeError):
            continue
        # Only a plain folder name may be joined to the path.
        if isinstance(run_id, str) and run_id and Path(run_id).name == run_id and run_id != "..":
            sidecar = dataset_dir.parent / SIDECAR_DIR / run_id
            if sidecar.is_dir() and not any(
                p.is_symlink() for p in (sidecar, sidecar.parent)
            ):
                return sidecar
    return None
