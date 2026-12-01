"""Gitless download & verification for pinned upstream GitHub source trees.

Replaces the external ``git`` CLI requirement so both the Settings UI (Mode A
Windows EXE installer and Mode B source checkout) and ``fetch_third_party.py``
download exact commit snapshots directly from official GitHub archive ZIP URLs,
strip the top-level GitHub directory, reject any Zip-Slip path traversal, retain
upstream LICENSE/NOTICE files, and apply Cutie's documented local patches.
"""

from __future__ import annotations

import fnmatch
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from headgaze_v01.application.asset_download_service import (
    DownloadCancelledError,
    DownloadProgress,
    DownloadResult,
    download_file,
    local_disk_error_reason,
    probe_directory_writable,
    raise_if_cancelled,
    replace_with_retry,
)
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText
from headgaze_v01.application.asset_paths import (
    resolve_third_party_component_root,
    software_root,
)

logger = logging.getLogger(__name__)

_GH = "https://github.com/"
_LABEL_LICENSE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "License text"))
_LABEL_DUST3R = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "DUSt3R license"))
_LABEL_CROCO = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "CroCo license"))
_LABEL_CCTORCH = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "cctorch license"))
_LABEL_PYTORCH = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "PyTorch license"))
_LABEL_TORCHVISION = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "torchvision license"))
_LABEL_NVIDIA = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "NVIDIA CUDA terms"))

_CORE_FILE = "cutie/inference/inference_core.py"
CUTIE_EDITS: tuple[tuple[str, str, str | None], ...] = (
    (
        "cutie/inference/image_feature_store.py",
        "            del self._store[index]\n",
        "\n    def clear(self) -> None:\n"
        '        """Drop all cached features after an inference-memory reset."""\n'
        "        self._store.clear()\n",
    ),
    (
        _CORE_FILE,
        "        self.memory = MemoryManager(cfg=self.cfg, object_manager=self.object_manager)\n",
        "        self.image_feature_store.clear()\n",
    ),
    (
        _CORE_FILE,
        "        self.memory.clear_non_permanent_memory()\n",
        "        self.image_feature_store.clear()\n",
    ),
    (
        _CORE_FILE,
        "        self.memory.clear_sensory_memory()\n",
        "        self.image_feature_store.clear()\n",
    ),
    (
        _CORE_FILE,
        "        memory_readout = self.memory.read(",
        None,
    ),
)
_CORE_BEFORE = (
    "        # Quality-driven tracking may clear sensory memory after rejecting a\n"
    "        # candidate.  Recreate zero sensory state before the next read instead\n"
    "        # of assuming every object still has an entry from the previous step.\n"
    "        self.memory.initialize_sensory_if_needed(key, self.object_manager.all_obj_ids)\n\n"
)


@dataclass(frozen=True)
class ThirdPartySourcePart:
    """One pinned upstream GitHub commit snapshot belonging to a component."""

    repo: str
    rev: str
    relative_dest: str  # relative to target software/assets base root
    include: tuple[str, ...]
    exclude: tuple[str, ...] = ()
    url: str = ""  # explicit archive URL; empty means the GitHub archive of ``rev``
    # False for wheels/zips without a single wrapping directory (keep all paths).
    strip_top_dir: bool = True
    sha256: str = ""  # expected archive digest; empty skips the check
    size_bytes: int = 0  # expected archive size; 0 skips the check

    @property
    def archive_url(self) -> str:
        if self.url:
            return self.url
        return f"https://github.com/{self.repo}/archive/{self.rev}.zip"


