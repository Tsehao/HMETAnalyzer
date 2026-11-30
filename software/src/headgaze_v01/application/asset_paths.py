"""Resolve assets shipped with the Software source tree or app bundle."""

from __future__ import annotations

import importlib
import os
import sys
import threading
from pathlib import Path
from typing import Mapping


_THIRD_PARTY_LOCK = threading.RLock()
_THIRD_PARTY_LINK_OVERRIDES: dict[str, Path] = {}


def set_third_party_link_overrides(links: Mapping[str, str | Path] | None) -> None:
    """Register verified local roots for third-party source trees at runtime.

    Keys are canonical component IDs (``sam2``, ``dinov2``, ``lightglue``,
    ``cutie``, ``mast3r``, ``co-tracker``).  Values are the component root
    directories produced by download or manual configuration.
    """
    cleaned: dict[str, Path] = {}
    for key, raw in dict(links or {}).items():
        comp = str(key or "").strip()
        raw_path = str(raw or "").strip()
        if not comp or not raw_path:
            continue
        cleaned[comp] = Path(raw_path).expanduser().resolve()
    with _THIRD_PARTY_LOCK:
        _THIRD_PARTY_LINK_OVERRIDES.clear()
        _THIRD_PARTY_LINK_OVERRIDES.update(cleaned)
    ensure_ffmpeg_on_path()
    ensure_torch_import_path()


def get_third_party_link_overrides() -> dict[str, Path]:
    with _THIRD_PARTY_LOCK:
        return dict(_THIRD_PARTY_LINK_OVERRIDES)


def resolve_third_party_component_root(
    component_id: str,
    relative_root: str = "",
) -> Path:
    """Return the active directory for *component_id* (override -> default)."""
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get(component_id)
    if override is not None:
        return override
    if relative_root:
        return (software_root() / relative_root).resolve()
    return third_party_path(component_id)


def sync_mapping_root() -> Path:
    """Resolve the active ``materials/sync_mapping`` root directory.

    Honors downloaded ``mast3r`` / ``co-tracker`` overrides first (using their
    parent directory when the component tree was downloaded into a user-writable
    directory outside ``software_root()``), then ``software_root()``.
    """
    with _THIRD_PARTY_LOCK:
        for key in ("mast3r", "co-tracker"):
            override = _THIRD_PARTY_LINK_OVERRIDES.get(key)
            if override is not None and override.is_dir():
                return override.parent.resolve()
    return (software_root() / "materials" / "sync_mapping").resolve()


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
    """Return an absolute path below the vendored third-party sources.

    When a runtime link override exists for *name* (for example from a user
    download into a writable directory), avoid double-nesting ``repo`` or
    ``facebookresearch_dinov2_main`` if the stored root already ends with it.
    """
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get(name)
    if override is not None:
        trimmed = list(parts)
        if trimmed and trimmed[0] == override.name:
            trimmed = trimmed[1:]
        return (override / Path(*trimmed) if trimmed else override).resolve()
    return (software_root() / "assets" / "third_party" / name / Path(*parts)).resolve()


def ensure_vendor_import_path(name: str, *parts: str) -> Path:
    """Add a vendored import root to ``sys.path`` when it exists."""
    root = third_party_path(name, *parts)
    if root.is_dir():
        resolved = str(root)
        if resolved not in sys.path:
            sys.path.insert(0, resolved)
            importlib.invalidate_caches()
    return root


def _ffmpeg_executable_name() -> str:
    return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


def ensure_ffmpeg_on_path() -> Path | None:
    """Prepend a downloaded ffmpeg ``bin`` directory to ``PATH``.

    Candidates in order: the runtime link override for ``ffmpeg`` (its ``bin``
    subfolder), then ``software_root()/tools/ffmpeg/bin``. Returns the first
    directory that holds the ffmpeg executable, or ``None`` when none does.
    """
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get("ffmpeg")
    candidates: list[Path] = []
    if override is not None:
        candidates.append(override / "bin")
    candidates.append(software_root() / "tools" / "ffmpeg" / "bin")

    exe_name = _ffmpeg_executable_name()
    for candidate in candidates:
        if not (candidate / exe_name).is_file():
            continue
        resolved = candidate.resolve()
        current = os.environ.get("PATH", "")
        entries = {
            os.path.normcase(os.path.normpath(entry))
            for entry in current.split(os.pathsep)
            if entry
        }
        if os.path.normcase(os.path.normpath(str(resolved))) not in entries:
            os.environ["PATH"] = (
                f"{resolved}{os.pathsep}{current}" if current else str(resolved)
            )
        return resolved
    return None


def ensure_torch_import_path() -> Path | None:
    """Make a downloaded PyTorch ``site-packages`` folder importable.

    Candidates in order: ``HMET_TORCH_SITE``, the runtime link override for
    ``pytorch`` (its ``site-packages`` subfolder), then
    ``software_root()/runtime/pytorch/site-packages``. The first folder holding
    ``torch/__init__.py`` is added to ``sys.path`` (unless torch is already
    imported) and recorded in ``HMET_TORCH_SITE`` for subprocesses.
    """
    candidates: list[Path] = []
    configured = os.environ.get("HMET_TORCH_SITE", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get("pytorch")
    if override is not None:
        candidates.append(override / "site-packages")
    candidates.append(software_root() / "runtime" / "pytorch" / "site-packages")

    for candidate in candidates:
        if not (candidate / "torch" / "__init__.py").is_file():
            continue
        resolved = candidate.resolve()
        if "torch" not in sys.modules:
            resolved_str = str(resolved)
            if resolved_str not in sys.path:
                sys.path.insert(0, resolved_str)
                importlib.invalidate_caches()
        os.environ["HMET_TORCH_SITE"] = str(resolved)
        return resolved
    return None


def prepare_ultralytics_import() -> None:
    """Make the downloaded Ultralytics source importable without auto-install.

    ``YOLO_AUTOINSTALL=False`` stops Ultralytics from running ``pip install`` in
    the frozen app. The source root is added to ``sys.path`` through the usual
    vendor mechanism (override, else ``assets/third_party/ultralytics``).
    """
    os.environ.setdefault("YOLO_AUTOINSTALL", "False")
    ensure_vendor_import_path("ultralytics")
