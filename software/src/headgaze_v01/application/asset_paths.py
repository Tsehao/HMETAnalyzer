"""Resolve assets shipped with the Software source tree or app bundle."""

from __future__ import annotations

import os
from pathlib import Path
import sys


def software_root() -> Path:
    """Return the root containing Software-owned models and vendor resources."""
    configured = os.environ.get("HMET_ASSET_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()

    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root).resolve()

    module_path = Path(__file__).resolve()
    for parent in module_path.parents:
        if (parent / "assets" / "checkpoints").is_dir():
            return parent
        if (parent / "materials" / "sync_mapping").is_dir():
            return parent

    # Source-tree fallback for development before optional assets are provisioned.
    return module_path.parents[3]


def asset_path(*parts: str) -> Path:
    """Return an absolute path below the Software-owned assets directory."""
    return (software_root() / "assets" / Path(*parts)).resolve()


def third_party_path(name: str, *parts: str) -> Path:
    """Return an absolute path below the vendored third-party sources."""
    return (software_root() / "assets" / "third_party" / name / Path(*parts)).resolve()


def ensure_vendor_import_path(name: str, *parts: str) -> Path:
    """Add a vendored import root to ``sys.path`` when it exists."""
    root = third_party_path(name, *parts)
    if root.is_dir():
        resolved = str(root)
        if resolved not in sys.path:
            sys.path.insert(0, resolved)
    return root