@dataclass(frozen=True)
class ThirdPartySourceEntry:
    """User-visible third-party source library entry managed by HMET."""

    component_id: str
    name: str
    parts: tuple[ThirdPartySourcePart, ...]
    relative_root: str  # canonical location below software/ or fallback assets root
    check_files: tuple[str, ...]  # relative to resolved component root
    license: str
    upstream_repo_url: str
    license_summary: str
    commercial_use_allowed: bool
    redistribution_allowed: bool
    require_explicit_consent: bool = True
    note: str = ""
    # Packages/executables that count as "present" when the component is
    # installed outside HMET (e.g. pip-installed ultralytics or ffmpeg on PATH).
    fallback_modules: tuple[str, ...] = ()
    fallback_executables: tuple[str, ...] = ()
    # (label, https URL) pairs for the upstream licence pages.
    license_links: tuple[tuple[str, str], ...] = ()
    # How the bytes arrive: "source_archive" | "release_build" | "wheel".
    delivery: str = "source_archive"

    @property
    def primary_download_url(self) -> str:
        return self.parts[0].archive_url if self.parts else ""

    @property
    def revision(self) -> str:
        return self.parts[0].rev if self.parts else ""


@dataclass(frozen=True)
class ThirdPartySourceStatus:
    """Resolved on-disk readiness for one third-party source component."""

    component_id: str
    present: bool
    resolved_path: Path | None
    missing_files: tuple[str, ...] = ()


