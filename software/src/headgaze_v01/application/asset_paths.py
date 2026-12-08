"""Resolve assets shipped with the Software source tree or app bundle."""

from __future__ import annotations

import importlib
import logging
import os
import shutil
import sys
import threading
import uuid
from pathlib import Path
from typing import Mapping


logger = logging.getLogger(__name__)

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

    global _SOURCE_TREE_ROOT
    if _SOURCE_TREE_ROOT is None:
        _SOURCE_TREE_ROOT = _find_source_tree_root()
    return _SOURCE_TREE_ROOT


# The source-tree root depends only on where this module lives, so it is
# looked up once; Settings rows ask for it many times on the GUI thread.
_SOURCE_TREE_ROOT: Path | None = None


def _find_source_tree_root() -> Path:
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

    Candidates in order: the runtime link override for ``pytorch`` (its
    ``site-packages`` subfolder), ``HMET_TORCH_SITE``, then
    ``software_root()/runtime/pytorch/site-packages``. The override is the
    latest download, so it wins over the copy that the packaged app finds in
    its own folder at startup. The first folder holding ``torch/__init__.py``
    is added to ``sys.path`` (unless torch is already imported) and recorded in
    ``HMET_TORCH_SITE`` for subprocesses.
    """
    candidates: list[Path] = []
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get("pytorch")
    if override is not None:
        candidates.append(override / "site-packages")
    configured = os.environ.get("HMET_TORCH_SITE", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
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


_OLD_PYTORCH_PREFIX = ".hmet_old_pytorch_"
# Loaded by every process that imports torch.
_PYTORCH_CORE_LIBRARIES = ("c10.dll", "torch_cpu.dll", "torch_python.dll")


def new_old_pytorch_dir(root: Path) -> Path:
    """Return a new folder name for a replaced copy.

    Startup deletes any copy with this name that could not be deleted earlier.
    """
    return root.with_name(f"{_OLD_PYTORCH_PREFIX}{uuid.uuid4().hex[:8]}")


def pytorch_in_use(root: Path) -> bool:
    """Return whether any process has loaded the PyTorch libraries in *root*.

    Windows lets a folder be renamed while its libraries are loaded, so a
    successful rename does not prove that they are free. A loaded library
    cannot be opened for writing.
    """
    if sys.platform != "win32":
        return False
    library_dir = root / "site-packages" / "torch" / "lib"
    for name in _PYTORCH_CORE_LIBRARIES:
        try:
            with (library_dir / name).open("r+b"):
                pass
        except FileNotFoundError:
            continue
        except OSError:
            return True
    return False


def pending_pytorch_dir(root: Path) -> Path:
    """Return where a PyTorch download waits until the next start."""
    return root.with_name(f".hmet_pending_{root.name}")


def has_pending_pytorch(root: Path) -> bool:
    """Return whether a complete PyTorch download waits for the next start."""
    site = pending_pytorch_dir(root) / "site-packages"
    return all((site / name / "__init__.py").is_file() for name in ("torch", "torchvision"))


def _swap_in_pending_pytorch(root: Path) -> bool:
    if pytorch_in_use(root):
        logger.warning("PyTorch is in use and will be replaced at a later start")
        return False
    old = new_old_pytorch_dir(root)
    try:
        # A previous swap may have stopped halfway and left no ``root``.
        moved = root.exists()
        if moved:
            os.replace(root, old)
        try:
            os.replace(pending_pytorch_dir(root), root)
        except OSError:
            if moved:
                os.replace(old, root)
            raise
    except OSError as error:
        # Usually a short lock, such as a virus scan; the next start tries again.
        logger.warning("PyTorch was not replaced: %s", type(error).__name__)
        return False
    logger.info("Replaced PyTorch with the newer download")
    return True


def _remove_old_pytorch(parents: list[Path]) -> None:
    for parent in parents:
        try:
            leftovers = [
                path
                for path in parent.iterdir()
                if path.name.startswith(_OLD_PYTORCH_PREFIX)
                and path.is_dir()
                and not path.is_symlink()
            ]
        except OSError:
            continue
        for path in leftovers:
            shutil.rmtree(path, ignore_errors=True)


def apply_pending_pytorch() -> bool:
    """Put a waiting PyTorch download into place; call once at app startup.

    Does nothing after torch was imported, because its files are then in use.
    Worker processes must not call this. Replaced copies are deleted in the
    background.
    """
    if "torch" in sys.modules:
        return False
    with _THIRD_PARTY_LOCK:
        override = _THIRD_PARTY_LINK_OVERRIDES.get("pytorch")
    roots = [] if override is None else [override]
    default_root = software_root() / "runtime" / "pytorch"
    if default_root not in roots:
        roots.append(default_root)
    applied = False
    for root in roots:
        if has_pending_pytorch(root) and _swap_in_pending_pytorch(root):
            applied = True
    parents = [
        parent
        for parent in dict.fromkeys(root.parent for root in roots)
        if parent.is_dir() and any(parent.glob(f"{_OLD_PYTORCH_PREFIX}*"))
    ]
    if parents:
        threading.Thread(
            target=_remove_old_pytorch,
            args=(parents,),
            name="hmet-old-pytorch-cleanup",
            daemon=True,
        ).start()
    if applied:
        importlib.invalidate_caches()
        ensure_torch_import_path()
    return applied


def prepare_ultralytics_import() -> None:
    """Make the downloaded Ultralytics source importable without auto-install.

    ``YOLO_AUTOINSTALL=False`` stops Ultralytics from running ``pip install`` in
    the frozen app. The source root is added to ``sys.path`` through the usual
    vendor mechanism (override, else ``assets/third_party/ultralytics``).
    """
    os.environ.setdefault("YOLO_AUTOINSTALL", "False")
    ensure_vendor_import_path("ultralytics")
