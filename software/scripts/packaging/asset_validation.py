#!/usr/bin/env python3
"""Shared MODEL_ASSETS_MANIFEST validators for the packaging scripts.

Extracted from the retired macOS build script so the Windows build can
validate both manifests without depending on platform-specific builders.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SYNC_MAPPING_ROOT = PROJECT_ROOT / "materials" / "sync_mapping"
ASSETS_ROOT = PROJECT_ROOT / "assets"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_sync_mapping_assets() -> None:
    """Fail before packaging if Software's pinned Sync runtime is incomplete."""
    manifest_path = SYNC_MAPPING_ROOT / "MODEL_ASSETS_MANIFEST.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Sync Mapping asset manifest is missing: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        components = manifest["components"]
        mast3r = components["mast3r"]
        cotracker = components["co_tracker"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid Sync Mapping asset manifest: {manifest_path}: {exc}") from exc

    required_files = (
        "mast3r/mast3r/model.py",
        "mast3r/mast3r/cloud_opt/sparse_ga.py",
        "mast3r/dust3r/dust3r/utils/image.py",
        "mast3r/dust3r/croco/models/croco.py",
        "co-tracker/cotracker/models/build_cotracker.py",
        *mast3r.get("license_files", ()),
        *mast3r.get("dependencies", {}).get("dust3r", {}).get("license_files", ()),
        *mast3r.get("dependencies", {}).get("croco", {}).get("license_files", ()),
        *cotracker.get("license_files", ()),
    )
    missing = [str(SYNC_MAPPING_ROOT / relative) for relative in required_files
               if not (SYNC_MAPPING_ROOT / relative).is_file()]
    pipeline_file = (
        PROJECT_ROOT / "src" / "headgaze_v01" / "application" / "gaze_transfer_pipeline.py"
    )
    if not pipeline_file.is_file():
        missing.append(str(pipeline_file))

    invalid_checkpoints: list[str] = []
    for component in (mast3r, cotracker):
        checkpoint = component.get("checkpoint", {})
        path = SYNC_MAPPING_ROOT / str(checkpoint.get("path", ""))
        if not path.is_file():
            invalid_checkpoints.append(f"missing: {path}")
            continue
        expected_size = checkpoint.get("size_bytes")
        expected_hash = checkpoint.get("sha256")
        if path.stat().st_size != expected_size:
            invalid_checkpoints.append(
                f"size mismatch: {path} (expected {expected_size}, got {path.stat().st_size})"
            )
        elif _sha256(path) != expected_hash:
            invalid_checkpoints.append(f"SHA-256 mismatch: {path}")

    if missing or invalid_checkpoints:
        details = []
        if missing:
            details.append("Missing runtime files:\n  " + "\n  ".join(missing))
        if invalid_checkpoints:
            details.append("Invalid model checkpoints:\n  " + "\n  ".join(invalid_checkpoints))
        raise RuntimeError(
            "Software cannot build a self-contained Sync runtime package:\n"
            + "\n".join(details)
            + f"\nProvision and verify files under {SYNC_MAPPING_ROOT}."
        )


def validate_algorithm_assets(assets_root: Path = ASSETS_ROOT) -> None:
    """Fail before packaging if Software-owned model and vendor assets are incomplete."""
    manifest_path = assets_root / "MODEL_ASSETS_MANIFEST.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Algorithm asset manifest is missing: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        checkpoints = manifest["checkpoints"]
        third_party = manifest["third_party"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid algorithm asset manifest: {manifest_path}: {exc}") from exc

    invalid: list[str] = []
    for checkpoint in checkpoints:
        relative = str(checkpoint.get("path", ""))
        path = (assets_root / relative).resolve()
        if not path.is_relative_to(assets_root.resolve()):
            invalid.append(f"path escapes assets root: {relative}")
            continue
        if not path.is_file():
            invalid.append(f"missing checkpoint: {path}")
            continue
        expected_size = checkpoint.get("size_bytes")
        expected_hash = checkpoint.get("sha256")
        if path.stat().st_size != expected_size:
            invalid.append(
                f"size mismatch: {path} (expected {expected_size}, got {path.stat().st_size})"
            )
        elif _sha256(path) != expected_hash:
            invalid.append(f"SHA-256 mismatch: {path}")

    for component in third_party:
        root = (assets_root / str(component.get("root", ""))).resolve()
        if not root.is_relative_to(assets_root.resolve()):
            invalid.append(f"vendor root escapes assets root: {component.get('name')}")
            continue
        for relative in component.get("required_files", ()):
            path = (root / str(relative)).resolve()
            if not path.is_relative_to(root):
                invalid.append(f"vendor file escapes its root: {component.get('name')}/{relative}")
            elif not path.is_file():
                invalid.append(f"missing {component.get('name')} runtime/license file: {path}")

    if invalid:
        raise RuntimeError(
            "Software cannot build a self-contained algorithm asset bundle:\n  "
            + "\n  ".join(invalid)
            + f"\nRestore and verify files under {assets_root}."
        )