_THIRD_PARTY_ENTRIES: tuple[ThirdPartySourceEntry, ...] = (
    ThirdPartySourceEntry(
        component_id="sam2",
        name="SAM 2 (Meta)",
        parts=(
            ThirdPartySourcePart(
                repo="facebookresearch/sam2",
                rev="2b90b9f5ceec907a1c18123530e92e794ad901a4",
                relative_dest="assets/third_party/sam2",
                include=(
                    "LICENSE",
                    "LICENSE_cctorch",
                    "MANIFEST.in",
                    "pyproject.toml",
                    "setup.py",
                    "sam2",
                ),
            ),
        ),
        relative_root="assets/third_party/sam2",
        check_files=("sam2/build_sam.py", "setup.py"),
        license="Apache-2.0 / BSD-3-Clause",
        upstream_repo_url="https://github.com/facebookresearch/sam2",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "SAM 2 source is licensed under Apache-2.0 (bundled cctorch under "
            "BSD-3-Clause); upstream LICENSE files are preserved.",
        )),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=False,
        note="Interactive Frame & Photo AOI segmentation package.",
        license_links=(
            (_LABEL_LICENSE, _GH + "facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE"),
            (_LABEL_CCTORCH, _GH + "facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE_cctorch"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="dinov2",
        name="DINOv2 (Meta)",
        parts=(
            ThirdPartySourcePart(
                repo="facebookresearch/dinov2",
                rev="7764ea0f912e53c92e82eb78a2a1631e92725fc8",
                relative_dest="assets/third_party/dinov2/facebookresearch_dinov2_main",
                include=("*",),
                exclude=("notebooks", "notebooks/*", "docs", "docs/*"),
            ),
        ),
        relative_root="assets/third_party/dinov2/facebookresearch_dinov2_main",
        check_files=("hubconf.py",),
        license="Apache-2.0 (source)",
        upstream_repo_url="https://github.com/facebookresearch/dinov2",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "Both the DINOv2 repository code and its pretrained weights are licensed "
            "under Apache-2.0; upstream license and copyright notices are preserved.",
        )),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=False,
        note="Local torch.hub backbone source for AOI Mapping V3 & localization.",
        license_links=(
            (_LABEL_LICENSE, _GH + "facebookresearch/dinov2/blob/7764ea0f912e53c92e82eb78a2a1631e92725fc8/LICENSE"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="lightglue",
        name="LightGlue (CVG)",
        parts=(
            ThirdPartySourcePart(
                repo="cvg/LightGlue",
                rev="eb42fee2d71449efb0aa5c10549752b5d75384d8",
                relative_dest="assets/third_party/lightglue",
                include=("LICENSE", "lightglue"),
            ),
        ),
        relative_root="assets/third_party/lightglue",
        check_files=("lightglue/__init__.py",),
        license="Apache-2.0",
        upstream_repo_url="https://github.com/cvg/LightGlue",
        license_summary=CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; upstream LICENSE file is preserved.")),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=False,
        note="Keypoint correspondence source module for AOI matching.",
        license_links=(
            (_LABEL_LICENSE, _GH + "cvg/LightGlue/blob/eb42fee2d71449efb0aa5c10549752b5d75384d8/LICENSE"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="cutie",
        name="Cutie (hkchengrex)",
        parts=(
            ThirdPartySourcePart(
                repo="hkchengrex/Cutie",
                rev="ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a",
                relative_dest="assets/third_party/cutie/repo",
                include=("*",),
                exclude=("docs", "docs/*", "examples", "examples/*", "README.md"),
            ),
        ),
        relative_root="assets/third_party/cutie/repo",
        check_files=("cutie/inference/inference_core.py",),
        license="MIT",
        upstream_repo_url="https://github.com/hkchengrex/Cutie",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "Licensed under MIT; upstream LICENSE is preserved and HMET's "
            "memory-reset inference patches are applied automatically.",
        )),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=False,
        note="Dense video object segmentation & tracking source.",
        license_links=(
            (_LABEL_LICENSE, _GH + "hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="mast3r",
        name="MASt3R + DUSt3R + CroCo (NAVER)",
        parts=(
            ThirdPartySourcePart(
                repo="naver/mast3r",
                rev="f5209afc300cec36239a7ac992263f36847bbba0",
                relative_dest="materials/sync_mapping/mast3r",
                include=("LICENSE", "NOTICE", "CHECKPOINTS_NOTICE", "mast3r"),
            ),
            ThirdPartySourcePart(
                repo="naver/dust3r",
                rev="3cc8c88c413bb9e34c41db0e0eef99c2ee010b12",
                relative_dest="materials/sync_mapping/mast3r/dust3r",
                include=("LICENSE", "dust3r"),
            ),
            ThirdPartySourcePart(
                repo="naver/croco",
                rev="d7de0705845239092414480bd829228723bf20de",
                relative_dest="materials/sync_mapping/mast3r/dust3r/croco",
                include=("*",),
                exclude=("assets", "assets/*", "*.ipynb", "README.md"),
            ),
        ),
        relative_root="materials/sync_mapping/mast3r",
        check_files=("mast3r/model.py", "dust3r/dust3r/model.py"),
        license="CC BY-NC-SA 4.0",
        upstream_repo_url="https://github.com/naver/mast3r",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "MASt3R, DUSt3R, and CroCo are licensed under CC BY-NC-SA 4.0 "
            "(non-commercial use only, attribution & share-alike required; "
            "LICENSE/NOTICE files preserved).",
        )),
        commercial_use_allowed=False,
        redistribution_allowed=True,
        require_explicit_consent=True,
        note="3D multi-view geometry source required for Video Sync MASt3R modes.",
        license_links=(
            (_LABEL_LICENSE, _GH + "naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/LICENSE"),
            (_LABEL_DUST3R, _GH + "naver/dust3r/blob/3cc8c88c413bb9e34c41db0e0eef99c2ee010b12/LICENSE"),
            (_LABEL_CROCO, _GH + "naver/croco/blob/d7de0705845239092414480bd829228723bf20de/LICENSE"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="co-tracker",
        name="CoTracker3 (Meta)",
        parts=(
            ThirdPartySourcePart(
                repo="facebookresearch/co-tracker",
                rev="82e02e8029753ad4ef13cf06be7f4fc5facdda4d",
                relative_dest="materials/sync_mapping/co-tracker",
                include=("LICENSE.md", "cotracker"),
            ),
        ),
        relative_root="materials/sync_mapping/co-tracker",
        check_files=("cotracker/__init__.py",),
        license="CC BY-NC 4.0",
        upstream_repo_url="https://github.com/facebookresearch/co-tracker",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "CoTracker3 is licensed under CC BY-NC 4.0 (non-commercial use "
            "only, attribution required; LICENSE.md preserved).",
        )),
        commercial_use_allowed=False,
        redistribution_allowed=True,
        require_explicit_consent=True,
        note="Point tracking source for optical-flow gaze transfer.",
        license_links=(
            (_LABEL_LICENSE, _GH + "facebookresearch/co-tracker/blob/82e02e8029753ad4ef13cf06be7f4fc5facdda4d/LICENSE.md"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="ultralytics",
        name="Ultralytics YOLO",
        parts=(
            ThirdPartySourcePart(
                repo="ultralytics/ultralytics",
                rev="0056e6ce142bac683f712284d6ab135b34193f03",
                relative_dest="assets/third_party/ultralytics",
                include=("LICENSE", "ultralytics"),
            ),
        ),
        relative_root="assets/third_party/ultralytics",
        check_files=("ultralytics/__init__.py",),
        license="AGPL-3.0",
        upstream_repo_url="https://github.com/ultralytics/ultralytics",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "Licensed under AGPL-3.0. The license does not forbid commercial use but "
            "carries source-sharing obligations. Ultralytics requires an Enterprise "
            "License if the whole project is not open-sourced.",
        )),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=True,
        note="Runtime for YOLO instance segmentation in Frame & Photo AOI.",
        fallback_modules=("ultralytics",),
        license_links=(
            (_LABEL_LICENSE, _GH + "ultralytics/ultralytics/blob/0056e6ce142bac683f712284d6ab135b34193f03/LICENSE"),
        ),
    ),
    ThirdPartySourceEntry(
        component_id="ffmpeg",
        name="FFmpeg (gyan.dev build)",
        parts=(
            ThirdPartySourcePart(
                repo="GyanD/codexffmpeg",
                rev="7.1.1",
                relative_dest="tools/ffmpeg",
                include=("LICENSE", "bin/ffmpeg.exe", "bin/ffprobe.exe"),
                url="https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip",
            ),
        ),
        relative_root="tools/ffmpeg",
        check_files=("bin/ffmpeg.exe", "bin/ffprobe.exe"),
        license="GPL-3.0",
        upstream_repo_url="https://www.gyan.dev/ffmpeg/builds/",
        license_summary=CoreText(QT_TRANSLATE_NOOP(
            "HeadGazeCore",
            "FFmpeg 7.1.1 essentials build by gyan.dev, licensed under GPL-3.0 "
            "(includes x264/x265). HMET runs it as a separate program for video "
            "decoding and does not ship it.",
        )),
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=True,
        note="Video decoding and probing tools (ffmpeg, ffprobe).",
        fallback_executables=("ffmpeg", "ffprobe"),
        license_links=((_LABEL_LICENSE, "https://www.gnu.org/licenses/gpl-3.0.html"),),
        delivery="release_build",
    ),
)


