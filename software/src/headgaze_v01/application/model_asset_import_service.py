"""Local model-asset import catalog, folder scan, and checkpoint verification.

The repository ships source only; model checkpoints are downloaded by the user
(CHECKLIST §6).  This module is the shared core behind the Settings import
page and the future ``scripts/download_models.py`` CLI:

- :func:`load_import_catalog` merges the two asset manifests (AOI/tracker side
  and Sync side) into one importable catalog; third-party source trees and the
  non-portable ``curope`` extension are deliberately not importable.
- :func:`scan_folder` hashes candidate files with a streaming SHA-256 and maps
  them to catalog entries purely by digest, so any folder layout works.
- :func:`verify_file` re-checks one manually picked file (size first, then
  hash); a hash mismatch is never accepted.

Pure stdlib plus :mod:`headgaze_v01.application.asset_paths` — no Qt, so the
GUI layer and a CLI can both drive it.  The manifests stay pure asset
inventories; the official download URLs are maintained here in code.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from headgaze_v01.application.asset_paths import software_root
from headgaze_v01.domain.text import QT_TRANSLATE_NOOP, CoreText

logger = logging.getLogger(__name__)

_HASH_CHUNK_BYTES = 64 * 1024


def asset_key(manifest_name: str, relative_path: str) -> str:
    """Stable link key: ``<manifest name>:<path inside the manifest>``."""
    return f"{manifest_name}:{Path(str(relative_path)).as_posix()}"


# Manifest names double as the link-key prefix; they map 1:1 to the two
# manifest locations under the Software root.
AOI_MANIFEST_NAME = "assets"
SYNC_MANIFEST_NAME = "sync_mapping"
_AOI_MANIFEST_SUBPATH = ("assets", "MODEL_ASSETS_MANIFEST.json")
_SYNC_MANIFEST_SUBPATH = ("materials", "sync_mapping", "MODEL_ASSETS_MANIFEST.json")

# Verified-link keys consumed by the runtime resolvers (M1 wiring).  The
# DINOv2 repository (third_party source) has no import link by design.
ASSET_KEY_DINOV2_CHECKPOINT = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/aoi_mapping_v3/dinov2/dinov2_vitb14_pretrain.pth"
)
ASSET_KEY_SAM2_CHECKPOINT = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt"
)
ASSET_KEY_YOLO_CHECKPOINT = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/aoi_mapping_v3/yolo/yolo26n-seg.pt"
)
ASSET_KEY_BDD100K_YOLO = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt"
)
ASSET_KEY_SUPERPOINT_LIGHTGLUE = asset_key(
    AOI_MANIFEST_NAME,
    "checkpoints/lightglue/torch_hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth",
)
ASSET_KEY_SUPERPOINT_V1 = asset_key(
    AOI_MANIFEST_NAME,
    "checkpoints/lightglue/torch_hub/checkpoints/superpoint_v1.pth",
)
ASSET_KEY_CUTIE_BASE = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/trackers/cutie/cutie-base-mega.pth"
)
ASSET_KEY_CUTIE_SMALL = asset_key(
    AOI_MANIFEST_NAME, "checkpoints/trackers/cutie/cutie-small-mega.pth"
)
ASSET_KEY_XMEM = asset_key(AOI_MANIFEST_NAME, "checkpoints/trackers/xmem/XMem.pth")
ASSET_KEY_MAST3R = asset_key(
    SYNC_MANIFEST_NAME,
    "mast3r/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth",
)
ASSET_KEY_COTRACKER = asset_key(
    SYNC_MANIFEST_NAME, "co-tracker/checkpoints/scaled_offline.pth"
)

# Verified first-party upstream download URLs (never third-party mirrors/rehosts).
_DOWNLOAD_URLS: dict[str, str] = {
    ASSET_KEY_DINOV2_CHECKPOINT: (
        "https://dl.fbaipublicfiles.com/dinov2/dinov2_vitb14/dinov2_vitb14_pretrain.pth"
    ),
    ASSET_KEY_SAM2_CHECKPOINT: (
        "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_tiny.pt"
    ),
    ASSET_KEY_YOLO_CHECKPOINT: (
        "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n-seg.pt"
    ),
    ASSET_KEY_BDD100K_YOLO: (
        "https://huggingface.co/dronefreak/bdd100k-yolo26s/resolve/main/best.pt"
    ),
    ASSET_KEY_SUPERPOINT_LIGHTGLUE: (
        "https://github.com/cvg/LightGlue/releases/download/v0.1_arxiv/superpoint_lightglue.pth"
    ),
    ASSET_KEY_SUPERPOINT_V1: (
        "https://github.com/magicleap/SuperPointPretrainedNetwork/raw/master/superpoint_v1.pth"
    ),
    ASSET_KEY_CUTIE_BASE: (
        "https://github.com/hkchengrex/Cutie/releases/download/v1.0/cutie-base-mega.pth"
    ),
    ASSET_KEY_CUTIE_SMALL: (
        "https://github.com/hkchengrex/Cutie/releases/download/v1.0/cutie-small-mega.pth"
    ),
    ASSET_KEY_XMEM: "",
    ASSET_KEY_MAST3R: (
        "https://download.europe.naverlabs.com/ComputerVision/MASt3R/"
        "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth"
    ),
    ASSET_KEY_COTRACKER: (
        "https://huggingface.co/facebook/cotracker3/resolve/main/scaled_offline.pth"
    ),
}

_UPSTREAM_REPOS: dict[str, str] = {
    ASSET_KEY_DINOV2_CHECKPOINT: "https://github.com/facebookresearch/dinov2",
    ASSET_KEY_SAM2_CHECKPOINT: "https://github.com/facebookresearch/sam2",
    ASSET_KEY_YOLO_CHECKPOINT: "https://github.com/ultralytics/ultralytics",
    ASSET_KEY_BDD100K_YOLO: "https://huggingface.co/dronefreak/bdd100k-yolo26s",
    ASSET_KEY_SUPERPOINT_LIGHTGLUE: "https://github.com/cvg/LightGlue",
    ASSET_KEY_SUPERPOINT_V1: "https://github.com/magicleap/SuperPointPretrainedNetwork",
    ASSET_KEY_CUTIE_BASE: "https://github.com/hkchengrex/Cutie",
    ASSET_KEY_CUTIE_SMALL: "https://github.com/hkchengrex/Cutie",
    ASSET_KEY_XMEM: "https://github.com/hkchengrex/XMem",
    ASSET_KEY_MAST3R: "https://github.com/naver/mast3r",
    ASSET_KEY_COTRACKER: "https://github.com/facebookresearch/co-tracker",
}

_GH = "https://github.com/"
_LABEL_LICENSE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "License text"))
_LABEL_ADDITIONAL = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Additional terms"))
_LABEL_MODEL_PAGE = CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Model page and terms"))

# Upstream licence pages at pinned revisions (every downloadable entry has https links).
_LICENSE_LINKS: dict[str, tuple[tuple[str, str], ...]] = {
    ASSET_KEY_DINOV2_CHECKPOINT: (
        (_LABEL_LICENSE, _GH + "facebookresearch/dinov2/blob/7764ea0f912e53c92e82eb78a2a1631e92725fc8/LICENSE"),
    ),
    ASSET_KEY_SAM2_CHECKPOINT: (
        (_LABEL_LICENSE, _GH + "facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE"),
    ),
    ASSET_KEY_YOLO_CHECKPOINT: (
        (_LABEL_LICENSE, _GH + "ultralytics/ultralytics/blob/0056e6ce142bac683f712284d6ab135b34193f03/LICENSE"),
    ),
    ASSET_KEY_BDD100K_YOLO: (
        (_LABEL_MODEL_PAGE, "https://huggingface.co/dronefreak/bdd100k-yolo26s"),
    ),
    ASSET_KEY_SUPERPOINT_LIGHTGLUE: (
        (_LABEL_LICENSE, _GH + "cvg/LightGlue/blob/eb42fee2d71449efb0aa5c10549752b5d75384d8/LICENSE"),
    ),
    ASSET_KEY_SUPERPOINT_V1: (
        (_LABEL_LICENSE, _GH + "magicleap/SuperPointPretrainedNetwork/blob/master/LICENSE"),
    ),
    ASSET_KEY_CUTIE_BASE: (
        (_LABEL_LICENSE, _GH + "hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
    ),
    ASSET_KEY_CUTIE_SMALL: (
        (_LABEL_LICENSE, _GH + "hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
    ),
    ASSET_KEY_MAST3R: (
        (_LABEL_LICENSE, _GH + "naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/LICENSE"),
        (_LABEL_ADDITIONAL, _GH + "naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/CHECKPOINTS_NOTICE"),
    ),
    ASSET_KEY_COTRACKER: (
        (_LABEL_LICENSE, _GH + "facebookresearch/co-tracker/blob/82e02e8029753ad4ef13cf06be7f4fc5facdda4d/LICENSE.md"),
    ),
}

_LICENSES: dict[str, str] = {
    ASSET_KEY_DINOV2_CHECKPOINT: "Apache-2.0",
    ASSET_KEY_SAM2_CHECKPOINT: "Apache-2.0",
    ASSET_KEY_YOLO_CHECKPOINT: "AGPL-3.0",
    ASSET_KEY_BDD100K_YOLO: "AGPL-3.0 / BDD100K (Non-commercial)",
    ASSET_KEY_SUPERPOINT_LIGHTGLUE: "Apache-2.0",
    ASSET_KEY_SUPERPOINT_V1: "Magic Leap non-commercial, no redistribution",
    ASSET_KEY_CUTIE_BASE: "MIT",
    ASSET_KEY_CUTIE_SMALL: "MIT",
    ASSET_KEY_XMEM: "Pending confirmation",
    ASSET_KEY_MAST3R: "CC BY-NC-SA 4.0",
    ASSET_KEY_COTRACKER: "CC BY-NC 4.0",
}

_NOTES: dict[str, str] = {
    ASSET_KEY_YOLO_CHECKPOINT: (
        "Ultralytics YOLO26n-seg instance segmentation weights; "
        "AGPL-3.0 source-sharing obligations apply."
    ),
    ASSET_KEY_BDD100K_YOLO: (
        "BDD100K 10-class driving detection model (research, educational & "
        "non-profit use only)."
    ),
    ASSET_KEY_SUPERPOINT_V1: (
        "Non-commercial and no redistribution; must be downloaded by the user "
        "from the Magic Leap repository."
    ),
    ASSET_KEY_XMEM: (
        "Registered but not runnable: the XMem Python inference source is not "
        "present in this repository."
    ),
}

# Compliance & consent policies keyed by asset_key:
# (commercial_use_allowed, redistribution_allowed, require_explicit_consent, downloadable, optional, license_summary)
_COMPLIANCE_POLICIES: dict[str, tuple[bool, bool, bool, bool, bool, str]] = {
    ASSET_KEY_DINOV2_CHECKPOINT: (
        True,
        True,
        False,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license and copyright notices.")),
    ),
    ASSET_KEY_SAM2_CHECKPOINT: (
        True,
        True,
        False,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license and copyright notices.")),
    ),
    ASSET_KEY_YOLO_CHECKPOINT: (
        True,
        True,
        True,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under AGPL-3.0. The license does not forbid commercial use but carries source-sharing obligations. Ultralytics requires an Enterprise License if the whole project is not open-sourced.")),
    ),
    ASSET_KEY_BDD100K_YOLO: (
        False,
        True,
        True,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Fine-tuned and published by a third party; not official BDD100K weights. The model is licensed under AGPL-3.0; the training data is limited to research, educational and non-profit use.")),
    ),
    ASSET_KEY_SUPERPOINT_LIGHTGLUE: (
        True,
        True,
        False,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license notice.")),
    ),
    ASSET_KEY_SUPERPOINT_V1: (
        False,
        False,
        True,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "For your own non-commercial internal research only; no transfer or redistribution. Downloading means you accept the license.")),
    ),
    ASSET_KEY_CUTIE_BASE: (
        True,
        True,
        False,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under MIT; retain copyright and permission notices.")),
    ),
    ASSET_KEY_CUTIE_SMALL: (
        True,
        True,
        False,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under MIT; retain copyright and permission notices.")),
    ),
    ASSET_KEY_XMEM: (
        False,
        False,
        True,
        False,
        True,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Optional placeholder only: XMem inference source is absent and license status is pending confirmation.")),
    ),
    ASSET_KEY_MAST3R: (
        False,
        True,
        True,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Non-commercial use only, with attribution; share adaptations under the same license. The weights also carry additional terms from several training datasets.")),
    ),
    ASSET_KEY_COTRACKER: (
        False,
        True,
        True,
        True,
        False,
        CoreText(QT_TRANSLATE_NOOP("HeadGazeCore", "Non-commercial use only, with attribution.")),
    ),
}

_BDD100K_YOLO_SPEC = {
    "asset_key": ASSET_KEY_BDD100K_YOLO,
    "manifest_name": AOI_MANIFEST_NAME,
    "relative_path": "checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
    "component": "BDD100K YOLO26s Detection",
    "size_bytes": 20340357,
    "sha256": "47a879aff374b22093da1744812f15b8b586e3b15b7a9b52a099f4c7d1e43ac0",
    "default_root": "assets",
}


@dataclass(frozen=True)
class ModelAssetEntry:
    """One importable checkpoint merged from a manifest plus the code-side table."""

    asset_key: str
    manifest_name: str
    relative_path: str
    component: str
    size_bytes: int
    sha256: str
    license: str
    download_url: str
    note: str = ""
    # Manifest-internal root the relative path resolves against when no user
    # link exists ("assets" or "materials/sync_mapping" below software_root()).
    default_root: str = ""
    upstream_repo_url: str = ""
    commercial_use_allowed: bool = False
    redistribution_allowed: bool = True
    require_explicit_consent: bool = True
    license_summary: str = ""
    downloadable: bool = True
    optional: bool = False
    # (label, https URL) pairs for the upstream licence pages.
    license_links: tuple[tuple[str, str], ...] = ()

    @property
    def default_path(self) -> Path:
        return (software_root() / self.default_root / self.relative_path).resolve()


@dataclass(frozen=True)
class AssetVerifyStatus:
    """Result of one manual file verification (size first, then hash)."""

    asset_key: str
    ok: bool
    reason: str  # "ok" | "missing" | "size_mismatch" | "hash_mismatch"
    expected_size: int = 0
    actual_size: int | None = None
    expected_sha256: str = ""
    actual_sha256: str | None = None


@dataclass(frozen=True)
class ScanReport:
    """Outcome of one import-folder scan keyed by stable asset keys."""

    matched: dict[str, str] = field(default_factory=dict)
    # Same digest found in more files: the first path wins and every copy
    # (including the winner) is listed here for the UI.
    duplicates: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unmatched_entries: tuple[str, ...] = ()
    scanned_file_count: int = 0
    skipped_file_count: int = 0


def _build_entry(
    *,
    key: str,
    manifest_name: str,
    relative_path: str,
    component: str,
    size_bytes: int,
    sha256: str,
    default_root: str,
) -> ModelAssetEntry:
    commercial_ok, redist_ok, consent_req, downloadable, optional, summary = (
        _COMPLIANCE_POLICIES.get(
            key,
            (False, True, True, bool(_DOWNLOAD_URLS.get(key, "")), False, ""),
        )
    )
    return ModelAssetEntry(
        asset_key=key,
        manifest_name=manifest_name,
        relative_path=relative_path,
        component=component,
        size_bytes=size_bytes,
        sha256=sha256,
        license=_LICENSES.get(key, "Unknown"),
        download_url=_DOWNLOAD_URLS.get(key, ""),
        note=_NOTES.get(key, ""),
        default_root=default_root,
        upstream_repo_url=_UPSTREAM_REPOS.get(key, ""),
        commercial_use_allowed=commercial_ok,
        redistribution_allowed=redist_ok,
        require_explicit_consent=consent_req,
        license_summary=summary,
        downloadable=downloadable,
        optional=optional,
        license_links=_LICENSE_LINKS.get(key, ()),
    )


def load_import_catalog() -> list[ModelAssetEntry]:
    """Merge both manifests into the importable checkpoint catalog.

    A missing or unreadable manifest is logged and skipped: the import page
    must stay renderable on machines without provisioned assets.
    """
    root = software_root()
    entries: list[ModelAssetEntry] = []
    entries.extend(
        _load_aoi_manifest(root.joinpath(*_AOI_MANIFEST_SUBPATH))
    )
    entries.extend(
        _load_sync_manifest(root.joinpath(*_SYNC_MANIFEST_SUBPATH))
    )
    seen = {entry.asset_key for entry in entries}
    if ASSET_KEY_BDD100K_YOLO not in seen:
        entries.append(
            _build_entry(
                key=str(_BDD100K_YOLO_SPEC["asset_key"]),
                manifest_name=str(_BDD100K_YOLO_SPEC["manifest_name"]),
                relative_path=str(_BDD100K_YOLO_SPEC["relative_path"]),
                component=str(_BDD100K_YOLO_SPEC["component"]),
                size_bytes=int(_BDD100K_YOLO_SPEC["size_bytes"]),
                sha256=str(_BDD100K_YOLO_SPEC["sha256"]),
                default_root=str(_BDD100K_YOLO_SPEC["default_root"]),
            )
        )
    return entries


def _load_aoi_manifest(path: Path) -> list[ModelAssetEntry]:
    payload = _read_manifest(path)
    if payload is None:
        return []
    entries: list[ModelAssetEntry] = []
    for item in payload.get("checkpoints") or []:
        relative_path = str(item.get("path", "")).strip()
        if not relative_path:
            continue
        key = asset_key(AOI_MANIFEST_NAME, relative_path)
        entries.append(
            _build_entry(
                key=key,
                manifest_name=AOI_MANIFEST_NAME,
                relative_path=relative_path,
                component=str(item.get("component", "") or relative_path),
                size_bytes=int(item.get("size_bytes", 0) or 0),
                sha256=str(item.get("sha256", "") or "").strip().lower(),
                default_root="assets",
            )
        )
    return entries


def _load_sync_manifest(path: Path) -> list[ModelAssetEntry]:
    payload = _read_manifest(path)
    if payload is None:
        return []
    entries: list[ModelAssetEntry] = []
    components = payload.get("components") or {}
    for component_id, component in components.items():
        checkpoint = component.get("checkpoint") or {}
        relative_path = str(checkpoint.get("path", "")).strip()
        if not relative_path:
            continue
        key = asset_key(SYNC_MANIFEST_NAME, relative_path)
        entries.append(
            _build_entry(
                key=key,
                manifest_name=SYNC_MANIFEST_NAME,
                relative_path=relative_path,
                component=str(component_id),
                size_bytes=int(checkpoint.get("size_bytes", 0) or 0),
                sha256=str(checkpoint.get("sha256", "") or "").strip().lower(),
                default_root="materials/sync_mapping",
            )
        )
    return entries


def _read_manifest(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("Model asset manifest is missing: %s", path)
        return None
    except (OSError, ValueError) as error:
        logger.warning("Model asset manifest is unreadable (%s): %s", path, error)
        return None
    if not isinstance(payload, dict):
        logger.warning("Model asset manifest is not an object: %s", path)
        return None
    return payload


def scan_folder(
    folder: str | Path,
    entries: Iterable[ModelAssetEntry],
    progress: Callable[[int, str], None] | None = None,
) -> ScanReport:
    """Map files in *folder* to catalog entries by size index and SHA-256.

    Only files whose byte size equals some catalog size are hashed at all —
    with the shipped catalog this subsumes the plan's "reject >4GB and <1MB"
    guard while never hashing an arbitrary folder file twice.  The digest is
    streamed in 64 KiB chunks so the 2.75 GB MASt3R checkpoint never sits in
    memory.
    """
    catalog: dict[str, ModelAssetEntry] = {}
    size_index: dict[int, list[str]] = {}
    for entry in entries:
        if entry.asset_key in catalog:
            continue
        catalog[entry.asset_key] = entry
        size_index.setdefault(int(entry.size_bytes), []).append(entry.asset_key)

    matched: dict[str, str] = {}
    duplicates: dict[str, tuple[str, ...]] = {}
    scanned_file_count = 0
    skipped_file_count = 0
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        return ScanReport(
            matched={},
            duplicates={},
            unmatched_entries=tuple(sorted(catalog)),
            scanned_file_count=0,
            skipped_file_count=0,
        )

    for path in _iter_candidate_files(root):
        size = path.stat().st_size
        candidate_keys = size_index.get(size)
        if not candidate_keys:
            # Size can never match: skipped without hashing.
            skipped_file_count += 1
            continue
        digest = _sha256_of(path)
        if digest is None:
            skipped_file_count += 1
            continue
        scanned_file_count += 1
        if progress is not None:
            progress(scanned_file_count, path.name)
        for asset_id in candidate_keys:
            if digest != catalog[asset_id].sha256:
                continue
            if asset_id not in matched:
                matched[asset_id] = str(path)
            else:
                # Same digest in more files: keep the first, list the rest.
                duplicates.setdefault(asset_id, (matched[asset_id],))
                duplicates[asset_id] += (str(path),)

    return ScanReport(
        matched=matched,
        duplicates=duplicates,
        unmatched_entries=tuple(sorted(key for key in catalog if key not in matched)),
        scanned_file_count=scanned_file_count,
        skipped_file_count=skipped_file_count,
    )


def _iter_candidate_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        # Deterministic order: sorted directories and files.
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if not path.is_file():
                continue
            yield path


def _sha256_of(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as error:
        logger.warning("Could not hash %s: %s", path, error)
        return None
    return digest.hexdigest()


def verify_file(entry: ModelAssetEntry, path: str | Path) -> AssetVerifyStatus:
    """Verify one manually picked file: size gate first, then full hash.

    A size or hash mismatch is reported and never accepted — a wrong-weight
    file must not silently enter a source-pinned lineage.
    """
    key = entry.asset_key
    candidate = Path(path).expanduser().resolve()
    if not candidate.is_file():
        return AssetVerifyStatus(
            asset_key=key, ok=False, reason="missing", expected_size=entry.size_bytes
        )
    actual_size = candidate.stat().st_size
    if actual_size != entry.size_bytes:
        return AssetVerifyStatus(
            asset_key=key,
            ok=False,
            reason="size_mismatch",
            expected_size=entry.size_bytes,
            actual_size=actual_size,
            expected_sha256=entry.sha256,
        )
    actual_sha256 = _sha256_of(candidate) or ""
    if actual_sha256 != entry.sha256:
        return AssetVerifyStatus(
            asset_key=key,
            ok=False,
            reason="hash_mismatch",
            expected_size=entry.size_bytes,
            actual_size=actual_size,
            expected_sha256=entry.sha256,
            actual_sha256=actual_sha256,
        )
    return AssetVerifyStatus(
        asset_key=key,
        ok=True,
        reason="ok",
        expected_size=entry.size_bytes,
        actual_size=actual_size,
        expected_sha256=entry.sha256,
        actual_sha256=actual_sha256,
    )


def verified_link_paths(links: Mapping[str, Any]) -> dict[str, str]:
    """Project persisted ``model_import.links`` to ``asset_key -> path``.

    Only ``sha256_verified=True`` entries feed the runtime resolvers; an empty
    or malformed payload simply yields no overrides (old preference files).
    """
    overrides: dict[str, str] = {}
    for key, record in dict(links or {}).items():
        if not isinstance(record, Mapping):
            continue
        verified = bool(record.get("sha256_verified", False))
        path = str(record.get("path", "") or "").strip()
        if verified and path:
            overrides[str(key)] = path
    return overrides


def link_record(path: str | Path, *, verified: bool, linked_at_utc: str) -> dict[str, Any]:
    """Build one persisted link record (settings schema §7)."""
    return {
        "path": str(Path(path).expanduser().resolve()),
        "sha256_verified": bool(verified),
        "linked_at_utc": str(linked_at_utc),
    }