_PYTORCH_BUILDS: dict[str, dict[str, object]] = {
    "cu130": {
        "name": "PyTorch 2.14 (CUDA 13.0)",
        "torch_url": "https://download.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp311-cp311-win_amd64.whl",
        "torch_sha256": "00fb5440e7560b3b21e5e24567c6096fec4ef65b50a7ef1a105ebed5755eef7e",
        "torch_size": 1990587822,
        "vision_url": "https://download.pytorch.org/whl/cu130/torchvision-0.29.0%2Bcu130-cp311-cp311-win_amd64.whl",
        "vision_sha256": "a580d805c23960847317f3974f7586dd321af6e177018c459b90e493007aeb08",
        "vision_size": 6406123,
    },
    "cu126": {
        "name": "PyTorch 2.14 (CUDA 12.6)",
        "torch_url": "https://download.pytorch.org/whl/cu126/torch-2.14.0%2Bcu126-cp311-cp311-win_amd64.whl",
        "torch_sha256": "d3ab36375a5a459a85c1b183832dcba83ce569596004ff7991a3ae5b62e4ae51",
        "torch_size": 2602751531,
        "vision_url": "https://download.pytorch.org/whl/cu126/torchvision-0.29.0%2Bcu126-cp311-cp311-win_amd64.whl",
        "vision_sha256": "e48c54862e70424822972056b1eec251451686a593527a22003ad284d0e92c89",
        "vision_size": 6111908,
    },
    "cpu": {
        "name": "PyTorch 2.14 (CPU)",
        "torch_url": "https://download.pytorch.org/whl/cpu/torch-2.14.0%2Bcpu-cp311-cp311-win_amd64.whl",
        "torch_sha256": "8e2c47c6556c7d5a85848634372bb2252907d411e9cad669c99406856d536eb5",
        "torch_size": 123978438,
        "vision_url": "https://download.pytorch.org/whl/cpu/torchvision-0.29.0%2Bcpu-cp311-cp311-win_amd64.whl",
        "vision_sha256": "1e9b226ec8fec75062093657ebdb2f93c3484630ced9ece5a7aa537e5a02a83f",
        "vision_size": 1376907,
    },
}

_PYTORCH_CUDA_SUMMARY = CoreText(QT_TRANSLATE_NOOP(
    "HeadGazeCore",
    "PyTorch and torchvision are licensed under BSD-3-Clause. CUDA builds include "
    "NVIDIA CUDA and cuDNN runtime libraries under the NVIDIA license terms shipped "
    "in the wheel.",
))
_PYTORCH_CPU_SUMMARY = CoreText(QT_TRANSLATE_NOOP(
    "HeadGazeCore",
    "PyTorch and torchvision are licensed under BSD-3-Clause; upstream license "
    "files are preserved.",
))
_PYTORCH_NOTE = (
    "Deep-learning runtime for AOI mapping, video sync and tracking. The build is "
    "chosen for this computer's GPU; restart HMET after the download."
)

_pytorch_variant_cache: str | None = None


def _variant_for(driver: str, cap: str) -> str:
    """Map an NVIDIA driver version and compute capability to a PyTorch build."""
    try:
        driver_major = int(str(driver).strip().split(".")[0])
        cap_tuple = tuple(int(part) for part in str(cap).strip().split("."))
    except ValueError:
        return "cpu"
    if len(cap_tuple) != 2:
        return "cpu"
    if driver_major >= 580 and cap_tuple >= (7, 5):
        return "cu130"
    if driver_major >= 560 and cap_tuple >= (5, 0):
        return "cu126"
    return "cpu"


def select_pytorch_variant() -> str:
    """Return ``cu130``, ``cu126`` or ``cpu`` for this computer.

    ``HMET_TORCH_VARIANT`` overrides the choice. Otherwise the first GPU reported
    by ``nvidia-smi`` decides; any failure selects ``cpu``. The GPU probe result
    is cached for the life of the process.
    """
    global _pytorch_variant_cache
    override = os.environ.get("HMET_TORCH_VARIANT", "").strip().lower()
    if override in _PYTORCH_BUILDS:
        return override
    if _pytorch_variant_cache is not None:
        return _pytorch_variant_cache
    variant = "cpu"
    try:
        extra: dict[str, int] = {}
        if sys.platform == "win32":
            extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=driver_version,compute_cap", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            **extra,
        )
        if proc.returncode == 0:
            first_line = proc.stdout.strip().splitlines()[0]
            driver, cap = (part.strip() for part in first_line.split(",", 1))
            variant = _variant_for(driver, cap)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        variant = "cpu"
    _pytorch_variant_cache = variant
    return variant


def _pytorch_entry(variant: str) -> ThirdPartySourceEntry:
    build = _PYTORCH_BUILDS[variant]
    rel_site = "runtime/pytorch/site-packages"
    common = {
        "relative_dest": rel_site,
        "include": ("*",),
        "strip_top_dir": False,
    }
    is_cuda = variant != "cpu"
    links: list[tuple[str, str]] = [
        (_LABEL_PYTORCH, "https://github.com/pytorch/pytorch/blob/v2.14.0/LICENSE"),
        (_LABEL_TORCHVISION, "https://github.com/pytorch/vision/blob/v0.29.0/LICENSE"),
    ]
    if is_cuda:
        links.append((_LABEL_NVIDIA, "https://docs.nvidia.com/cuda/eula/index.html"))
    return ThirdPartySourceEntry(
        component_id="pytorch",
        name=str(build["name"]),
        parts=(
            ThirdPartySourcePart(
                repo="pytorch/pytorch",
                rev=f"2.14.0+{variant}",
                url=str(build["torch_url"]),
                sha256=str(build["torch_sha256"]),
                size_bytes=int(build["torch_size"]),
                **common,
            ),
            ThirdPartySourcePart(
                repo="pytorch/vision",
                rev=f"0.29.0+{variant}",
                url=str(build["vision_url"]),
                sha256=str(build["vision_sha256"]),
                size_bytes=int(build["vision_size"]),
                **common,
            ),
        ),
        relative_root="runtime/pytorch",
        check_files=("site-packages/torch/__init__.py", "site-packages/torchvision/__init__.py"),
        license="BSD-3-Clause / NVIDIA" if is_cuda else "BSD-3-Clause",
        upstream_repo_url="https://pytorch.org",
        license_summary=_PYTORCH_CUDA_SUMMARY if is_cuda else _PYTORCH_CPU_SUMMARY,
        commercial_use_allowed=True,
        redistribution_allowed=True,
        require_explicit_consent=True,
        note=_PYTORCH_NOTE,
        fallback_modules=("torch", "torchvision"),
        license_links=tuple(links),
        delivery="wheel",
    )


def list_third_party_sources() -> list[ThirdPartySourceEntry]:
    """Return the fixed list of upstream GitHub source dependencies.

    The ffmpeg build and the PyTorch wheels are Windows-only, so they are hidden
    on other platforms. PyTorch is listed as the build chosen for this computer.
    """
    entries = [
        entry
        for entry in _THIRD_PARTY_ENTRIES
        if not (entry.component_id == "ffmpeg" and sys.platform != "win32")
    ]
    if sys.platform == "win32":
        entries.append(_pytorch_entry(select_pytorch_variant()))
    return entries


def get_third_party_source(component_id: str) -> ThirdPartySourceEntry:
    if component_id == "pytorch":
        return _pytorch_entry(select_pytorch_variant())
    for entry in _THIRD_PARTY_ENTRIES:
        if entry.component_id == component_id:
            return entry
    raise KeyError(f"Unknown third-party component: {component_id}")


def _fallback_resolved_path(entry: ThirdPartySourceEntry) -> Path | None:
    """Return a location when the component is installed outside HMET, else None.

    A component counts as present only when every listed module (or executable)
    is importable (or on PATH). The returned path is the package parent directory
    for modules and the containing directory for executables.
    """
    if entry.fallback_modules:
        parents: list[Path] = []
        for name in entry.fallback_modules:
            try:
                spec = importlib.util.find_spec(name)
            except (ImportError, ValueError):
                spec = None
            locations = list(spec.submodule_search_locations or []) if spec else []
            if not locations:
                return None
            parents.append(Path(locations[0]).resolve().parent)
        return parents[0]
    if entry.fallback_executables:
        found: list[Path] = []
        for name in entry.fallback_executables:
            which = shutil.which(name)
            if not which:
                return None
            found.append(Path(which).resolve().parent)
        return found[0]
    return None


def check_third_party_status(
    entry: ThirdPartySourceEntry,
    *,
    linked_root: str | Path | None = None,
    base_root: str | Path | None = None,
) -> ThirdPartySourceStatus:
    """Verify whether all expected check files exist for *entry*."""
    candidates: list[Path] = []
    if linked_root:
        candidates.append(Path(linked_root).expanduser().resolve())
    if base_root:
        candidates.append((Path(base_root).expanduser().resolve() / entry.relative_root).resolve())
    else:
        candidates.append(resolve_third_party_component_root(entry.component_id, entry.relative_root))
        default_cand = (software_root() / entry.relative_root).resolve()
        if default_cand not in candidates:
            candidates.append(default_cand)

    for candidate in candidates:
        missing = tuple(
            rel for rel in entry.check_files if not (candidate / rel).is_file()
        )
        if not missing:
            return ThirdPartySourceStatus(
                component_id=entry.component_id,
                present=True,
                resolved_path=candidate,
                missing_files=(),
            )

    fallback = _fallback_resolved_path(entry)
    if fallback is not None:
        return ThirdPartySourceStatus(
            component_id=entry.component_id,
            present=True,
            resolved_path=fallback,
            missing_files=(),
        )

    primary = candidates[0] if candidates else None
    missing_first = (
        tuple(rel for rel in entry.check_files if not (primary / rel).is_file())
        if primary is not None
        else entry.check_files
    )
    return ThirdPartySourceStatus(
        component_id=entry.component_id,
        present=False,
        resolved_path=primary,
        missing_files=missing_first,
    )


def _matches(rel: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(rel, p) for p in patterns)


def _is_license_or_notice(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1].upper()
    return name.startswith(("LICENSE", "NOTICE", "COPYING", "CHECKPOINTS_NOTICE"))


def _safe_strip_archive_member(raw_name: str, *, strip_top_dir: bool = True) -> str | None:
    """Normalize a zip member name and reject any Zip-Slip traversal."""
    posix = raw_name.replace("\\", "/")
    if not posix or posix.startswith("/") or (len(posix) > 1 and posix[1] == ":"):
        raise ValueError(f"Unsafe archive entry path: {raw_name}")
    parts = [p for p in posix.split("/") if p]
    if any(part == ".." for part in parts):
        raise ValueError(f"Zip-Slip path traversal detected: {raw_name}")
    if not strip_top_dir:
        # Wheels have no wrapping directory; keep every path as archived.
        return "/".join(parts) if parts else None
    # GitHub archive ZIPs wrap all files under "<repo>-<sha>/..."
    if len(parts) <= 1:
        return None
    inner = parts[1:]
    if any(part == ".." for part in inner):
        raise ValueError(f"Zip-Slip path traversal detected: {raw_name}")
    return "/".join(inner)


def _extract_archive_part(
    zip_path: Path,
    part: ThirdPartySourcePart,
    dest_dir: Path,
    cancel_check: Callable[[], bool] | None = None,
) -> int:
    dest_resolved = dest_dir.resolve()
    copied = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            # Reject POSIX symlinks stored in external_attr (mode 0o120000).
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                continue
            rel = _safe_strip_archive_member(info.filename, strip_top_dir=part.strip_top_dir)
            if not rel:
                continue
            top = rel.split("/", 1)[0]
            # Wheel-level "<name>.data/" folders hold scripts/headers, not site-packages.
            if not part.strip_top_dir and "/" in rel and top.endswith(".data"):
                continue
            if "*" not in part.include and not any(
                rel == item or rel.startswith(item.rstrip("/") + "/")
                for item in part.include
            ):
                continue
            if "*" in part.include and top.startswith("."):
                continue
            if part.exclude and not _is_license_or_notice(rel) and _matches(rel, part.exclude):
                continue

            target = (dest_resolved / rel).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError(f"Archive path escapes target directory: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                while True:
                    raise_if_cancelled(cancel_check)
                    block = src.read(64 * 1024)
                    if not block:
                        break
                    dst.write(block)
            copied += 1
    return copied


def apply_cutie_patches(root: Path) -> bool:
    """Apply HMET's documented local memory-reset edits to a Cutie checkout."""
    for rel, anchor, addition in CUTIE_EDITS:
        path = root / rel
        if not path.is_file():
            logger.error("Cutie patch target missing: %s", path)
            return False
        raw = path.read_bytes()
        crlf = b"\r\n" in raw
        text = raw.decode("utf-8").replace("\r\n", "\n")
        if addition is None:
            ins, before = _CORE_BEFORE, True
        else:
            ins, before = addition, False
        if (ins + anchor if before else anchor + ins) in text:
            continue
        if text.count(anchor) < 1:
            logger.error("Cutie patch anchor not found in %s", rel)
            return False
        text = text.replace(anchor, ins + anchor if before else anchor + ins)
        path.write_bytes((text.replace("\n", "\r\n") if crlf else text).encode("utf-8"))
    return True


def _relative_subpath_within_component(part: ThirdPartySourcePart, entry: ThirdPartySourceEntry) -> Path:
    prefix = entry.relative_root.rstrip("/") + "/"
    if part.relative_dest == entry.relative_root:
        return Path(".")
    if part.relative_dest.startswith(prefix):
        return Path(part.relative_dest[len(prefix) :])
    return Path(part.relative_dest)


def download_third_party_source(
    component_id: str,
    dest_base_root: str | Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
    progress_cb: Callable[[DownloadProgress], None] | None = None,
    url_override_map: Mapping[str, str] | None = None,
    timeout_sec: float = 30.0,
    allow_untrusted_localhost: bool = False,
) -> DownloadResult:
    """Download, verify, extract, and patch one pinned GitHub source component."""
    try:
        entry = get_third_party_source(component_id)
    except KeyError as error:
        return DownloadResult(
            ok=False, dest_path=None, reason="unsafe_url", message=str(error)
        )

    base_root = Path(dest_base_root).expanduser().resolve()
    target_dir = (base_root / entry.relative_root).resolve()
    if not probe_directory_writable(target_dir.parent):
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="permission_error",
            message=f"Destination directory is not writable: {target_dir.parent}",
        )
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    staging_parent = Path(
        tempfile.mkdtemp(prefix=f".hmet_stage_{component_id}_", dir=str(target_dir.parent))
    )
    staging_root = staging_parent / "tree"
    staging_root.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None

    try:
        total_downloaded = 0
        for idx, part in enumerate(entry.parts):
            url = (
                dict(url_override_map).get(part.repo, part.archive_url)
                if url_override_map
                else part.archive_url
            )
            zip_path = staging_parent / f"part_{idx}.zip"
            dl = download_file(
                url,
                zip_path,
                expected_size=part.size_bytes or None,
                expected_sha256=part.sha256 or None,
                cancel_check=cancel_check,
                progress_cb=progress_cb,
                timeout_sec=timeout_sec,
                allow_untrusted_localhost=allow_untrusted_localhost,
            )
            total_downloaded += dl.bytes_downloaded
            if not dl.ok:
                return DownloadResult(
                    ok=False,
                    dest_path=None,
                    reason=dl.reason,
                    message=dl.message,
                    bytes_downloaded=total_downloaded,
                )

            if progress_cb is not None:
                progress_cb(
                    DownloadProgress(
                        bytes_downloaded=dl.bytes_downloaded,
                        total_bytes=dl.bytes_downloaded,
                        speed_bps=0.0,
                        phase="extracting",
                    )
                )

            sub_dest = (
                staging_root / _relative_subpath_within_component(part, entry)
            ).resolve()
            sub_dest.mkdir(parents=True, exist_ok=True)
            _extract_archive_part(zip_path, part, sub_dest, cancel_check)

        if component_id == "cutie" and not apply_cutie_patches(staging_root):
            return DownloadResult(
                ok=False,
                dest_path=None,
                reason="hash_mismatch",
                message="Failed to apply required Cutie local inference patches.",
                bytes_downloaded=total_downloaded,
            )

        missing = [rel for rel in entry.check_files if not (staging_root / rel).is_file()]
        if missing:
            return DownloadResult(
                ok=False,
                dest_path=None,
                reason="hash_mismatch",
                message=f"Extracted archive missing required files: {', '.join(missing)}",
                bytes_downloaded=total_downloaded,
            )

        if target_dir.exists():
            backup_dir = staging_parent / "backup"
            replace_with_retry(target_dir, backup_dir, cancel_check=cancel_check)

        try:
            replace_with_retry(staging_root, target_dir, cancel_check=cancel_check)
        except (OSError, DownloadCancelledError):
            if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
                try:
                    replace_with_retry(backup_dir, target_dir)
                except OSError:
                    pass
            raise

        return DownloadResult(
            ok=True,
            dest_path=target_dir,
            reason="ok",
            message=f"Downloaded and installed {entry.name}.",
            bytes_downloaded=total_downloaded,
        )
    except DownloadCancelledError as error:
        return DownloadResult(
            ok=False, dest_path=None, reason="cancelled", message=str(error)
        )
    except ValueError as error:
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason="unsafe_url",
            message=f"Archive safety check failed for {entry.name}: {error}",
        )
    except (OSError, EOFError, zlib.error, zipfile.BadZipFile) as error:
        # The download itself succeeded, so this is not a network problem.
        logger.warning(
            "Installing %s failed: %s: %s", component_id, type(error).__name__, error
        )
        return DownloadResult(
            ok=False,
            dest_path=None,
            reason=local_disk_error_reason(error) or "install_error",
            message=f"Failed extracting {entry.name}: {error}",
        )
    finally:
        shutil.rmtree(staging_parent, ignore_errors=True)
