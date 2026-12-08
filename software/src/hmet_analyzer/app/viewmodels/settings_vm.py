"""View-model for the QML Settings page (Q5.15, T3 FormPage + left section nav)."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import math
import threading
import uuid
from time import monotonic as _monotonic
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import PySide6
from PySide6.QtCore import Property, QObject, Qt, QTimer, QUrl, Signal, Slot, qVersion
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.controllers.download_queue_controller import DownloadQueueItem
from hmet_analyzer.app.i18n.language import normalize_language
from hmet_analyzer.app.qml import motion_preference
from hmet_analyzer.app.viewmodels import _download_catalogue as catalogue
from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.app.widgets.gps_map_tiles import managed_basemap_directory
from hmet_analyzer.application.services import basemap_library
from hmet_analyzer.app.viewmodels._guide_context import guide_context
from hmet_analyzer.app.viewmodels._onboarding import onboarding_switch
from hmet_analyzer.app.viewmodels.guide.setup import SETUP_SETTINGS_KEY, SETUP_WELCOME_KEY
from hmet_analyzer.version import APP_RELEASE_DATE, APP_VERSION, app_version_display
from hmet_analyzer.application.core_text import translate_core
from hmet_analyzer.infrastructure.logging import default_log_dir
from hmet_analyzer.application.dto.app_preferences import (
    AOI_DEFAULT_COVERAGE_MODE,
    AOI_DEFAULT_MATCHED_MARGIN_MINIMUM,
    AOI_DEFAULT_MATCHED_SCORE_MINIMUM,
    AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME,
    DEFAULT_EXTERNAL_VIDEO_LABEL,
    DEFAULT_EXTERNAL_VIDEO_NAMES,
    SYNC_DEFAULT_MAPPING_MODE,
    SYNC_DEFAULT_MAPPING_PHASE,
    SYNC_DEFAULT_OUTPUT_PROFILE,
    SYNC_DEFAULT_RANSAC_THRESHOLD_NORM,
    SYNC_DEFAULT_MAST3R_INPUT_SIZE,
    SYNC_DEFAULT_MAST3R_PRECISION,
    SYNC_MAST3R_INPUT_SIZES,
    SYNC_MAST3R_PRECISIONS,
    DEFAULT_LLM_CTX_TOKENS,
    LLM_CTX_TOKEN_CHOICES,
)
from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

_ALLOWED_REPO_DOCS = frozenset({"THIRD_PARTY_NOTICES.md", "CITATION.cff", "LICENSE"})
_FEEDBACK_SURVEY_URL = "https://v.wjx.cn/vm/wUtj3eo.aspx#"
_ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"

_DEFAULT_MODEL_CHECKPOINTS: tuple[dict[str, Any], ...] = (
    {
        "asset_key": "assets:checkpoints/aoi_mapping_v3/dinov2/dinov2_vitb14_pretrain.pth",
        "component": "AOI Mapping V3 DINOv2 ViT-B/14",
        "relative_path": "checkpoints/aoi_mapping_v3/dinov2/dinov2_vitb14_pretrain.pth",
        "size_bytes": 346378731,
        "size_mb": "330.3 MB",
        "sha256": "0b8b82f85de91b424aded121c7e1dcc2b7bc6d0adeea651bf73a13307fad8c73",
        "sha256_short": "0b8b82f85de9…",
        "license": "Apache-2.0",
        "download_url": "https://dl.fbaipublicfiles.com/dinov2/dinov2_vitb14/dinov2_vitb14_pretrain.pth",
        "upstream_repo_url": "https://github.com/facebookresearch/dinov2",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license and copyright notices."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/dinov2/blob/7764ea0f912e53c92e82eb78a2a1631e92725fc8/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Visual feature extraction for AOI V3 localization & similarity scoring."),
    },
    {
        "asset_key": "assets:checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt",
        "component": "AOI Mapping V3 SAM2.1 Hiera Tiny",
        "relative_path": "checkpoints/aoi_mapping_v3/sam2/sam2.1_hiera_tiny.pt",
        "size_bytes": 156008466,
        "size_mb": "148.8 MB",
        "sha256": "7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69",
        "sha256_short": "7402e0d864fa…",
        "license": "Apache-2.0",
        "download_url": "https://dl.fbaipublicfiles.com/segment_anything_2/092824/sam2.1_hiera_tiny.pt",
        "upstream_repo_url": "https://github.com/facebookresearch/sam2",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license and copyright notices."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Interactive Frame & Photo AOI segmentation."),
    },
    {
        "asset_key": "assets:checkpoints/aoi_mapping_v3/yolo/yolo26n-seg.pt",
        "component": "AOI Mapping V3 YOLO26n-seg",
        "relative_path": "checkpoints/aoi_mapping_v3/yolo/yolo26n-seg.pt",
        "size_bytes": 6719965,
        "size_mb": "6.4 MB",
        "sha256": "361fbfabab285c3237700b6bb91d7ecfa602cd945fffda8dbe1242829b71e73f",
        "sha256_short": "361fbfabab28…",
        "license": "AGPL-3.0",
        "download_url": "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n-seg.pt",
        "upstream_repo_url": "https://github.com/ultralytics/ultralytics",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under AGPL-3.0. The license does not forbid commercial use but carries source-sharing obligations. Ultralytics requires an Enterprise License if the whole project is not open-sourced."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/ultralytics/ultralytics/blob/0056e6ce142bac683f712284d6ab135b34193f03/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Instance segmentation model for AOI Mapping V3."),
    },
    {
        "asset_key": "assets:checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
        "component": "BDD100K YOLO26s Detection",
        "relative_path": "checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
        "default_root": "assets",
        "size_bytes": 20340357,
        "size_mb": "19.4 MB",
        "sha256": "47a879aff374b22093da1744812f15b8b586e3b15b7a9b52a099f4c7d1e43ac0",
        "sha256_short": "47a879aff374…",
        "license": "AGPL-3.0 / BDD100K (Non-commercial)",
        "download_url": "https://huggingface.co/dronefreak/bdd100k-yolo26s/resolve/main/best.pt",
        "upstream_repo_url": "https://huggingface.co/dronefreak/bdd100k-yolo26s",
        "commercial_use_allowed": False,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Fine-tuned and published by a third party; not official BDD100K weights. The model is licensed under AGPL-3.0; the training data is limited to research, educational and non-profit use."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "Model page and terms"), "https://huggingface.co/dronefreak/bdd100k-yolo26s"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Semantic driving AOI detection (10 classes)."),
    },
    {
        "asset_key": "assets:checkpoints/lightglue/torch_hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth",
        "component": "LightGlue SuperPoint matcher",
        "relative_path": "checkpoints/lightglue/torch_hub/checkpoints/superpoint_lightglue_v0-1_arxiv.pth",
        "size_bytes": 47500279,
        "size_mb": "45.3 MB",
        "sha256": "6ff7040d0a497fc6639337946d7538dae07428c18f77a067a0b5a960e7cc551a",
        "sha256_short": "6ff7040d0a49…",
        "license": "Apache-2.0",
        "download_url": "https://github.com/cvg/LightGlue/releases/download/v0.1_arxiv/superpoint_lightglue.pth",
        "upstream_repo_url": "https://github.com/cvg/LightGlue",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; retain upstream license notice."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/cvg/LightGlue/blob/eb42fee2d71449efb0aa5c10549752b5d75384d8/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Local keypoint correspondence matcher."),
    },
    {
        "asset_key": "assets:checkpoints/lightglue/torch_hub/checkpoints/superpoint_v1.pth",
        "component": "LightGlue SuperPoint extractor",
        "relative_path": "checkpoints/lightglue/torch_hub/checkpoints/superpoint_v1.pth",
        "size_bytes": 5206086,
        "size_mb": "5.0 MB",
        "sha256": "52b6708629640ca883673b5d5c097c4ddad37d8048b33f09c8ca0d69db12c40e",
        "sha256_short": "52b670862964…",
        "license": "Magic Leap non-commercial, no redistribution",
        "download_url": "https://github.com/magicleap/SuperPointPretrainedNetwork/raw/master/superpoint_v1.pth",
        "upstream_repo_url": "https://github.com/magicleap/SuperPointPretrainedNetwork",
        "commercial_use_allowed": False,
        "redistribution_allowed": False,
        "require_explicit_consent": True,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "For your own non-commercial internal research only; no transfer or redistribution. Downloading means you accept the license."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/magicleap/SuperPointPretrainedNetwork/blob/master/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Non-commercial; no redistribution."),
    },
    {
        "asset_key": "assets:checkpoints/trackers/cutie/cutie-base-mega.pth",
        "component": "Cutie base tracker",
        "relative_path": "checkpoints/trackers/cutie/cutie-base-mega.pth",
        "size_bytes": 140443788,
        "size_mb": "133.9 MB",
        "sha256": "9c05402ee36d3a356fb72715d263ba7e1ea06ad3bada48c1306491792da43023",
        "sha256_short": "9c05402ee36d…",
        "license": "MIT",
        "download_url": "https://github.com/hkchengrex/Cutie/releases/download/v1.0/cutie-base-mega.pth",
        "upstream_repo_url": "https://github.com/hkchengrex/Cutie",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under MIT; retain copyright and permission notices."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Dense video object segmentation & tracking."),
    },
    {
        "asset_key": "assets:checkpoints/trackers/cutie/cutie-small-mega.pth",
        "component": "Cutie small tracker",
        "relative_path": "checkpoints/trackers/cutie/cutie-small-mega.pth",
        "size_bytes": 115170909,
        "size_mb": "109.8 MB",
        "sha256": "f8b52a9c68e7d84f26d52eb771613ad36f7c6ac46a193e093e12ca39f27dd48f",
        "sha256_short": "f8b52a9c68e7…",
        "license": "MIT",
        "download_url": "https://github.com/hkchengrex/Cutie/releases/download/v1.0/cutie-small-mega.pth",
        "upstream_repo_url": "https://github.com/hkchengrex/Cutie",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under MIT; retain copyright and permission notices."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Lightweight Cutie tracker variant."),
    },
    {
        "asset_key": "assets:checkpoints/trackers/xmem/XMem.pth",
        "component": "XMem tracker checkpoint",
        "relative_path": "checkpoints/trackers/xmem/XMem.pth",
        "size_bytes": 249026057,
        "size_mb": "237.5 MB",
        "sha256": "27776291d2f0639b4e6b372a67651579b51180aa4d8f8f89bbff2dcc09ebf6f9",
        "sha256_short": "27776291d2f0…",
        "license": "Pending confirmation",
        "download_url": "",
        "upstream_repo_url": "https://github.com/hkchengrex/XMem",
        "commercial_use_allowed": False,
        "redistribution_allowed": False,
        "require_explicit_consent": True,
        "downloadable": False,
        "optional": True,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Optional placeholder only: XMem inference source is absent and license status is pending confirmation."),
        "license_links": (),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Registered checkpoint (inference source optional)."),
    },
    {
        "asset_key": "sync_mapping:mast3r/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth",
        "component": "MASt3R ViT-Large (Video Sync)",
        "relative_path": "mast3r/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth",
        "size_bytes": 2754910614,
        "size_mb": "2627.3 MB",
        "sha256": "e28f91b488554653e2b46ddae9c78c1143e0bcb2e27d3e26cdb0b717f1568eb2",
        "sha256_short": "e28f91b48855…",
        "license": "CC BY-NC-SA 4.0",
        "download_url": "https://download.europe.naverlabs.com/ComputerVision/MASt3R/MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth",
        "upstream_repo_url": "https://github.com/naver/mast3r",
        "commercial_use_allowed": False,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Non-commercial use only, with attribution; share adaptations under the same license. The weights also carry additional terms from several training datasets."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "Additional terms"), "https://github.com/naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/CHECKPOINTS_NOTICE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Cross-camera 3D matching & gaze projection."),
    },
    {
        "asset_key": "sync_mapping:co-tracker/checkpoints/scaled_offline.pth",
        "component": "CoTracker3 (Video Sync)",
        "relative_path": "co-tracker/checkpoints/scaled_offline.pth",
        "size_bytes": 101890938,
        "size_mb": "97.2 MB",
        "sha256": "2670d4562ed69326dda775a26e54883925cd11b6fc9b24cb7aa9f8078bce7834",
        "sha256_short": "2670d4562ed6…",
        "license": "CC BY-NC 4.0",
        "download_url": "https://huggingface.co/facebook/cotracker3/resolve/main/scaled_offline.pth",
        "upstream_repo_url": "https://github.com/facebookresearch/co-tracker",
        "commercial_use_allowed": False,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "downloadable": True,
        "optional": False,
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Non-commercial use only, with attribution."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/co-tracker/blob/82e02e8029753ad4ef13cf06be7f4fc5facdda4d/LICENSE.md"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Dense point tracking for optical-flow gaze transfer."),
    },
)

_DEFAULT_THIRD_PARTY_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "component_id": "sam2",
        "name": "SAM 2 (Meta)",
        "revision": "2b90b9f5ceec907a1c18123530e92e794ad901a4",
        "relative_root": "assets/third_party/sam2",
        "license": "Apache-2.0 / BSD-3-Clause",
        "download_url": "https://github.com/facebookresearch/sam2/archive/2b90b9f5ceec907a1c18123530e92e794ad901a4.zip",
        "upstream_repo_url": "https://github.com/facebookresearch/sam2",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "SAM 2 source is licensed under Apache-2.0 (bundled cctorch under BSD-3-Clause); upstream LICENSE files are preserved."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "cctorch license"), "https://github.com/facebookresearch/sam2/blob/2b90b9f5ceec907a1c18123530e92e794ad901a4/LICENSE_cctorch"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Interactive Frame & Photo AOI segmentation package."),
    },
    {
        "component_id": "dinov2",
        "name": "DINOv2 (Meta)",
        "revision": "7764ea0f912e53c92e82eb78a2a1631e92725fc8",
        "relative_root": "assets/third_party/dinov2/facebookresearch_dinov2_main",
        "license": "Apache-2.0 (source)",
        "download_url": "https://github.com/facebookresearch/dinov2/archive/7764ea0f912e53c92e82eb78a2a1631e92725fc8.zip",
        "upstream_repo_url": "https://github.com/facebookresearch/dinov2",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Both the DINOv2 repository code and its pretrained weights are licensed under Apache-2.0; upstream license and copyright notices are preserved."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/dinov2/blob/7764ea0f912e53c92e82eb78a2a1631e92725fc8/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Local torch.hub backbone source for AOI Mapping V3."),
    },
    {
        "component_id": "lightglue",
        "name": "LightGlue (CVG)",
        "revision": "eb42fee2d71449efb0aa5c10549752b5d75384d8",
        "relative_root": "assets/third_party/lightglue",
        "license": "Apache-2.0",
        "download_url": "https://github.com/cvg/LightGlue/archive/eb42fee2d71449efb0aa5c10549752b5d75384d8.zip",
        "upstream_repo_url": "https://github.com/cvg/LightGlue",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under Apache-2.0; upstream LICENSE file is preserved."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/cvg/LightGlue/blob/eb42fee2d71449efb0aa5c10549752b5d75384d8/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Keypoint correspondence source module for AOI matching."),
    },
    {
        "component_id": "cutie",
        "name": "Cutie (hkchengrex)",
        "revision": "ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a",
        "relative_root": "assets/third_party/cutie/repo",
        "license": "MIT",
        "download_url": "https://github.com/hkchengrex/Cutie/archive/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a.zip",
        "upstream_repo_url": "https://github.com/hkchengrex/Cutie",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": False,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under MIT; upstream LICENSE is preserved and HMET's memory-reset inference patches are applied automatically."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/hkchengrex/Cutie/blob/ec5cdd4cf16f75c73ad785a2f96fb97dbad4125a/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Dense video object segmentation & tracking source."),
    },
    {
        "component_id": "mast3r",
        "name": "MASt3R + DUSt3R + CroCo (NAVER)",
        "revision": "f5209afc300cec36239a7ac992263f36847bbba0",
        "relative_root": "materials/sync_mapping/mast3r",
        "license": "CC BY-NC-SA 4.0",
        "download_url": "https://github.com/naver/mast3r/archive/f5209afc300cec36239a7ac992263f36847bbba0.zip",
        "upstream_repo_url": "https://github.com/naver/mast3r",
        "commercial_use_allowed": False,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "MASt3R, DUSt3R, and CroCo are licensed under CC BY-NC-SA 4.0 (non-commercial use only, attribution & share-alike required; LICENSE/NOTICE files preserved)."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/naver/mast3r/blob/f5209afc300cec36239a7ac992263f36847bbba0/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "DUSt3R license"), "https://github.com/naver/dust3r/blob/3cc8c88c413bb9e34c41db0e0eef99c2ee010b12/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "CroCo license"), "https://github.com/naver/croco/blob/d7de0705845239092414480bd829228723bf20de/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "3D multi-view geometry source required for Video Sync MASt3R modes."),
    },
    {
        "component_id": "co-tracker",
        "name": "CoTracker3 (Meta)",
        "revision": "82e02e8029753ad4ef13cf06be7f4fc5facdda4d",
        "relative_root": "materials/sync_mapping/co-tracker",
        "license": "CC BY-NC 4.0",
        "download_url": "https://github.com/facebookresearch/co-tracker/archive/82e02e8029753ad4ef13cf06be7f4fc5facdda4d.zip",
        "upstream_repo_url": "https://github.com/facebookresearch/co-tracker",
        "commercial_use_allowed": False,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "CoTracker3 is licensed under CC BY-NC 4.0 (non-commercial use only, attribution required; LICENSE.md preserved)."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/facebookresearch/co-tracker/blob/82e02e8029753ad4ef13cf06be7f4fc5facdda4d/LICENSE.md"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Point tracking source for optical-flow gaze transfer."),
    },
    {
        "component_id": "ultralytics",
        "name": "Ultralytics YOLO",
        "revision": "0056e6ce142bac683f712284d6ab135b34193f03",
        "relative_root": "assets/third_party/ultralytics",
        "license": "AGPL-3.0",
        "download_url": "https://github.com/ultralytics/ultralytics/archive/0056e6ce142bac683f712284d6ab135b34193f03.zip",
        "upstream_repo_url": "https://github.com/ultralytics/ultralytics",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "delivery": "source_archive",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "Licensed under AGPL-3.0. The license does not forbid commercial use but carries source-sharing obligations. Ultralytics requires an Enterprise License if the whole project is not open-sourced."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://github.com/ultralytics/ultralytics/blob/0056e6ce142bac683f712284d6ab135b34193f03/LICENSE"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Runtime for YOLO instance segmentation in Frame & Photo AOI."),
    },
    {
        "component_id": "ffmpeg",
        "name": "FFmpeg (gyan.dev build)",
        "revision": "7.1.1",
        "relative_root": "tools/ffmpeg",
        "license": "GPL-3.0",
        "download_url": "https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip",
        "upstream_repo_url": "https://www.gyan.dev/ffmpeg/builds/",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "delivery": "release_build",
        "size_bytes": 0,
        "sha256": "",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "FFmpeg 7.1.1 essentials build by gyan.dev, licensed under GPL-3.0 (includes x264/x265). HMET runs it as a separate program for video decoding and does not ship it."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "License text"), "https://www.gnu.org/licenses/gpl-3.0.html"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Video decoding and probing tools (ffmpeg, ffprobe)."),
    },
    {
        "component_id": "pytorch",
        "name": "PyTorch 2.14 (CUDA 13.0)",
        "revision": "2.14.0+cu130",
        "relative_root": "runtime/pytorch",
        "license": "BSD-3-Clause / NVIDIA",
        "download_url": "https://download.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp311-cp311-win_amd64.whl",
        "size_bytes": 1996993945,
        "sha256": "",
        "upstream_repo_url": "https://pytorch.org",
        "commercial_use_allowed": True,
        "redistribution_allowed": True,
        "require_explicit_consent": True,
        "delivery": "wheel",
        "license_summary": QT_TRANSLATE_NOOP("HeadGazeCore", "PyTorch and torchvision are licensed under BSD-3-Clause. CUDA builds include NVIDIA CUDA and cuDNN runtime libraries under the NVIDIA license terms shipped in the wheel."),
        "license_links": (
            (QT_TRANSLATE_NOOP("HeadGazeCore", "PyTorch license"), "https://github.com/pytorch/pytorch/blob/v2.14.0/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "torchvision license"), "https://github.com/pytorch/vision/blob/v0.29.0/LICENSE"),
            (QT_TRANSLATE_NOOP("HeadGazeCore", "NVIDIA CUDA terms"), "https://docs.nvidia.com/cuda/eula/index.html"),
        ),
        "note": QT_TRANSLATE_NOOP("SettingsViewModel", "Deep-learning runtime for AOI mapping, video sync and tracking. The build is chosen for this computer's GPU; restart HMET after the download."),
    },
)

_DEFAULT_ABOUT_CORE: dict[str, Any] = {
    "engine_name": "HeadGaze Engine v01",
    "package_version": "1.2.0",
    "api_version": "v1",
    "native_available": False,
    "native_version": "NumPy reference fallback",
    "schemas": [
        {"name": "Events & Sample Membership Parquet", "version": "1.0.0"},
        {"name": "AOI Library Manifest", "version": "v3"},
        {"name": "Recording Resources Inventory", "version": "recording-resources/v1"},
        {"name": "App Preferences Payload", "version": "v1"},
        {"name": "Model Import Links", "version": "v1"},
    ],
    "device_adapters": [
        {
            "id": "ais_class4",
            "name": "AIS Glasses (AIS Class 4)",
            "version": "1.2.0",
            "vendor": "AIS",
        },
        {
            "id": "sol_glasses",
            "name": "Sol Glasses Eye Tracker",
            "version": "1.0.0",
            "vendor": "Sol Glasses",
        },
        {
            "id": "mindlink",
            "name": "MindLink (AdHawk)",
            "version": "1.0.0",
            "vendor": "AdHawk",
        },
    ],
    "preprocessing_methods": [
        {"stage": "validity", "id": "gaze_valid", "name": "Gaze validity flag", "version": "1.0.0", "status": "Active"},
        {"stage": "smoothing", "id": "moving_average", "name": "Moving average", "version": "2.0.0", "status": "Active"},
        {"stage": "smoothing", "id": "median", "name": "Median", "version": "2.0.0", "status": "Active"},
        {"stage": "smoothing", "id": "one_euro", "name": "One Euro filter", "version": "2.0.0", "status": "Active"},
        {"stage": "smoothing", "id": "heuristic", "name": "Heuristic peak filter", "version": "2.0.0", "status": "Active"},
        {"stage": "smoothing", "id": "savitzky_golay", "name": "Savitzky-Golay", "version": "1.0.0", "status": "Active"},
        {"stage": "interpolation", "id": "linear", "name": "Linear", "version": "2.0.0", "status": "Active"},
        {"stage": "interpolation", "id": "cubic_spline", "name": "Cubic spline", "version": "2.0.0", "status": "Active"},
    ],
    "event_detectors": [
        {
            "id": "ivt_angular",
            "name": "3D Angular Velocity I-VT Detector",
            "version": "1.0.0",
            "kind": "algorithm",
            "events": "fixation, saccade",
        },
        {
            "id": "vendor_native_converter",
            "name": "Vendor Native Event Converter",
            "version": "1.2.0 (fallback: vendor-native-fallback/v1)",
            "kind": "converter",
            "events": "fixation, saccade, blink (ais-explicit-blink-onset/v1, ais-valid-closed-state-blink/v1)",
        },
    ],
    "pretrained_yolo_models": [
        {
            "id": "bdd100k_yolo26s_det",
            "name": "BDD100K YOLO26s Detection",
            "task": "detect",
            "revision": "main",
            "classes": "10 classes (person, rider, car, truck…)",
            "checkpoint": "assets/checkpoints/aoi_semantic/bdd100k_yolo26s/best.pt",
        },
    ],
}

def _windows_build() -> int:
    try:
        return int(platform.version().split(".")[2])
    except (IndexError, ValueError):
        return 0


def _os_display_name() -> str:
    """OS name and release; Windows 11 still reports release "10", so use its build."""
    system = platform.system()
    release = platform.release()
    if system == "Windows":
        build = _windows_build()
        if release == "10" and build >= 22000:
            release = "11"
        if build:
            return f"Windows {release} (build {build}, {platform.machine()})"
    return f"{system} {release} ({platform.machine()})"


def _platform_detail() -> str:
    """``platform.platform()`` with the Windows 11 release corrected."""
    text = platform.platform()
    if platform.system() == "Windows" and _windows_build() >= 22000:
        text = text.replace("Windows-10-", "Windows-11-", 1)
    return text


_HIDDEN_ABOUT_DETECTORS = frozenset({"ivt_spatial", "idt_dispersion"})

_VISION_SYNC_MODELS: list[dict[str, str]] = [
    {
        "name": "MASt3R (NAVER)",
        "arch": "ViT-Large BaseDecoder 512",
        "revision": "rev f5209afc",
        "checkpoint": "MASt3R_ViTLarge_BaseDecoder_512_catmlpdpt_metric.pth",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Cross-camera 3D correspondence & gaze projection"),
        "license": "CC BY-NC-SA 4.0",
    },
    {
        "name": "DUSt3R / CroCo (NAVER)",
        "arch": "ViT-Large Asymmetric CroCo",
        "revision": "DUSt3R 3cc8c88c · CroCo d7de0705",
        "checkpoint": "curope CUDA extension",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "3D geometric backbone for MASt3R sync"),
        "license": "CC BY-NC-SA 4.0",
    },
    {
        "name": "CoTracker3 (Meta)",
        "arch": "Scaled Offline Point Tracker",
        "revision": "rev 82e02e80",
        "checkpoint": "scaled_offline.pth",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Optical-flow point tracking & gaze stabilization"),
        "license": "CC BY-NC 4.0",
    },
]

_VISION_AOI_BASE_MODELS: list[dict[str, str]] = [
    {
        "name": "SAM 2 (Meta)",
        "arch": "SAM 2.1 Hiera Tiny",
        "revision": "rev 2b90b9f5",
        "checkpoint": "sam2.1_hiera_tiny.pt",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Interactive Frame & Photo AOI segmentation"),
        "license": "Apache-2.0",
    },
    {
        "name": "DINOv2 (Meta)",
        "arch": "ViT-B/14 Pretrained",
        "revision": "rev 7764ea0f",
        "checkpoint": "dinov2_vitb14_pretrain.pth",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "AOI Mapping V3 visual feature similarity & localization"),
        "license": "Apache-2.0 / CC BY-NC 4.0",
    },
    {
        "name": "LightGlue + SuperPoint",
        "arch": "CVG LightGlue + Magic Leap SuperPoint v1",
        "revision": "rev eb42fee2",
        "checkpoint": "superpoint_lightglue_v0-1_arxiv.pth + superpoint_v1.pth",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Local keypoint extraction & matching"),
        "license": "Apache-2.0 / Non-commercial",
    },
    {
        "name": "Cutie",
        "arch": "Object-Level Memory VOS",
        "revision": "rev ec5cdd4c",
        "checkpoint": "cutie-base-mega.pth / cutie-small-mega.pth",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Dense full-video AOI mask propagation"),
        "license": "MIT",
    },
    {
        "name": "YOLO26n-seg (Ultralytics)",
        "arch": "YOLO26n Instance Segmentation",
        "revision": "ultralytics 8.4.193 · rev 0056e6ce",
        "checkpoint": "yolo26n-seg.pt",
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "AOI Mapping V3 object mask proposal & segmentation"),
        "license": "AGPL-3.0",
    },
    {
        "name": "Photo-trained YOLO",
        "arch": "YOLO26n-seg fine-tuned on Photo AOIs",
        "revision": "photo-yolo-1 · ultralytics 8.4.193",
        "checkpoint": QT_TRANSLATE_NOOP("SettingsViewModel", "Trained per project from yolo26n-seg.pt"),
        "role": QT_TRANSLATE_NOOP("SettingsViewModel", "Photo AOI masks found in the scene video"),
        "license": "AGPL-3.0",
    },
]

_APA_CITATION = (
    f"Huang, T. (2026). HMET Analyzer (Version {APP_VERSION}) [Computer software]. "
    "https://github.com/Tsehao/HMETAnalyzer"
)
_BIBTEX_CITATION = (
    "@software{Huang_HMET_Analyzer_2026,\n"
    "  author  = {Huang, Tsehao},\n"
    "  title   = {{HMET Analyzer}},\n"
    f"  version = {{{APP_VERSION}}},\n"
    f"  date    = {{{APP_RELEASE_DATE}}},\n"
    "  url     = {https://github.com/Tsehao/HMETAnalyzer},\n"
    "  license = {PolyForm-Noncommercial-1.0.0}\n"
    "}"
)


def _pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except Exception:
        return ""


def _repo_root_candidates() -> tuple[Path, ...]:
    here = Path(__file__).resolve()
    candidates: list[Path] = []
    for idx in (5, 4, 3, 2):
        if idx < len(here.parents):
            candidates.append(here.parents[idx])
    candidates.append(Path.cwd())
    return tuple(candidates)


def _find_repo_doc(doc_name: str) -> Path | None:
    if doc_name not in _ALLOWED_REPO_DOCS:
        return None
    # The installed app keeps these beside the executable; a source checkout keeps
    # THIRD_PARTY_NOTICES.md in docs/ (LICENSE and CITATION.cff stay at the root).
    for root in _repo_root_candidates():
        for candidate in (root / doc_name, root / "docs" / doc_name):
            if candidate.is_file():
                return candidate
    return None


def _link_rows(links: Any) -> list[dict[str, str]]:
    """``(label, url)`` pairs to ``{"label", "url"}`` rows for QML (English text)."""
    rows: list[dict[str, str]] = []
    for pair in links or ():
        label, url = pair
        rows.append({"label": str(label), "url": str(url)})
    return rows


# Download failures that point at the network, a certificate or an HTTP error.
_NETWORK_FAILURE_REASONS = frozenset({"network_error", "certificate_error", "http_error"})


def _demo_network_diagnosis() -> Any:
    """Sandbox stand-in for the Core network check (no network access)."""
    rows = (
        ("baidu", "www.baidu.com", "basic", "ok", 200, 80),
        ("google", "www.google.com", "outside", "timeout", None, 8000),
        ("github", "github.com", "download", "timeout", None, 8000),
        ("github_objects", "objects.githubusercontent.com", "download", "timeout", None, 8000),
        ("huggingface", "huggingface.co", "download", "dns_error", None, 120),
        ("pytorch", "download.pytorch.org", "download", "timeout", None, 8000),
        ("meta", "dl.fbaipublicfiles.com", "download", "timeout", None, 8000),
    )
    return SimpleNamespace(
        code="outside_blocked",
        results=tuple(
            SimpleNamespace(
                key=key, host=host, group=group, outcome=outcome,
                status=status, elapsed_ms=elapsed,
            )
            for key, host, group, outcome, status, elapsed in rows
        ),
        proxy_detected=False,
        clock_skew_s=None,
        hosts=(),
    )


def _first_number(text: Any) -> float | None:
    """First number in a probe value such as ``"24564 MiB / 21840 MiB"``."""
    for token in str(text or "").replace(",", " ").split():
        try:
            return float(token)
        except ValueError:
            continue
    return None


def _demo_llm_catalog() -> list[SimpleNamespace]:
    """Sandbox stand-in for the six catalogue models (names, sizes, licences, tiers and sources from LLM_MODEL_CATALOG.json)."""
    both = ("huggingface", "modelscope")
    rows = (
        ("granite42_3b_q4_k_m", "chat", "Granite 4.2 3B", 3.7, "Q4_K_M", "Apache-2.0", 2244011552, ("light",), both),
        ("gemma4_e2b_q4_0", "chat", "Gemma 4 E2B", 2.0, "Q4_0", "Apache-2.0", 2841481184, ("light",), both),
        ("nemotron35_bolt_e4b_q4_k_m", "chat", "Nemotron 3.5 Bolt E4B", 4.0, "Q4_K_M", "OpenMDW-1.1", 6180446624, ("standard", "advanced"), ("huggingface",)),
        ("gemma4_e4b_q4_0", "chat", "Gemma 4 E4B", 4.0, "Q4_0", "Apache-2.0", 4590807392, ("standard",), both),
        ("qwen35_4b_q4_k_m", "chat", "Qwen3.5 4B", 4.0, "Q4_K_M", "Apache-2.0", 3032091584, ("standard",), both),
        ("embeddinggemma2_q8_0", "embedding", "EmbeddingGemma 2", 0.3, "Q8_0", "Apache-2.0", 309855456, ("light", "standard", "advanced"), both),
    )
    return [
        SimpleNamespace(
            key=key, role=role, display_name=name, params_b=params, quant=quant,
            license=lic, size_bytes=size, tiers=tiers, repo="", file="", sha256="",
            license_url="", vram_full_mib=0, available_sources=sources,
        )
        for key, role, name, params, quant, lic, size, tiers, sources in rows
    ]


DEFAULT_ASSISTANT_CAP_MIB = 3072
_ASSISTANT_CAP_RATIO = 0.3  # Core limits a local model to 30% of the card
_ASSISTANT_CAP_STEP_MIB = 256
_LLAMA_CPP_ID = "llama_cpp"
_LOCAL_TEST_MESSAGES = [
    {"role": "system", "content": "Answer in one short sentence."},
    {"role": "user", "content": "What does an eye tracker measure?"},
]


def _idle_assistant_test() -> dict[str, Any]:
    return {"busy": False, "modelKey": "", "ok": False, "title": "", "lines": [], "tone": "info"}


def _cap_gb_text(cap_mib: int) -> str:
    """Number of GB with one decimal, rounded half up (the same rule as the QML label). Unit added by the caller."""
    return f"{math.floor(cap_mib / 1024 * 10 + 0.5) / 10:.1f}"


def _demo_llm_recommendation(cuda: bool, vram_mib: int | None, cap_mib: int = DEFAULT_ASSISTANT_CAP_MIB) -> SimpleNamespace:
    """Sandbox stand-in for the Core recommendation, using the same tier rule for the demo values."""
    if cuda and vram_mib is not None and vram_mib >= 7600:
        cap = min(int(cap_mib), int(vram_mib * 0.30))
        return SimpleNamespace(
            tier="standard", chat_model_key="nemotron35_bolt_e4b_q4_k_m",
            embedding_model_key="embeddinggemma2_q8_0", vram_cap_mib=cap,
            placement="gpu_partial", reasons=(),
        )
    return SimpleNamespace(
        tier="light", chat_model_key="granite42_3b_q4_k_m",
        embedding_model_key="embeddinggemma2_q8_0", vram_cap_mib=0,
        placement="cpu", reasons=("no_gpu",) if not cuda else (),
    )


class SettingsViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``SettingsWorkspace``'s contract."""

    hold_notifies_when_hidden = True

    back_requested = Signal()

    settingsChanged = Signal()
    sectionChanged = Signal()
    hardwareChanged = Signal()
    # A finished check, for the parts of the app that adapt to the hardware.
    hardwareSnapshotReady = Signal(object)
    # Background check -> GUI thread: report (or None) and error text.
    _hardwareRefreshDone = Signal(object, str)
    basemapsChanged = Signal()
    # Worker -> GUI thread: (imported BasemapInfo list, [(file name, reason)]).
    _basemapImportDone = Signal(object, object)
    _basemapImportProgress = Signal(str, int, int)
    modelsChanged = Signal()
    aboutChanged = Signal()
    feedbackChanged = Signal()
    onboardingChanged = Signal()
    # Batch download dialog (all downloadDialog* properties).
    downloadDialogChanged = Signal()
    # Folder and free space only: a folder change must not rebuild the dialog's cards.
    downloadDestinationChanged = Signal()
    # Queue state (downloadQueueActive / downloadQueueStates); progress does not use it.
    downloadQueueChanged = Signal()
    # Byte-progress and scan status: updated on ticks without rebuilding page lists.
    downloadProgressChanged = Signal()
    # Batch agreed: count plus the global start point for the fly-in animation.
    downloadLaunchRequested = Signal(int, float, float)
    # Network check: background result -> GUI thread (diagnosis or None, error text).
    _networkCheckDone = Signal(object, str)
    networkCheckChanged = Signal()
    # AI assistant: recommendation, model rows and the source choice.
    assistantChanged = Signal()
    aiAssistChanged = Signal()
    # Worker -> GUI thread: raw result of the local model test (text is made on the GUI thread).
    _assistantTestDone = Signal(object)
    # Start/Stop of the assistant's models: state row, and the worker's raw result.
    assistantRunChanged = Signal()
    _assistantStartDone = Signal(object)
    # Settings > AI assistant > External connection (its own view model, set by the app).
    externalMcpChanged = Signal()

    SECTIONS = [
        {"key": "storage", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Storage"), "icon": "folder"},
        {"key": "interface", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Interface"), "icon": "globe"},
        {"key": "video", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Video decoding"), "icon": "film"},
        {"key": "sync", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Sync defaults"), "icon": "sync"},
        {"key": "aoi", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "AOI mapping defaults"), "icon": "target"},
        {"key": "hardware", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "GPU & hardware"), "icon": "cpu"},
        {"key": "models", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Model checkpoints"), "icon": "layers"},
        {"key": "assistant", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "AI assistant"), "icon": "spark"},
        {"key": "feedback", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "Feedback"), "icon": "feedback"},
        {"key": "about", "label": QT_TRANSLATE_NOOP("SettingsViewModel", "About"), "icon": "info"},
    ]

    def __init__(
        self,
        language_manager: Any = None,
        *,
        controller: Any = None,
        video_decode_config: Any = None,
        video_decode_status: Any = None,
        video_decode_mode_changed: Callable[[Any], None] | None = None,
        hardware_probe: Callable[[], Any] | None = None,
        engine_storage_path: str = "",
        model_import_catalog_loader: Callable[[], Any] | None = None,
        model_import_port: Any = None,
        about_info_provider: Callable[[], dict[str, Any]] | None = None,
        download_queue: Any = None,
        consent_recorder: Callable[[dict[str, Any]], None] | None = None,
        local_model_manager: Any = None,
        local_model_manager_provider: Callable[[], Any] | None = None,
        ai_assist_switch: Callable[[bool], None] | None = None,
        ai_assist_running_work: Callable[[], list[str]] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        # Keeps the QML binding of onboardingEnabled in step with the tour switch.
        onboarding_switch().enabledChanged.connect(self.onboardingChanged)
        self._language_manager = language_manager
        self._controller = controller
        self._video_decode_config = video_decode_config
        self._video_decode_status = video_decode_status
        self._video_decode_mode_changed = video_decode_mode_changed
        self._hardware_probe = hardware_probe
        self._engine_storage_path = engine_storage_path
        self._model_import_catalog_loader = model_import_catalog_loader
        self._model_import_port = model_import_port
        self._download_queue = download_queue
        self._consent_recorder = consent_recorder
        self._about_info_provider = about_info_provider
        self._about_core_cache: dict[str, Any] | None = None
        self.external_video_probe: Any = None

        self._active_section = "storage"
        self._dirty = False
        self._valid = True

        # Storage
        self._default_workspace_root = engine_storage_path
        self._default_export_root = ""
        self._log_location = ""
        self._basemap_library = ""
        self._basemap_items: list[dict[str, Any]] = []
        self._basemap_busy = False
        self._basemap_status = ""
        self._basemap_status_error = False
        self._basemap_progress = 0.0
        self._basemapImportDone.connect(self._on_basemap_import_done)
        self._basemapImportProgress.connect(self._on_basemap_import_progress)
        self.refreshBasemaps()

        # Interface — AppLanguage codes ("zh_CN" / "en"), same as the saved preference.
        self._language = normalize_language(getattr(language_manager, "language", None)).value
        # "system" / "reduce" / "full"; applied to every QML engine at once.
        self._motion_mode = motion_preference.motion_mode()

        # Video decoding & external camera
        self._decode_mode = "auto"
        self._auto_discover_external_video = True
        self._external_video_label = DEFAULT_EXTERNAL_VIDEO_LABEL
        self._external_video_names = ", ".join(DEFAULT_EXTERNAL_VIDEO_NAMES)

        # Sync defaults
        self._sync_mapping_phase = SYNC_DEFAULT_MAPPING_PHASE
        self._sync_mapping_mode = SYNC_DEFAULT_MAPPING_MODE
        self._sync_output_profile = SYNC_DEFAULT_OUTPUT_PROFILE
        self._sync_ransac_threshold = f"{SYNC_DEFAULT_RANSAC_THRESHOLD_NORM:.3f}"
        self._sync_mast3r_input_size = SYNC_DEFAULT_MAST3R_INPUT_SIZE
        self._sync_mast3r_precision = SYNC_DEFAULT_MAST3R_PRECISION

        # AOI mapping defaults
        self._aoi_coverage_mode = AOI_DEFAULT_COVERAGE_MODE
        self._aoi_shortlist_max = AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME
        self._aoi_score_min = f"{AOI_DEFAULT_MATCHED_SCORE_MINIMUM:.2f}"
        self._aoi_margin_min = f"{AOI_DEFAULT_MATCHED_MARGIN_MINIMUM:.2f}"

        # Hardware probe
        self._cuda_available = False
        self._gpu_tier = self.tr("Standard tier")
        self._hardware_summary = self.tr("Not probed yet")
        self._hardware_probed_at = ""
        self._hardware_items: list[dict[str, str]] = self._default_hardware_items()
        self._hardware_refreshing = False
        self._hardware_refresh_again = False
        self._hardware_refresh_notice = False
        self._hardwareRefreshDone.connect(
            self._on_hardware_refresh_done, Qt.ConnectionType.QueuedConnection
        )
        # A PyTorch download from this session is only used after a restart.
        self._pytorch_restart_needed = False

        # Model checkpoints & third-party sources
        self._model_links: dict[str, Any] = {}
        self._third_party_links: dict[str, Any] = {}
        self._download_root = ""
        self._download_root_edited = False
        self._model_scan_status = self.tr("Ready — scan a folder or link individual checkpoints.")
        self._model_scan_busy = False
        self._active_download_key = ""
        self._active_download_progress = 0.0
        self._active_download_text = ""

        # Batch download dialog. The item list is a snapshot taken when it opens.
        self._download_dialog_open = False
        self._download_dialog_single = False
        self._download_dialog_items: list[dict[str, Any]] = []
        self._download_dialog_sources: dict[str, Any] = {}
        self._download_dialog_destination = ""
        self._download_dialog_free_text = ""

        # Network check (Model checkpoints page and the task centre hint)
        self._network_check_busy = False
        self._network_check_result: dict[str, Any] = {}
        self._network_hint = ""
        self._network_auto = False
        self._network_reachable: dict[str, bool] = {}
        self._queue_was_active = False

        # AI assistant (session state; the source choice is not saved)
        self._hardware_report: Any = None
        self._demo_hardware: tuple[bool, int, float] | None = None
        self._llm_catalog_cache: list[Any] | None = None
        self._assistant_source = "auto"
        self._assistant_recommendation: dict[str, Any] = {}
        self._assistant_models: list[dict[str, Any]] = []
        self._assistant_source_text = ""
        self._assistant_cap_mib = DEFAULT_ASSISTANT_CAP_MIB
        self._assistant_cap_max = 0
        self._assistant_runtime_row: dict[str, Any] = {}
        self._assistant_test: dict[str, Any] = _idle_assistant_test()
        self._demo_installed_llm: set[str] = set()
        self._demo_runtime_installed = False
        # Core picks the build by probing the GPU (a subprocess), so the entry is kept per revision.
        self._llama_entry_cache: dict[str, Any] = {}
        self._local_model_manager = local_model_manager
        # The manager exists only while AI assist is on: the app passes a provider.
        self._local_model_manager_provider = local_model_manager_provider
        self._ai_assist_switch = ai_assist_switch
        self._ai_assist_running_work = ai_assist_running_work
        # Sandbox / tests without the app: the switch starts on so the AI pages can be seen.
        self._ai_assist_enabled = ai_assist_switch is None
        # Kinds of running AI work shown in the switch-off confirmation; empty = no dialog.
        self._ai_assist_confirm_work: list[str] = []
        # Models the Start button loads (saved) and the run state (session only):
        # "stopped" | "loading" | "ready" | "failed".
        self._assistant_chat_choice = ""  # "" = the recommended chat model
        self._assistant_load_embedding = True
        self._assistant_ctx_tokens = DEFAULT_LLM_CTX_TOKENS
        self._assistant_rec_chat_key = ""
        self._assistant_rec_embedding_key = ""
        self._assistant_run_state = "stopped"
        self._assistant_run_detail: dict[str, Any] = {}
        self._assistant_run_reason = ""
        self._assistant_run_note = ""
        self._assistant_run_generation = 0
        self._assistantStartDone.connect(
            self._on_assistant_start_done, Qt.ConnectionType.QueuedConnection
        )
        # While ready, a light check notices a model that stopped on its own
        # (process exited, or paused for a GPU task).
        self._assistant_watch = QTimer(self)
        self._assistant_watch.setInterval(3000)
        self._assistant_watch.timeout.connect(self._check_assistant_running)
        self._networkCheckDone.connect(
            self._on_network_check_done, Qt.ConnectionType.QueuedConnection
        )
        self._assistantTestDone.connect(
            self._on_assistant_test_done, Qt.ConnectionType.QueuedConnection
        )

        # About
        self._citation_format = "apa"
        self._citation_copied = False
        self._notice_modal_open = False
        self._notice_document_title = ""
        self._notice_document_text = ""
        self._notice_document_path = ""

        # Feedback
        self._feedback_link_copied = False

        self._qml_engine: Any = None

        if self._controller is not None:
            self._sync_from_draft(getattr(self._controller, "draft", None))
            self._controller.draft_changed.connect(self._sync_from_draft)
            self._controller.state_changed.connect(self._on_state_changed)
            if hasattr(self._controller, "model_import_changed"):
                self._controller.model_import_changed.connect(self._on_model_import_changed)
            if hasattr(self._controller, "model_import_status"):
                self._controller.model_import_status.connect(self._on_model_import_status)
            if hasattr(self._controller, "model_import_busy_changed"):
                self._controller.model_import_busy_changed.connect(self._on_model_import_busy)
            if hasattr(self._controller, "asset_download_started"):
                self._controller.asset_download_started.connect(self._on_asset_download_started)
            if hasattr(self._controller, "asset_download_progress"):
                self._controller.asset_download_progress.connect(self._on_asset_download_progress)
            if hasattr(self._controller, "asset_download_finished"):
                self._controller.asset_download_finished.connect(self._on_asset_download_finished)
        if self._download_queue is not None:
            self._download_queue.states_changed.connect(self._on_download_states_changed)

        # First-run setup tours (viewmodels/guide/setup.py) while required items are missing.
        # Re-checked shortly after any model/library change; download progress ticks coalesce.
        self._setup_missing: bool | None = None
        self._setup_timer = QTimer(self)
        self._setup_timer.setSingleShot(True)
        self._setup_timer.setInterval(300)
        self._setup_timer.timeout.connect(self._update_setup_context)
        self.modelsChanged.connect(self._setup_timer.start)
        # Installed flags follow the links and files, so every models refresh recomputes the assistant.
        self.modelsChanged.connect(self._refresh_assistant)
        self._refresh_assistant()
        self._update_setup_context()

    def required_setup_missing(self) -> bool:
        """True while a required model checkpoint or third-party library is not installed."""
        try:
            models = self.modelCheckpoints
            libraries = self.thirdPartySources
        except Exception:
            return False
        if any(row.get("missing") and not row.get("optional") for row in models):
            return True
        return any(not row.get("present") for row in libraries)

    def _update_setup_context(self) -> None:
        missing = self.required_setup_missing()
        if missing == self._setup_missing:
            return
        self._setup_missing = missing
        context = guide_context()
        context.set_context("welcome", SETUP_WELCOME_KEY if missing else "")
        context.set_context("settings", SETUP_SETTINGS_KEY if missing else "")

    def set_page_visible(self, visible: bool) -> None:
        super().set_page_visible(visible)
        # During first-run setup, Settings opens where the downloads are.
        if visible and self._setup_missing:
            self.selectSection("models")

    def bind_engine(self, engine: Any) -> None:
        # configure_engine() already registered the engine for the motion choice.
        self._qml_engine = engine

    def _default_hardware_items(self) -> list[dict[str, str]]:
        return [
            {"label": "CPU", "value": platform.processor() or platform.machine() or self.tr("Unknown"), "status": "ok", "detail": _platform_detail()},
            {"label": self.tr("System RAM"), "value": self.tr("Not probed yet"), "status": "neutral", "detail": ""},
            {"label": "GPU", "value": self.tr("Not probed yet"), "status": "neutral", "detail": ""},
            {"label": "PyTorch", "value": _pkg_version("torch") or self.tr("Not inspected"), "status": "ok" if _pkg_version("torch") else "neutral", "detail": ""},
            {"label": "FFmpeg", "value": shutil.which("ffmpeg") or self.tr("Not probed yet"), "status": "ok" if shutil.which("ffmpeg") else "neutral", "detail": ""},
        ]

    def _sync_from_draft(self, draft: Any) -> None:
        if draft is None:
            return
        gen = getattr(draft, "general", None)
        if gen is not None:
            self._default_workspace_root = str(
                getattr(gen, "default_workspace_root", "") or self._engine_storage_path
            )
            self._default_export_root = str(getattr(gen, "export_root", "") or "")
            self._log_location = str(getattr(gen, "log_root", "") or "")
            self._basemap_library = str(getattr(gen, "gps_basemap_root", "") or "")
            lang_raw = getattr(gen, "ui_language", "") or getattr(gen, "language", "")
            self._language = normalize_language(
                lang_raw, default=normalize_language(self._language)
            ).value
            self._motion_mode = motion_preference.normalize_motion_mode(
                getattr(gen, "motion_mode", "system")
            )
            motion_preference.set_motion_mode(self._motion_mode)

        vid = getattr(draft, "video", None)
        if vid is not None:
            self._decode_mode = str(getattr(vid, "decode_mode", "auto") or "auto")
            self._auto_discover_external_video = bool(
                getattr(vid, "auto_discover_external_video", True)
            )
            self._external_video_label = str(
                getattr(vid, "external_video_label", DEFAULT_EXTERNAL_VIDEO_LABEL)
                or DEFAULT_EXTERNAL_VIDEO_LABEL
            )
            names = getattr(vid, "external_video_names", DEFAULT_EXTERNAL_VIDEO_NAMES)
            self._external_video_names = ", ".join(str(n) for n in (names or ()))

        sync = getattr(draft, "sync", None)
        if sync is not None:
            self._sync_mapping_phase = str(
                getattr(sync, "mapping_phase", SYNC_DEFAULT_MAPPING_PHASE)
                or SYNC_DEFAULT_MAPPING_PHASE
            )
            self._sync_mapping_mode = str(
                getattr(sync, "mapping_mode", SYNC_DEFAULT_MAPPING_MODE)
                or SYNC_DEFAULT_MAPPING_MODE
            )
            self._sync_output_profile = str(
                getattr(sync, "mapping_output_profile", SYNC_DEFAULT_OUTPUT_PROFILE)
                or SYNC_DEFAULT_OUTPUT_PROFILE
            )
            ransac = getattr(
                sync, "local_homography_ransac_threshold_norm", SYNC_DEFAULT_RANSAC_THRESHOLD_NORM
            )
            self._sync_ransac_threshold = f"{float(ransac):.3f}"
            self._sync_mast3r_input_size = int(
                getattr(sync, "mast3r_input_size", SYNC_DEFAULT_MAST3R_INPUT_SIZE)
                or SYNC_DEFAULT_MAST3R_INPUT_SIZE
            )
            self._sync_mast3r_precision = str(
                getattr(sync, "mast3r_precision", SYNC_DEFAULT_MAST3R_PRECISION)
                or SYNC_DEFAULT_MAST3R_PRECISION
            )

        aoi = getattr(draft, "aoi", None)
        if aoi is not None:
            self._aoi_coverage_mode = str(
                getattr(aoi, "coverage_mode", AOI_DEFAULT_COVERAGE_MODE)
                or AOI_DEFAULT_COVERAGE_MODE
            )
            self._aoi_shortlist_max = int(
                getattr(aoi, "spatial_shortlist_max_per_frame", AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME)
                or AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME
            )
            self._aoi_score_min = f"{float(getattr(aoi, 'matched_score_minimum', AOI_DEFAULT_MATCHED_SCORE_MINIMUM)):.2f}"
            self._aoi_margin_min = f"{float(getattr(aoi, 'matched_margin_minimum', AOI_DEFAULT_MATCHED_MARGIN_MINIMUM)):.2f}"

        model_import = getattr(draft, "model_import", None)
        if model_import is not None:
            self._model_links = dict(getattr(model_import, "links", {}) or {})
            self._third_party_links = dict(
                getattr(model_import, "third_party_links", {}) or {}
            )
            self._download_root = str(
                getattr(model_import, "download_root", "") or ""
            )
            raw_cap = getattr(model_import, "llm_vram_cap_mib", None)
            self._assistant_cap_mib = DEFAULT_ASSISTANT_CAP_MIB if raw_cap is None else int(raw_cap)
            source = str(getattr(model_import, "llm_download_source", "auto") or "auto")
            self._assistant_source = source if source in ("auto", "huggingface", "modelscope") else "auto"
            self._assistant_chat_choice = str(getattr(model_import, "llm_chat_model", "") or "")
            self._assistant_load_embedding = getattr(model_import, "llm_load_embedding", True) is not False
            ctx = int(getattr(model_import, "llm_ctx_tokens", DEFAULT_LLM_CTX_TOKENS) or DEFAULT_LLM_CTX_TOKENS)
            self._assistant_ctx_tokens = ctx if ctx in LLM_CTX_TOKEN_CHOICES else DEFAULT_LLM_CTX_TOKENS
            self.modelsChanged.emit()

        self.settingsChanged.emit()

    def _on_state_changed(self, dirty: bool, valid: bool) -> None:
        self._dirty = bool(dirty)
        self._valid = bool(valid)
        self.settingsChanged.emit()

    def _on_model_import_changed(self) -> None:
        draft = getattr(self._controller, "draft", None)
        model_import = getattr(draft, "model_import", None) if draft is not None else None
        if model_import is not None:
            self._model_links = dict(getattr(model_import, "links", {}) or {})
            self._third_party_links = dict(
                getattr(model_import, "third_party_links", {}) or {}
            )
            self._download_root = str(
                getattr(model_import, "download_root", "") or ""
            )
        self.modelsChanged.emit()

    def _on_model_import_status(self, message: str) -> None:
        self._model_scan_status = str(message or "")
        self.downloadProgressChanged.emit()

    def _on_model_import_busy(self, busy: bool) -> None:
        self._model_scan_busy = bool(busy)
        self.modelsChanged.emit()

    def _on_asset_download_started(self, item_key: str) -> None:
        self._active_download_key = str(item_key or "")
        self._active_download_progress = 0.0
        self._active_download_text = ""
        self.downloadProgressChanged.emit()
        self.modelsChanged.emit()

    def _on_asset_download_progress(
        self, item_key: str, ratio: float, text: str
    ) -> None:
        self._active_download_key = str(item_key or "")
        self._active_download_progress = float(ratio)
        self._active_download_text = str(text or "")
        self.downloadProgressChanged.emit()

    def _on_asset_download_finished(
        self, item_key: str, ok: bool, _message: str
    ) -> None:
        self._active_download_key = ""
        self._active_download_progress = 0.0
        self._active_download_text = ""
        if ok and item_key in ("third_party:ffmpeg", catalogue.PYTORCH_KEY):
            # The download is already linked at this point.
            if item_key == catalogue.PYTORCH_KEY:
                self._pytorch_restart_needed = True
            else:
                self._show_ffmpeg_path()
            self._start_hardware_refresh(notify=False)
        self.downloadProgressChanged.emit()
        self.modelsChanged.emit()

    def _on_download_states_changed(self) -> None:
        self.downloadQueueChanged.emit()
        self.modelsChanged.emit()
        active = self._queue_active()
        if active and not self._queue_was_active:
            # A new batch started: the previous batch's network hint no longer applies.
            if self._network_hint:
                self._network_hint = ""
                self.networkCheckChanged.emit()
        elif not active and self._queue_was_active:
            if self._batch_hit_network_failure():
                self._start_network_check(auto=True)
        self._queue_was_active = active

    def _batch_hit_network_failure(self) -> bool:
        if self._download_queue is None:
            return False
        return any(
            item.state == "failed" and item.reason in _NETWORK_FAILURE_REASONS
            for item in self._download_queue.items()
        )

    def _queue_active(self) -> bool:
        return bool(self._download_queue is not None and self._download_queue.active)

    # ------------------------------------------------------------------
    # Network check (diagnoses why outside download sites fail)
    # ------------------------------------------------------------------
    @Slot()
    def runNetworkCheck(self) -> None:
        self._start_network_check(auto=False)

    def _start_network_check(self, *, auto: bool) -> None:
        """Run the Core network check on a background thread; the result arrives via a signal."""
        if self._network_check_busy:
            return
        self._network_check_busy = True
        self._network_auto = auto
        self.networkCheckChanged.emit()
        check = getattr(self._model_import_port, "run_network_check", None)
        if not callable(check):
            # Sandbox: no Core is connected, so show a fixed demo diagnosis.
            QTimer.singleShot(
                1200, self, lambda: self._on_network_check_done(_demo_network_diagnosis(), "")
            )
            return

        def work() -> None:
            result: Any = None
            error = ""
            try:
                result = check()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                self._networkCheckDone.emit(result, error)
            except RuntimeError:
                pass  # The page was closed while the check was running.

        threading.Thread(target=work, name="hmet-network-check", daemon=True).start()

    def _on_network_check_done(self, result: Any, error: str) -> None:
        self._network_check_busy = False
        if error or result is None:
            view: dict[str, Any] = {
                "code": "error",
                "tone": "danger",
                "title": self.tr("The network check could not run"),
                "advice": error,
                "rows": [],
                "checkedAt": datetime.now().strftime("%H:%M"),
                "mirrorHint": "",
            }
            self._network_reachable = {}
        else:
            view = self._network_result_view(result)
            self._network_reachable = self._reachability(result)
        self._network_check_result = view
        if self._network_auto:
            self._network_hint = f"{view['title']} {view['advice']}".strip()
        self._network_auto = False
        self.networkCheckChanged.emit()
        self._refresh_assistant()

    @staticmethod
    def _reachability(result: Any) -> dict[str, bool]:
        """Outcome per model download site (Hugging Face and ModelScope) from a network check."""
        found: dict[str, bool] = {}
        for item in getattr(result, "results", ()) or ():
            key = str(getattr(item, "key", "") or "")
            if key in ("huggingface", "modelscope"):
                found[key] = str(getattr(item, "outcome", "") or "") == "ok"
        return found

    def _network_result_view(self, result: Any) -> dict[str, Any]:
        code = str(getattr(result, "code", "") or "")
        hosts = ", ".join(str(host) for host in (getattr(result, "hosts", ()) or ()))
        title, advice = self._network_code_text(code, hosts)
        reach = self._reachability(result)
        mirror_hint = ""
        if reach.get("modelscope") and not reach.get("huggingface"):
            mirror_hint = self.tr("ModelScope can be reached, so AI models will download from ModelScope.")
        if code == "all_ok":
            tone = "success"
        elif code in {"rate_limited", "host_unreachable"}:
            tone = "warning"
        else:
            tone = "danger"
        rows: list[dict[str, Any]] = []
        for item in getattr(result, "results", ()) or ():
            outcome = str(getattr(item, "outcome", "") or "")
            ok = outcome == "ok"
            if ok:
                elapsed = int(getattr(item, "elapsed_ms", 0) or 0)
                text = self.tr("Reachable · {ms} ms").format(ms=elapsed)
            else:
                text = self._network_outcome_text(outcome)
            rows.append({"host": str(getattr(item, "host", "") or ""), "ok": ok, "text": text})
        return {
            "code": code,
            "tone": tone,
            "title": title,
            "advice": advice,
            "rows": rows,
            "checkedAt": datetime.now().strftime("%H:%M"),
            "mirrorHint": mirror_hint,
        }

    def _network_code_text(self, code: str, hosts: str) -> tuple[str, str]:
        if code == "offline":
            return (
                self.tr("No network connection"),
                self.tr("Check the cable or Wi-Fi. On a company network, ask the administrator whether outside access is blocked."),
            )
        if code == "clock_wrong":
            return (
                self.tr("The computer's clock is wrong"),
                self.tr("Secure connections fail when the date or time is off. Turn on “Set time automatically” in Windows Settings, then retry."),
            )
        if code == "proxy_inspection":
            return (
                self.tr("The proxy is inspecting secure connections"),
                self.tr("Ask the administrator to install the proxy's root certificate in Windows. HMET never turns certificate checks off."),
            )
        if code == "certificate_general":
            return (
                self.tr("Secure connections cannot be verified"),
                self.tr("Check the system date and whether security software inspects HTTPS traffic, then retry."),
            )
        if code == "github_certificate":
            return (
                self.tr("GitHub's certificate cannot be verified"),
                self.tr("This computer is missing a root certificate that GitHub uses. Run Windows Update; on a company computer, ask the administrator to install the missing root certificates."),
            )
        if code == "outside_blocked":
            return (
                self.tr("Outside websites cannot be reached"),
                self.tr("Open github.com and huggingface.co in a browser. If they do not open, check your proxy or network settings. You can also download the files on another computer and link them with Scan folder…."),
            )
        if code == "rate_limited":
            return (
                self.tr("The server is limiting requests: {hosts}").format(hosts=hosts),
                self.tr("Wait a few minutes, then retry."),
            )
        if code == "host_unreachable":
            return (
                self.tr("Some download sites cannot be reached: {hosts}").format(hosts=hosts),
                self.tr("Open them in a browser to check. Retry later, or download the files on another computer and link them with Scan folder…."),
            )
        if code == "all_ok":
            return (
                self.tr("All download sites can be reached"),
                self.tr("If a download still fails, open the log folder and send the latest download log to the developers."),
            )
        return self.tr("Network check finished"), ""

    def _network_outcome_text(self, outcome: str) -> str:
        if outcome == "dns_error":
            return self.tr("Name lookup failed")
        if outcome == "connect_error":
            return self.tr("Connection failed")
        if outcome == "timeout":
            return self.tr("Timed out")
        if outcome == "certificate_error":
            return self.tr("Certificate check failed")
        if outcome == "tls_error":
            return self.tr("Secure connection failed")
        if outcome == "proxy_error":
            return self.tr("Proxy refused the connection")
        return self.tr("Connection failed")

    def _download_busy(self) -> bool:
        """True while any download, scan or verify runs, or a batch is queued.

        Scan, verify, link, clear and folder changes stay blocked for the whole batch.
        """
        return bool(self._active_download_key) or self._model_scan_busy or self._queue_active()

    def _update_general(self, **changes: Any) -> None:
        if self._controller is not None:
            self._controller.update_general(**changes)
        else:
            self._dirty = True

    def _update_video(self, **changes: Any) -> None:
        if self._controller is not None:
            self._controller.update_video(**changes)
        else:
            self._dirty = True

    def _update_sync(self, **changes: Any) -> None:
        if self._controller is not None:
            self._controller.update_sync(**changes)
        else:
            self._dirty = True

    def _update_aoi(self, **changes: Any) -> None:
        if self._controller is not None:
            self._controller.update_aoi(**changes)
        else:
            self._dirty = True

    def _about_core(self) -> dict[str, Any]:
        if self._about_core_cache is not None:
            return self._about_core_cache
        data: dict[str, Any] = dict(_DEFAULT_ABOUT_CORE)
        if self._about_info_provider is not None:
            try:
                provided = self._about_info_provider()
                if isinstance(provided, dict):
                    data.update(provided)
            except Exception:
                pass
        self._about_core_cache = data
        return self._about_core_cache

    # ------------------------------------------------------------------
    # Public methods matching SettingsWorkspace
    # ------------------------------------------------------------------
    def auto_refresh_hardware_when_unprobed(self) -> None:
        if self._hardware_summary in {
            "Not probed yet",
            self.tr("Not probed yet"),
        }:
            self._start_hardware_refresh(notify=False)

    def schedule_hardware_refresh(self, delay_ms: int) -> None:
        """Check the hardware later without a notice, replacing saved values."""
        QTimer.singleShot(
            int(delay_ms), self, lambda: self._start_hardware_refresh(notify=False)
        )

    def _show_ffmpeg_path(self) -> None:
        path = shutil.which("ffmpeg")
        if not path:
            return
        self._hardware_items = [
            {**item, "value": path, "status": "ok"} if item.get("label") == "FFmpeg" else item
            for item in self._hardware_items
        ]
        self.hardwareChanged.emit()
        self.aboutChanged.emit()

    def _start_hardware_refresh(self, *, notify: bool) -> bool:
        """Check the GPU, PyTorch and FFmpeg on a background thread.

        A daemon thread is used so that closing the app never waits for it.
        Returns False when no hardware check is connected (sandbox).
        """
        probe = self._hardware_probe
        if probe is None:
            return False
        self._hardware_refresh_notice = self._hardware_refresh_notice or notify
        if self._hardware_refreshing:
            # Something changed after the running check started.
            self._hardware_refresh_again = True
            return True
        self._hardware_refreshing = True
        self.hardwareChanged.emit()
        choose_build = getattr(self._model_import_port, "pytorch_build_choice", None)

        def work() -> None:
            report: Any = None
            error = ""
            try:
                if callable(choose_build):
                    choose_build(refresh=True)
                report = probe()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                self._hardwareRefreshDone.emit(report, error)
            except RuntimeError:
                pass  # The page was closed while the check was running.

        threading.Thread(target=work, name="hmet-hardware-check", daemon=True).start()
        return True

    def _on_hardware_refresh_done(self, report: Any, error: str) -> None:
        self._hardware_refreshing = False
        if report is not None:
            self.show_cached_hardware(report)
            self.hardwareSnapshotReady.emit(report)
        if self._hardware_refresh_again:
            self._hardware_refresh_again = False
            self._start_hardware_refresh(notify=False)
            return
        notify = self._hardware_refresh_notice
        self._hardware_refresh_notice = False
        self.hardwareChanged.emit()
        self.modelsChanged.emit()
        if not notify:
            return
        if error:
            self.set_error(self.tr("Hardware probe failed: {exc}").format(exc=error))
        else:
            self.set_notice(self.tr("Hardware snapshot refreshed"))

    def show_cached_hardware(self, report: Any) -> None:
        if report is None:
            return
        self._hardware_report = report
        if hasattr(report, "cpu") and hasattr(report, "torch"):
            cuda_item = getattr(report, "cuda_runtime", None)
            gpu_item = getattr(report, "gpu", None)
            gpu_mem = getattr(report, "gpu_memory", None)
            cuda = bool(cuda_item is not None and getattr(cuda_item, "status", "") == "ok")
            gpu_name = str(getattr(gpu_item, "value", "") or self.tr("CPU only"))
            self._cuda_available = cuda
            self._hardware_summary = f"{gpu_name} · {getattr(cuda_item, 'value', '')}"
            self._hardware_probed_at = str(getattr(report, "probed_at_utc", "") or "")
            self._gpu_tier = self._infer_gpu_tier(cuda, str(getattr(gpu_mem, "value", "") or ""))
            items: list[dict[str, str]] = []
            for attr in (
                "cpu",
                "ram_total",
                "ram_free",
                "gpu",
                "gpu_driver",
                "gpu_memory",
                "torch",
                "cuda_runtime",
                "ffmpeg",
            ):
                probe = getattr(report, attr, None)
                if probe is not None:
                    items.append(
                        {
                            "label": str(getattr(probe, "label", attr)),
                            "value": str(getattr(probe, "value", "")),
                            "status": str(getattr(probe, "status", "ok")),
                            "detail": str(getattr(probe, "detail", "")),
                        }
                    )
            self._hardware_items = items
        else:
            cuda = bool(getattr(report, "cuda_available", False))
            gpu = str(getattr(report, "gpu_name", "") or getattr(report, "device_summary", "CPU only"))
            self._cuda_available = cuda
            self._hardware_summary = gpu
            self._gpu_tier = self.tr("High VRAM tier") if cuda else self.tr("CPU mode")
            self._hardware_probed_at = str(getattr(report, "probed_at_utc", "") or "")
            self._hardware_items = [
                {"label": "CPU", "value": platform.processor() or platform.machine() or self.tr("Unknown"), "status": "ok", "detail": _platform_detail()},
                {"label": "GPU", "value": gpu, "status": "ok" if cuda else "unavailable", "detail": self.tr("CUDA enabled") if cuda else self.tr("CPU fallback")},
                {"label": self.tr("CUDA runtime"), "value": self.tr("Available") if cuda else self.tr("Unavailable"), "status": "ok" if cuda else "unavailable", "detail": ""},
                {"label": "PyTorch", "value": _pkg_version("torch") or self.tr("Installed"), "status": "ok", "detail": ""},
                {"label": "FFmpeg", "value": shutil.which("ffmpeg") or self.tr("ffmpeg in PATH"), "status": "ok" if shutil.which("ffmpeg") else "unavailable", "detail": ""},
            ]
        self.hardwareChanged.emit()
        self.aboutChanged.emit()
        self._refresh_assistant()

    @staticmethod
    def _infer_gpu_tier(cuda_available: bool, mem_text: str) -> str:
        if not cuda_available:
            return QCoreApplication.translate("SettingsViewModel", "CPU mode")
        digits = "".join(ch if ch.isdigit() else " " for ch in mem_text).split()
        if digits:
            try:
                total_mib = int(digits[0])
                if total_mib >= 12000:
                    return QCoreApplication.translate("SettingsViewModel", "High VRAM tier")
                if total_mib >= 6000:
                    return QCoreApplication.translate("SettingsViewModel", "Standard tier")
                return QCoreApplication.translate("SettingsViewModel", "Compact tier")
            except ValueError:
                pass
        return QCoreApplication.translate("SettingsViewModel", "Standard tier")

    def set_demo_hardware_snapshot(
        self,
        *,
        gpu_name: str = "NVIDIA GeForce RTX 4090",
        vram_text: str = "8192 MiB / 6144 MiB",
        driver: str = "560.94",
        cuda_available: bool = True,
        torch_text: str = "2.5.1+cu121",
        ffmpeg_text: str = "ffmpeg 7.0.2 (PATH)",
        probed_at: str = "2026-11-18 10:15:00 UTC (Sandbox Demo)",
        vram_mib: int = 8192,
        ram_gib: float = 32.0,
    ) -> None:
        self._cuda_available = cuda_available
        self._gpu_tier = self._infer_gpu_tier(cuda_available, vram_text)
        self._hardware_summary = f"{gpu_name} · {vram_text}"
        self._hardware_probed_at = probed_at
        self._demo_hardware = (bool(cuda_available), int(vram_mib), float(ram_gib))
        self._hardware_items = [
            {"label": "CPU", "value": platform.processor() or platform.machine() or "x86_64", "status": "ok", "detail": _platform_detail()},
            {"label": self.tr("System RAM (Total / Free)"), "value": f"{ram_gib:.2f} GiB / {ram_gib * 0.64:.2f} GiB", "status": "ok", "detail": self.tr("Dynamic snapshot")},
            {"label": "GPU", "value": gpu_name, "status": "ok" if cuda_available else "unavailable", "detail": self.tr("Driver {driver}").format(driver=driver)},
            {"label": self.tr("VRAM (Total / Free)"), "value": vram_text, "status": "ok" if cuda_available else "unavailable", "detail": "nvidia-smi"},
            {"label": self.tr("PyTorch Runtime"), "value": torch_text, "status": "ok", "detail": self.tr("CUDA enabled") if cuda_available else self.tr("CPU only")},
            {"label": self.tr("CUDA Runtime"), "value": self.tr("Available (cuda:0)") if cuda_available else self.tr("Unavailable"), "status": "ok" if cuda_available else "unavailable", "detail": "torch.cuda"},
            {"label": "FFmpeg", "value": ffmpeg_text, "status": "ok", "detail": self.tr("Video decode & metadata probe")},
        ]
        self.hardwareChanged.emit()
        self.aboutChanged.emit()
        self._refresh_assistant()

    def get_secondary_tabs_config(self) -> list[tuple[str, str]]:
        return [(self.tr(s["label"]), "") for s in self.SECTIONS]

    def switch_sub_page(self, index: int) -> None:
        if 0 <= index < len(self.SECTIONS):
            self._active_section = self.SECTIONS[index]["key"]
            self.sectionChanged.emit()

    # ------------------------------------------------------------------
    # QML properties — Navigation & Draft State
    # ------------------------------------------------------------------
    @Property("QVariantList", notify=sectionChanged)
    def sections(self) -> list[dict[str, str]]:
        # Labels are QT_TRANSLATE_NOOP-marked; re-read on a language switch.
        # The AI assistant section always shows; its switch sits at the top of it.
        return [{**section, "label": self.tr(section["label"])} for section in self.SECTIONS]

    # ------------------------------------------------------------------
    # AI assist switch (top of the AI assistant section)
    # ------------------------------------------------------------------
    def _current_local_model_manager(self) -> Any:
        provider = self._local_model_manager_provider
        if provider is not None:
            return provider()
        return self._local_model_manager

    @Property(bool, notify=aiAssistChanged)
    def aiAssistEnabled(self) -> bool:
        return self._ai_assist_enabled

    @Property(QObject, notify=externalMcpChanged)
    def externalMcp(self) -> QObject | None:
        return getattr(self, "_external_mcp_vm", None)

    def set_external_mcp(self, vm: QObject | None) -> None:
        self._external_mcp_vm = vm
        self.externalMcpChanged.emit()

    @Property(str, notify=aiAssistChanged)
    def aiAssistConfirmText(self) -> str:
        """Body of the switch-off confirmation; empty when no dialog is needed."""
        if not self._ai_assist_confirm_work:
            return ""
        return self.tr("A local model is running. Turning AI assist off stops it now and clears the current conversation. Downloaded models and saved custom device rules are kept.")

    def set_ai_assist_state(self, enabled: bool) -> None:
        """The app reports the switch state (start-up and every change)."""
        enabled = bool(enabled)
        self._ai_assist_confirm_work = []
        if enabled == self._ai_assist_enabled:
            self.aiAssistChanged.emit()
            return
        self._ai_assist_enabled = enabled
        if not enabled:
            # Switching off shut the model manager down: nothing is loaded any more.
            self._assistant_run_generation += 1
            self._assistant_watch.stop()
            self._set_assistant_run("stopped")
        self.aiAssistChanged.emit()
        self.assistantRunChanged.emit()

    @Slot(bool)
    def requestAiAssistEnabled(self, enabled: bool) -> None:
        """Switch row toggled. Switching off while a model runs asks first."""
        enabled = bool(enabled)
        if enabled == self._ai_assist_enabled:
            self.aiAssistChanged.emit()
            return
        if not enabled and self._ai_assist_running_work is not None:
            try:
                work = list(self._ai_assist_running_work() or [])
            except Exception:  # noqa: BLE001 - the check is advisory
                work = []
            if work:
                self._ai_assist_confirm_work = work
                self.aiAssistChanged.emit()
                return
        self._apply_ai_assist(enabled)

    @Slot()
    def confirmAiAssistOff(self) -> None:
        self._ai_assist_confirm_work = []
        self._apply_ai_assist(False)

    @Slot()
    def cancelAiAssistOff(self) -> None:
        self._ai_assist_confirm_work = []
        self.aiAssistChanged.emit()

    def _apply_ai_assist(self, enabled: bool) -> None:
        saver = getattr(self._controller, "set_ai_assist_enabled", None)
        if self._controller is not None and callable(saver):
            saver(enabled)
        if self._ai_assist_switch is not None:
            self._ai_assist_switch(enabled)  # the app calls set_ai_assist_state back
        else:
            self.set_ai_assist_state(enabled)

    @Property(str, notify=sectionChanged)
    def activeSection(self) -> str:
        return self._active_section

    @Property(bool, notify=settingsChanged)
    def dirty(self) -> bool:
        return self._dirty

    @Property(bool, notify=settingsChanged)
    def valid(self) -> bool:
        return self._valid

    # ------------------------------------------------------------------
    # QML properties — Storage & Interface
    # ------------------------------------------------------------------
    @Property(str, notify=settingsChanged)
    def defaultWorkspaceRoot(self) -> str:
        return self._default_workspace_root

    @defaultWorkspaceRoot.setter
    def defaultWorkspaceRoot(self, value: str) -> None:
        if self._default_workspace_root != value:
            self._default_workspace_root = value
            self._update_general(default_workspace_root=value)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def defaultExportRoot(self) -> str:
        return self._default_export_root

    @defaultExportRoot.setter
    def defaultExportRoot(self, value: str) -> None:
        if self._default_export_root != value:
            self._default_export_root = value
            self._update_general(export_root=value)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def logLocation(self) -> str:
        return self._log_location

    @logLocation.setter
    def logLocation(self, value: str) -> None:
        if self._log_location != value:
            self._log_location = value
            self._update_general(log_root=value)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def basemapLibrary(self) -> str:
        return self._basemap_library

    @basemapLibrary.setter
    def basemapLibrary(self, value: str) -> None:
        if self._basemap_library != value:
            self._basemap_library = value
            self._update_general(gps_basemap_root=value)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def language(self) -> str:
        return self._language

    @language.setter
    def language(self, value: str) -> None:
        # Accepts any spelling ("zh", "zh_CN", "en_US" …); stores AppLanguage codes.
        norm = normalize_language(value, default=normalize_language(self._language)).value
        if self._language != norm:
            self._language = norm
            if self._controller is not None:
                try:
                    self._controller.update_general(ui_language=norm)
                except TypeError:
                    self._controller.update_general(language=norm)
            else:
                self._dirty = True
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def motionMode(self) -> str:
        return self._motion_mode

    @motionMode.setter
    def motionMode(self, value: str) -> None:
        # Takes effect at once in every page; saved with the other preferences.
        mode = motion_preference.normalize_motion_mode(value)
        if self._motion_mode != mode:
            self._motion_mode = mode
            motion_preference.set_motion_mode(mode)
            self._update_general(motion_mode=mode)
            self.settingsChanged.emit()

    @Property(bool, notify=settingsChanged)
    def reduceMotion(self) -> bool:
        """Effective state (after following Windows when the mode is "system")."""
        return motion_preference.effective_reduce_motion()

    @reduceMotion.setter
    def reduceMotion(self, value: bool) -> None:
        self.motionMode = "reduce" if bool(value) else "full"

    @Property(bool, notify=settingsChanged)
    def systemReducesMotion(self) -> bool:
        return motion_preference.system_reduces_motion()

    @Slot()
    def refreshSystemMotion(self) -> None:
        """Re-read the Windows setting; called when the app becomes active."""
        before = motion_preference.system_reduces_motion()
        motion_preference.refresh_system_motion()
        if motion_preference.system_reduces_motion() != before:
            self.settingsChanged.emit()

    @Property(bool, notify=onboardingChanged)
    def onboardingEnabled(self) -> bool:
        # Applies at once like the tour store: not part of the saved preferences or dirty state.
        return onboarding_switch().enabled()

    @onboardingEnabled.setter
    def onboardingEnabled(self, value: bool) -> None:
        onboarding_switch().set_enabled(bool(value))

    # ------------------------------------------------------------------
    # QML properties — Video Decoding & External Camera
    # ------------------------------------------------------------------
    @Property(str, notify=settingsChanged)
    def decodeMode(self) -> str:
        return self._decode_mode

    @decodeMode.setter
    def decodeMode(self, value: str) -> None:
        raw = str(value or "auto").strip().lower()
        normalized = "software_only" if raw in {"software", "software_only"} else "auto"
        if self._decode_mode != normalized:
            self._decode_mode = normalized
            self._update_video(decode_mode=normalized)
            self.settingsChanged.emit()

    @Property(bool, notify=settingsChanged)
    def autoDiscoverExternalVideo(self) -> bool:
        return self._auto_discover_external_video

    @autoDiscoverExternalVideo.setter
    def autoDiscoverExternalVideo(self, value: bool) -> None:
        flag = bool(value)
        if self._auto_discover_external_video != flag:
            self._auto_discover_external_video = flag
            self._update_video(auto_discover_external_video=flag)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def externalVideoLabel(self) -> str:
        return self._external_video_label

    @externalVideoLabel.setter
    def externalVideoLabel(self, value: str) -> None:
        if self._external_video_label != value:
            self._external_video_label = value
            self._update_video(external_video_label=value)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def externalVideoNames(self) -> str:
        return self._external_video_names

    @externalVideoNames.setter
    def externalVideoNames(self, value: str) -> None:
        if self._external_video_names != value:
            self._external_video_names = value
            parsed = tuple(part.strip() for part in str(value).split(",") if part.strip())
            self._update_video(external_video_names=parsed)
            self.settingsChanged.emit()

    # ------------------------------------------------------------------
    # QML properties — Sync Defaults
    # ------------------------------------------------------------------
    @Property(str, notify=settingsChanged)
    def syncMappingPhase(self) -> str:
        return self._sync_mapping_phase

    @syncMappingPhase.setter
    def syncMappingPhase(self, value: str) -> None:
        phase = str(value or "P0").strip().upper()
        if self._sync_mapping_phase != phase:
            self._sync_mapping_phase = phase
            self._update_sync(mapping_phase=phase)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def syncMappingMode(self) -> str:
        return self._sync_mapping_mode

    @syncMappingMode.setter
    def syncMappingMode(self, value: str) -> None:
        mode = str(value or SYNC_DEFAULT_MAPPING_MODE).strip()
        if self._sync_mapping_mode != mode:
            self._sync_mapping_mode = mode
            self._update_sync(mapping_mode=mode)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def syncOutputProfile(self) -> str:
        return self._sync_output_profile

    @syncOutputProfile.setter
    def syncOutputProfile(self, value: str) -> None:
        prof = str(value or "preview").strip()
        if self._sync_output_profile != prof:
            self._sync_output_profile = prof
            self._update_sync(mapping_output_profile=prof)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def syncRansacThreshold(self) -> str:
        return self._sync_ransac_threshold

    @syncRansacThreshold.setter
    def syncRansacThreshold(self, value: str) -> None:
        text = str(value or "").strip()
        if self._sync_ransac_threshold != text:
            self._sync_ransac_threshold = text
            try:
                num = float(text)
                self._update_sync(local_homography_ransac_threshold_norm=num)
            except ValueError:
                pass
            self.settingsChanged.emit()

    @Property(int, notify=settingsChanged)
    def syncMast3rInputSize(self) -> int:
        return self._sync_mast3r_input_size

    @syncMast3rInputSize.setter
    def syncMast3rInputSize(self, value: int) -> None:
        size = int(value)
        if size not in SYNC_MAST3R_INPUT_SIZES:
            return
        if self._sync_mast3r_input_size != size:
            self._sync_mast3r_input_size = size
            self._update_sync(mast3r_input_size=size)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def syncMast3rPrecision(self) -> str:
        return self._sync_mast3r_precision

    @syncMast3rPrecision.setter
    def syncMast3rPrecision(self, value: str) -> None:
        precision = str(value or "").strip().lower()
        if precision not in SYNC_MAST3R_PRECISIONS:
            return
        if self._sync_mast3r_precision != precision:
            self._sync_mast3r_precision = precision
            self._update_sync(mast3r_precision=precision)
            self.settingsChanged.emit()

    # ------------------------------------------------------------------
    # QML properties — AOI Mapping Defaults
    # ------------------------------------------------------------------
    @Property(str, notify=settingsChanged)
    def aoiCoverageMode(self) -> str:
        return self._aoi_coverage_mode

    @aoiCoverageMode.setter
    def aoiCoverageMode(self, value: str) -> None:
        mode = str(value or AOI_DEFAULT_COVERAGE_MODE).strip().lower()
        if self._aoi_coverage_mode != mode:
            self._aoi_coverage_mode = mode
            self._update_aoi(coverage_mode=mode)
            self.settingsChanged.emit()

    @Property(int, notify=settingsChanged)
    def aoiShortlistMax(self) -> int:
        return self._aoi_shortlist_max

    @aoiShortlistMax.setter
    def aoiShortlistMax(self, value: int) -> None:
        count = max(1, int(value))
        if self._aoi_shortlist_max != count:
            self._aoi_shortlist_max = count
            self._update_aoi(spatial_shortlist_max_per_frame=count)
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def aoiScoreMin(self) -> str:
        return self._aoi_score_min

    @aoiScoreMin.setter
    def aoiScoreMin(self, value: str) -> None:
        text = str(value or "").strip()
        if self._aoi_score_min != text:
            self._aoi_score_min = text
            try:
                num = float(text)
                self._update_aoi(matched_score_minimum=num)
            except ValueError:
                pass
            self.settingsChanged.emit()

    @Property(str, notify=settingsChanged)
    def aoiMarginMin(self) -> str:
        return self._aoi_margin_min

    @aoiMarginMin.setter
    def aoiMarginMin(self, value: str) -> None:
        text = str(value or "").strip()
        if self._aoi_margin_min != text:
            self._aoi_margin_min = text
            try:
                num = float(text)
                self._update_aoi(matched_margin_minimum=num)
            except ValueError:
                pass
            self.settingsChanged.emit()

    # ------------------------------------------------------------------
    # QML properties — Hardware
    # ------------------------------------------------------------------
    @Property(bool, notify=hardwareChanged)
    def cudaAvailable(self) -> bool:
        return self._cuda_available

    @Property(str, notify=hardwareChanged)
    def gpuTier(self) -> str:
        return self._gpu_tier

    @Property(bool, notify=hardwareChanged)
    def hardwareRefreshing(self) -> bool:
        return self._hardware_refreshing

    @Property(str, notify=hardwareChanged)
    def hardwareSummary(self) -> str:
        return self._hardware_summary

    @Property(str, notify=hardwareChanged)
    def hardwareProbedAt(self) -> str:
        return self._hardware_probed_at

    @Property("QVariantList", notify=hardwareChanged)
    def hardwareItems(self) -> list[dict[str, str]]:
        return self._hardware_items

    # ------------------------------------------------------------------
    # QML properties — Model Checkpoints & Third-Party Libraries
    # ------------------------------------------------------------------
    def _catalog_entries(self) -> list[Any]:
        if self._model_import_catalog_loader is not None:
            try:
                return list(self._model_import_catalog_loader() or ())
            except Exception:
                return []
        if self._model_import_port is not None and hasattr(
            self._model_import_port, "load_catalog"
        ):
            try:
                return list(self._model_import_port.load_catalog() or ())
            except Exception:
                return []
        return []

    def _resolved_download_root_and_mode(self) -> tuple[str, str]:
        if self._model_import_port is not None and hasattr(
            self._model_import_port, "default_download_root"
        ):
            try:
                root, mode = self._model_import_port.default_download_root(
                    self._download_root
                )
                return str(root), str(mode)
            except Exception:
                pass
        if self._download_root:
            return self._download_root, "custom"
        return str(self._engine_storage_path or "software"), "source_repo"

    @Property(str, notify=modelsChanged)
    def downloadRoot(self) -> str:
        root, _ = self._resolved_download_root_and_mode()
        return root

    @Property(str, notify=modelsChanged)
    def downloadRootMode(self) -> str:
        _, mode = self._resolved_download_root_and_mode()
        if mode == "custom":
            return self.tr("Custom folder")
        if mode == "exe_install_dir":
            return self.tr("Install folder")
        if mode == "user_fallback":
            return self.tr("User folder (install dir read-only)")
        return self.tr("Source repository")

    @Property("QVariantList", notify=modelsChanged)
    def modelCheckpoints(self) -> list[dict[str, Any]]:
        entries = self._catalog_entries()
        if entries:
            rows: list[dict[str, Any]] = []
            for entry in entries:
                key = str(getattr(entry, "asset_key", "") or "")
                link = self._model_links.get(key)
                linked_path = str(getattr(link, "path", "") or "").strip() if link else ""
                verified = bool(getattr(link, "sha256_verified", False)) if link else False
                default_path = getattr(entry, "default_path", None)
                default_exists = bool(default_path and Path(default_path).is_file())
                optional = bool(getattr(entry, "optional", False))
                downloadable = bool(
                    getattr(entry, "downloadable", bool(getattr(entry, "download_url", "")))
                )
                missing = False
                if linked_path and verified:
                    status = self.tr("Linked")
                    tone = "success"
                    location = linked_path
                elif default_exists:
                    status = self.tr("Default")
                    tone = "info"
                    location = str(default_path)
                else:
                    missing = True
                    status = self.tr("Optional (not enabled)") if optional else self.tr("Missing")
                    tone = "neutral"
                    location = str(getattr(entry, "relative_path", ""))
                size_mb = float(getattr(entry, "size_bytes", 0) or 0) / (1024.0 * 1024.0)
                sha = str(getattr(entry, "sha256", "") or "")
                rows.append(
                    {
                        "asset_key": key,
                        "component": str(getattr(entry, "component", key)),
                        "relative_path": str(getattr(entry, "relative_path", "")),
                        "location": location,
                        "size_mb": f"{size_mb:.1f} MB",
                        "sha256_short": f"{sha[:12]}…" if sha else "—",
                        "license": str(getattr(entry, "license", "")),
                        "note": str(getattr(entry, "note", "")),
                        "status": status,
                        "tone": tone,
                        "linked": bool(linked_path),
                        "missing": missing,
                        "downloadable": downloadable,
                        "optional": optional,
                        "download_url": str(getattr(entry, "download_url", "") or ""),
                        "upstream_repo_url": str(getattr(entry, "upstream_repo_url", "") or ""),
                        "commercial_use_allowed": bool(
                            getattr(entry, "commercial_use_allowed", False)
                        ),
                        "redistribution_allowed": bool(
                            getattr(entry, "redistribution_allowed", True)
                        ),
                        "require_explicit_consent": bool(
                            getattr(entry, "require_explicit_consent", True)
                        ),
                        "license_summary": str(getattr(entry, "license_summary", "") or ""),
                        "license_links": _link_rows(getattr(entry, "license_links", ()) or ()),
                        "size_bytes": int(getattr(entry, "size_bytes", 0) or 0),
                        "sha256": sha,
                    }
                )
            return rows

        rows = []
        for item in _DEFAULT_MODEL_CHECKPOINTS:
            key = item["asset_key"]
            link = self._model_links.get(key)
            linked_path = str(getattr(link, "path", "") or "").strip() if link else ""
            optional = bool(item.get("optional", False))
            downloadable = bool(item.get("downloadable", bool(item.get("download_url"))))
            status = self.tr("Linked") if linked_path else self.tr("Missing")
            tone = "success" if linked_path else "neutral"
            rows.append(
                {
                    **item,
                    "license_summary": str(item.get("license_summary", "")),
                    "license_links": _link_rows(item.get("license_links", ())),
                    "note": self.tr(item["note"]),
                    "location": linked_path or item["relative_path"],
                    "status": status,
                    "tone": tone,
                    "linked": bool(linked_path),
                    "missing": not bool(linked_path),
                    "downloadable": downloadable,
                    "optional": optional,
                }
            )
        return rows

    def _third_party_row(self, entry: Any) -> dict[str, Any]:
        """One library row for a Core entry, with its installed state."""
        comp_id = str(getattr(entry, "component_id", "") or "")
        link = self._third_party_links.get(comp_id)
        linked_root = str(getattr(link, "path", "") or "").strip() if link else None
        st = self._model_import_port.check_third_party_status(
            entry, linked_root=linked_root
        )
        present = bool(getattr(st, "present", False))
        resolved = getattr(st, "resolved_path", None)
        rev = str(getattr(entry, "revision", "") or "")
        return {
            "component_id": comp_id,
            "item_key": f"third_party:{comp_id}",
            "name": str(getattr(entry, "name", comp_id)),
            "revision": rev,
            "revision_short": rev[:10] if rev else "—",
            "relative_root": str(getattr(entry, "relative_root", "")),
            "location": str(resolved) if present and resolved else str(getattr(entry, "relative_root", "")),
            "license": str(getattr(entry, "license", "")),
            "download_url": str(getattr(entry, "primary_download_url", "")),
            "upstream_repo_url": str(getattr(entry, "upstream_repo_url", "")),
            "license_summary": str(getattr(entry, "license_summary", "")),
            "license_links": _link_rows(getattr(entry, "license_links", ()) or ()),
            "delivery": str(getattr(entry, "delivery", "source_archive") or "source_archive"),
            "size_bytes": sum(
                int(getattr(part, "size_bytes", 0) or 0)
                for part in getattr(entry, "parts", ())
            ),
            "sha256": "",
            "commercial_use_allowed": bool(
                getattr(entry, "commercial_use_allowed", False)
            ),
            "redistribution_allowed": bool(
                getattr(entry, "redistribution_allowed", True)
            ),
            "require_explicit_consent": bool(
                getattr(entry, "require_explicit_consent", True)
            ),
            "note": str(getattr(entry, "note", "")),
            "present": present,
            "installed_build": str(getattr(st, "installed_build", "") or ""),
            "restart_needed": bool(getattr(st, "pending_restart", False)),
            "status": self.tr("Ready") if present else self.tr("Missing"),
            "tone": "success" if present else "neutral",
        }

    def _apply_pytorch_advice(self, row: dict[str, Any], entry: Any) -> None:
        """Say which PyTorch build fits this computer and what to do next."""
        row["restart_needed"] = bool(row["restart_needed"] or self._pytorch_restart_needed)
        installed = str(row["installed_build"])
        listed = "cpu" if str(getattr(entry, "revision", "")).endswith("+cpu") else "cuda"
        if row["present"] and installed and installed != listed:
            # Shows what is installed; "name" stays the build that a download gets.
            row["display_name"] = "PyTorch (CUDA)" if installed == "cuda" else "PyTorch (CPU)"
            row["revision_short"] = ""
        if row["restart_needed"] and row["present"]:
            row["hint"] = self.tr("Restart HMET to use the new PyTorch.")
            row["status"] = self.tr("Restart needed")
            row["tone"] = "warning"
            return
        choose_build = getattr(self._model_import_port, "pytorch_build_choice", None)
        try:
            choice = choose_build() if callable(choose_build) else None
        except Exception:
            choice = None
        if choice is None:
            return
        if (str(getattr(choice, "variant", "")) == "cpu") != (listed == "cpu"):
            # A background check changed the choice while this list was built.
            # The list is rebuilt when the check ends; offer nothing until then.
            row["needs_driver"] = True
            return
        reason = str(getattr(choice, "reason", "") or "")
        gpu = str(getattr(choice, "gpu_name", "") or "") or self.tr("NVIDIA GPU")
        if reason in ("driver_outdated", "driver_missing"):
            if reason == "driver_outdated":
                row["hint"] = self.tr(
                    "{gpu}: NVIDIA driver {driver} is too old for the GPU build. "
                    "Update to {required} or newer, then check again."
                ).format(
                    gpu=gpu,
                    driver=str(getattr(choice, "driver", "") or ""),
                    required=int(getattr(choice, "required_driver", 0) or 0),
                )
            else:
                row["hint"] = self.tr(
                    "{gpu} found, but its driver is missing or not working. "
                    "Install the NVIDIA driver, then check again."
                ).format(gpu=gpu)
            row["needs_driver"] = True
            row["status"] = self.tr("Driver needed")
            row["tone"] = "warning"
            if not row["present"]:
                row["can_use_cpu"] = True
                row["display_name"] = "PyTorch"
                row["revision_short"] = ""
            return
        if reason == "cuda" and row["present"] and installed == "cpu":
            row["replace_with_cuda"] = True
            row["hint"] = self.tr(
                "The CPU build is installed, but this computer can use the GPU build."
            )
            row["status"] = self.tr("CPU build")
            row["tone"] = "warning"
            return
        if installed == "cuda":
            return
        if reason == "unsupported_gpu":
            row["hint"] = self.tr(
                "{gpu} does not support the GPU build, so the CPU build is used. "
                "Video sync and AOI mapping may be very slow or may not run."
            ).format(gpu=gpu)
        elif reason == "no_gpu":
            row["hint"] = self.tr(
                "No NVIDIA GPU was found, so the CPU build is used. "
                "Video sync and AOI mapping may be very slow or may not run."
            )

    @Property("QVariantList", notify=modelsChanged)
    def thirdPartySources(self) -> list[dict[str, Any]]:
        if self._model_import_port is not None and hasattr(
            self._model_import_port, "list_third_party_sources"
        ):
            try:
                entries = list(self._model_import_port.list_third_party_sources() or ())
            except Exception:
                entries = []
            if entries:
                rows: list[dict[str, Any]] = []
                for entry in entries:
                    row = self._third_party_row(entry)
                    if row["component_id"] == "pytorch":
                        self._apply_pytorch_advice(row, entry)
                    rows.append(row)
                return rows

        rows = []
        for item in _DEFAULT_THIRD_PARTY_SOURCES:
            comp_id = item["component_id"]
            link = self._third_party_links.get(comp_id)
            linked_root = str(getattr(link, "path", "") or "").strip() if link else ""
            present = bool(linked_root)
            rows.append(
                {
                    **item,
                    "license_summary": str(item.get("license_summary", "")),
                    "license_links": _link_rows(item.get("license_links", ())),
                    "item_key": f"third_party:{comp_id}",
                    "revision_short": item["revision"][:10],
                    "note": self.tr(item["note"]),
                    "location": linked_root or item["relative_root"],
                    "present": present,
                    "status": self.tr("Ready") if present else self.tr("Missing"),
                    "tone": "success" if present else "neutral",
                }
            )
        return rows

    @Property(str, notify=downloadProgressChanged)
    def modelScanStatus(self) -> str:
        return self._model_scan_status

    @Property(bool, notify=modelsChanged)
    def modelScanBusy(self) -> bool:
        return self._model_scan_busy

    @Property(bool, notify=modelsChanged)
    def downloadBusy(self) -> bool:
        return self._download_busy()

    @Property(str, notify=downloadProgressChanged)
    def activeDownloadKey(self) -> str:
        return self._active_download_key

    @Property(float, notify=downloadProgressChanged)
    def activeDownloadProgress(self) -> float:
        return self._active_download_progress

    @Property(str, notify=downloadProgressChanged)
    def activeDownloadText(self) -> str:
        return self._active_download_text

    @Property(int, notify=modelsChanged)
    def missingDownloadCount(self) -> int:
        return len(self._missing_download_rows())

    @Property(bool, notify=downloadQueueChanged)
    def downloadQueueActive(self) -> bool:
        return self._queue_active()

    @Property("QVariantMap", notify=downloadQueueChanged)
    def downloadQueueStates(self) -> dict[str, str]:
        if self._download_queue is None:
            return {}
        return {item.key: item.state for item in self._download_queue.items()}

    @Property(bool, notify=networkCheckChanged)
    def networkCheckBusy(self) -> bool:
        return self._network_check_busy

    @Property("QVariantMap", notify=networkCheckChanged)
    def networkCheckResult(self) -> dict[str, Any]:
        return self._network_check_result

    @Property(str, notify=networkCheckChanged)
    def networkHint(self) -> str:
        return self._network_hint

    @Property(bool, notify=downloadDialogChanged)
    def downloadDialogOpen(self) -> bool:
        return self._download_dialog_open

    @Property(bool, notify=downloadDialogChanged)
    def downloadDialogSingle(self) -> bool:
        return self._download_dialog_single

    @Property("QVariantList", notify=downloadDialogChanged)
    def downloadDialogItems(self) -> list[dict[str, Any]]:
        return list(self._download_dialog_items)

    @Property(str, notify=downloadDestinationChanged)
    def downloadDialogDestination(self) -> str:
        return self._download_dialog_destination

    @Property(str, notify=downloadDestinationChanged)
    def downloadDialogFreeText(self) -> str:
        return self._download_dialog_free_text


    # ------------------------------------------------------------------
    # QML properties — About Sub-Page
    # ------------------------------------------------------------------
    @Property("QVariantMap", notify=aboutChanged)
    def aboutSoftware(self) -> dict[str, Any]:
        core = self._about_core()
        native_avail = bool(core.get("native_available", False))
        return {
            "appName": "HMET Analyzer",
            "appVersion": app_version_display(with_v=True),
            "releaseDate": APP_RELEASE_DATE,
            "engineName": str(core.get("engine_name", "HeadGaze Engine v01")),
            "engineVersion": f"v{core.get('package_version', '1.0.0')} · API {core.get('api_version', 'v1')}",
            "nativeAvailable": native_avail,
            "nativeStatus": "Active (Rust PyO3)" if native_avail else "NumPy Fallback",
            "nativeVersion": str(core.get("native_version", "NumPy reference fallback")),
            "license": "PolyForm Noncommercial 1.0.0",
            "repositoryUrl": "https://github.com/Tsehao/HMETAnalyzer",
            "author": "Tsehao Huang",
        }

    @Property("QVariantList", notify=aboutChanged)
    def aboutSchemas(self) -> list[dict[str, str]]:
        return list(self._about_core().get("schemas", ()))

    @Property("QVariantList", notify=aboutChanged)
    def aboutRuntimeEnv(self) -> list[dict[str, str]]:
        hw = {item["label"]: item for item in self._hardware_items}
        torch_hw = hw.get("PyTorch Runtime") or hw.get("PyTorch")
        cuda_hw = hw.get("CUDA Runtime") or hw.get("CUDA runtime")
        ffmpeg_hw = hw.get("FFmpeg")

        torch_val = (
            torch_hw["value"]
            if torch_hw and "Not inspected" not in torch_hw["value"]
            else (_pkg_version("torch") or self.tr("Not installed"))
        )
        cuda_val = (
            cuda_hw["value"]
            if cuda_hw
            else (self.tr("Available") if self._cuda_available else (self.tr("CUDA build, not probed") if "+cu" in torch_val else self.tr("CPU / Not probed")))
        )
        ffmpeg_val = (
            ffmpeg_hw["value"]
            if ffmpeg_hw and "Not probed" not in ffmpeg_hw["value"]
            else (shutil.which("ffmpeg") or self.tr("Not in PATH (bundled/user)"))
        )
        return [
            {"label": "Python", "value": f"{platform.python_version()} ({platform.python_implementation()})"},
            {"label": "PySide6 / Qt", "value": f"PySide6 {PySide6.__version__} · Qt {qVersion()}"},
            {"label": "PyTorch", "value": torch_val},
            {"label": "CUDA", "value": cuda_val},
            {"label": "FFmpeg", "value": ffmpeg_val},
            {"label": self.tr("Operating System"), "value": _os_display_name()},
        ]

    @Property("QVariantList", notify=aboutChanged)
    def aboutDeviceAdapters(self) -> list[dict[str, str]]:
        return list(self._about_core().get("device_adapters", ()))

    @Property("QVariantList", notify=aboutChanged)
    def aboutPreprocessingMethods(self) -> list[dict[str, str]]:
        return list(self._about_core().get("preprocessing_methods", ()))

    @Property("QVariantList", notify=aboutChanged)
    def aboutEventDetectors(self) -> list[dict[str, str]]:
        # Core still registers the 2D (pixel) I-VT so old runs open, but the app no longer
        # offers it; Core also reports the vendor converter twice (registry entry plus the
        # detailed one). Show what a user can run, once each.
        rows = [
            dict(item) for item in self._about_core().get("event_detectors", ())
            if str(item.get("id", "")) not in _HIDDEN_ABOUT_DETECTORS
        ]
        if any(row.get("id") == "vendor_native_converter" for row in rows):
            rows = [row for row in rows if row.get("id") != "vendor"]
        return rows

    @Property("QVariantList", notify=aboutChanged)
    def aboutVisionSyncModels(self) -> list[dict[str, str]]:
        return [{**item, "role": self.tr(item["role"])} for item in _VISION_SYNC_MODELS]

    @Property("QVariantList", notify=aboutChanged)
    def aboutVisionAoiModels(self) -> list[dict[str, str]]:
        yolo_entries: list[dict[str, str]] = []
        for item in self._about_core().get("pretrained_yolo_models", ()):
            yolo_entries.append(
                {
                    "name": f"{item.get('name', 'Pretrained YOLO')} ({item.get('id', '')})",
                    "arch": f"Ultralytics YOLO ({item.get('task', 'detect')})",
                    "revision": f"rev {item.get('revision', 'main')}",
                    "checkpoint": str(item.get("checkpoint", "")),
                    "role": str(item.get("classes", "Semantic driving AOI detection")),
                    "license": "AGPL-3.0 / BDD100K",
                }
            )
        return [
            {**item, "role": self.tr(item["role"]), "checkpoint": self.tr(item["checkpoint"])}
            for item in _VISION_AOI_BASE_MODELS
        ] + yolo_entries

    @Property(str, notify=aboutChanged)
    def citationFormat(self) -> str:
        return self._citation_format

    @Property(str, notify=aboutChanged)
    def citationText(self) -> str:
        return _BIBTEX_CITATION if self._citation_format == "bibtex" else _APA_CITATION

    @Property(bool, notify=aboutChanged)
    def citationCopied(self) -> bool:
        return self._citation_copied

    @Property(bool, notify=aboutChanged)
    def noticeModalOpen(self) -> bool:
        return self._notice_modal_open

    @Property(str, notify=aboutChanged)
    def noticeDocumentTitle(self) -> str:
        return self._notice_document_title

    @Property(str, notify=aboutChanged)
    def noticeDocumentText(self) -> str:
        return self._notice_document_text

    # ------------------------------------------------------------------
    # QML properties — Feedback Sub-Page
    # ------------------------------------------------------------------
    def _resolved_log_dir(self) -> Path:
        custom = str(self._log_location or "").strip()
        if custom:
            return Path(custom).expanduser()
        return default_log_dir()

    @Property(str, constant=True)
    def feedbackUrl(self) -> str:
        return _FEEDBACK_SURVEY_URL

    @Property(str, constant=True)
    def feedbackQrUrl(self) -> str:
        qr_path = _ASSETS_DIR / "feedback_qr.png"
        return QUrl.fromLocalFile(str(qr_path)).toString() if qr_path.is_file() else ""

    @Property(bool, notify=feedbackChanged)
    def feedbackLinkCopied(self) -> bool:
        return self._feedback_link_copied

    @Property(str, notify=settingsChanged)
    def resolvedLogFolder(self) -> str:
        return str(self._resolved_log_dir())

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(str)
    def selectSection(self, key: str) -> None:
        if self._active_section != key:
            self._active_section = key
            if self._feedback_link_copied:
                self._feedback_link_copied = False
                self.feedbackChanged.emit()
            self.sectionChanged.emit()

    @Slot()
    def browseWorkspaceRoot(self) -> None:
        d = QFileDialog.getExistingDirectory(
            None, self.tr("Select Default Project Location"), self._default_workspace_root or ""
        )
        if d:
            self.defaultWorkspaceRoot = d

    @Slot()
    def browseExportRoot(self) -> None:
        d = QFileDialog.getExistingDirectory(
            None, self.tr("Select Default Export Location"), self._default_export_root or ""
        )
        if d:
            self.defaultExportRoot = d

    @Slot()
    def browseLogLocation(self) -> None:
        d = QFileDialog.getExistingDirectory(
            None, self.tr("Select Log Location"), self._log_location or ""
        )
        if d:
            self.logLocation = d

    # -- Imported GPS basemaps -------------------------------------------------
    @Property("QVariantList", notify=basemapsChanged)
    def basemapItems(self) -> list:
        return list(self._basemap_items)

    @Property(bool, notify=basemapsChanged)
    def basemapBusy(self) -> bool:
        return self._basemap_busy

    @Property(str, notify=basemapsChanged)
    def basemapStatus(self) -> str:
        return self._basemap_status

    @Property(bool, notify=basemapsChanged)
    def basemapStatusError(self) -> bool:
        return self._basemap_status_error

    @Property(float, notify=basemapsChanged)
    def basemapProgress(self) -> float:
        return self._basemap_progress

    @Property(str, constant=True)
    def basemapFolder(self) -> str:
        return str(managed_basemap_directory())

    def _basemap_reason_text(self, reason: str) -> str:
        texts = {
            "not_mbtiles": self.tr("not an MBTiles file"),
            "vector": self.tr("vector tiles are not supported; use a raster (PNG/JPEG/WebP) MBTiles file"),
            "format": self.tr("unsupported tile format"),
            "empty": self.tr("the file has no tiles"),
            "unreadable": self.tr("the file cannot be read"),
            "missing": self.tr("the file no longer exists"),
            "cancelled": self.tr("cancelled"),
            "disk": self.tr("not enough disk space or the folder cannot be written"),
        }
        return texts.get(reason, reason)

    @staticmethod
    def _basemap_row(info: Any) -> dict[str, Any]:
        bounds = info.bounds
        area = (
            f"{bounds[1]:.2f}°–{bounds[3]:.2f}° N, {bounds[0]:.2f}°–{bounds[2]:.2f}° E"
            if bounds
            else ""
        )
        size_mb = info.size_bytes / (1024 * 1024)
        size = f"{size_mb / 1024:.1f} GB" if size_mb >= 1024 else f"{size_mb:.0f} MB"
        return {
            "fileName": info.file_name,
            "name": info.name,
            "mapType": info.map_type,
            "zoom": f"z{info.min_zoom}–{info.max_zoom}",
            "area": area,
            "size": size,
        }

    @Slot()
    def refreshBasemaps(self) -> None:
        if self._basemap_busy:
            return
        self._basemap_items = [
            self._basemap_row(info) for info in basemap_library.list_basemaps(managed_basemap_directory())
        ]
        self.basemapsChanged.emit()

    @Slot()
    def importBasemaps(self) -> None:
        """Pick MBTiles files and copy them into the app's basemap folder in the background."""
        if self._basemap_busy:
            return
        files, _ = QFileDialog.getOpenFileNames(
            None,
            self.tr("Import GPS basemap files"),
            "",
            self.tr("MBTiles basemaps (*.mbtiles)"),
        )
        if not files:
            return
        folder = managed_basemap_directory()
        self._basemap_busy = True
        self._basemap_progress = 0.0
        self._basemap_status = self.tr("Importing…")
        self._basemap_status_error = False
        self.basemapsChanged.emit()

        def work() -> None:
            imported: list[Any] = []
            failed: list[tuple[str, str]] = []
            for path in files:
                name = Path(path).name
                try:
                    imported.append(
                        basemap_library.import_basemap(
                            path,
                            folder,
                            progress=lambda done, total, n=name: self._basemapImportProgress.emit(n, done, total),
                        )
                    )
                except basemap_library.BasemapError as error:
                    failed.append((name, error.reason))
                except OSError:
                    failed.append((name, "disk"))
            self._basemapImportDone.emit(imported, failed)

        threading.Thread(target=work, name="hmet-basemap-import", daemon=True).start()

    def _on_basemap_import_progress(self, name: str, done: int, total: int) -> None:
        self._basemap_progress = (done / total) if total else 0.0
        self._basemap_status = self.tr("Importing {name}… {percent}%").format(
            name=name, percent=int(self._basemap_progress * 100)
        )
        self.basemapsChanged.emit()

    def _on_basemap_import_done(self, imported: Any, failed: Any) -> None:
        self._basemap_busy = False
        self._basemap_progress = 0.0
        parts: list[str] = []
        if imported:
            parts.append(self.tr("Imported {count} basemap(s).").format(count=len(imported)))
        for name, reason in failed or ():
            parts.append(
                self.tr("{name} was not imported: {reason}.").format(
                    name=name, reason=self._basemap_reason_text(str(reason))
                )
            )
        self._basemap_status = " ".join(parts)
        self._basemap_status_error = bool(failed)
        self.refreshBasemaps()

    @Slot(str)
    def removeBasemap(self, file_name: str) -> None:
        if self._basemap_busy:
            return
        try:
            removed = basemap_library.remove_basemap(managed_basemap_directory(), file_name)
        except OSError:
            removed = False
        if removed:
            self._basemap_status = self.tr("Removed {name}.").format(name=file_name)
            self._basemap_status_error = False
        else:
            self._basemap_status = self.tr(
                "{name} could not be removed. Close the GPS Epoch page if it is showing this map, then try again."
            ).format(name=file_name)
            self._basemap_status_error = True
        self.refreshBasemaps()

    @Slot(str, str)
    def setBasemapType(self, file_name: str, map_type: str) -> None:
        if self._basemap_busy:
            return
        try:
            basemap_library.set_map_type(managed_basemap_directory(), file_name, map_type)
        except (basemap_library.BasemapError, OSError):
            self._basemap_status = self.tr(
                "{name} could not be changed. Close the GPS Epoch page if it is showing this map, then try again."
            ).format(name=file_name)
            self._basemap_status_error = True
        self.refreshBasemaps()

    @Slot()
    def openBasemapFolder(self) -> None:
        folder = managed_basemap_directory()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot()
    def browseBasemapLibrary(self) -> None:
        d = QFileDialog.getExistingDirectory(
            None, self.tr("Select GPS Basemap Library"), self._basemap_library or ""
        )
        if d:
            self.basemapLibrary = d

    @Slot()
    def refreshHardware(self) -> None:
        if self._start_hardware_refresh(notify=True):
            return
        self.set_demo_hardware_snapshot(probed_at=self.tr("Refreshed just now (Sandbox)"))
        self.set_notice(self.tr("Hardware snapshot refreshed"))

    @Slot()
    def browseAndScanModelFolder(self) -> None:
        if self._download_busy():
            return
        folder = QFileDialog.getExistingDirectory(
            None, self.tr("Select Model Checkpoints Folder"), self._default_workspace_root or ""
        )
        if not folder:
            return
        if self._controller is not None and hasattr(self._controller, "scan_model_folder"):
            self._controller.scan_model_folder(folder)
            return
        self._model_scan_status = self.tr("Sandbox scan finished on {folder}: 10 checkpoints indexed.").format(folder=folder)
        self.downloadProgressChanged.emit()
        self.modelsChanged.emit()
        self.set_notice(self.tr("Model folder scanned"))

    @Slot(str)
    def browseAndVerifyModelAsset(self, asset_key: str) -> None:
        if self._download_busy():
            return
        file_path, _ = QFileDialog.getOpenFileName(
            None,
            self.tr("Select Checkpoint for {asset_key}").format(asset_key=asset_key),
            self._default_workspace_root or "",
            self.tr("Model Checkpoints (*.pt *.pth *.onnx *.safetensors);;All Files (*.*)"),
        )
        if not file_path:
            return
        if self._controller is not None and hasattr(self._controller, "verify_model_asset"):
            entries = self._model_import_catalog_loader() if self._model_import_catalog_loader else ()
            entry = next((e for e in entries if getattr(e, "asset_key", "") == asset_key), None)
            if entry is not None:
                self._controller.verify_model_asset(entry, file_path)
                return
        self._model_links[asset_key] = type(self.tr("Link"), (), {"path": file_path, "sha256_verified": True})()
        self._model_scan_status = self.tr("Linked {asset_key} -> {file_path}").format(asset_key=asset_key, file_path=file_path)
        self._dirty = True
        self.downloadProgressChanged.emit()
        self.modelsChanged.emit()
        self.settingsChanged.emit()

    @Slot(str)
    def clearModelLink(self, asset_key: str) -> None:
        if self._download_busy():
            return
        if self._controller is not None and hasattr(self._controller, "clear_model_link"):
            self._controller.clear_model_link(asset_key)
            return
        if asset_key in self._model_links:
            del self._model_links[asset_key]
            self._model_scan_status = self.tr("Cleared link for {asset_key}.").format(asset_key=asset_key)
            self._dirty = True
            self.downloadProgressChanged.emit()
            self.modelsChanged.emit()
            self.settingsChanged.emit()

    @Slot()
    def browseModelDownloadRoot(self) -> None:
        if self._download_busy():
            return
        current, _ = self._resolved_download_root_and_mode()
        folder = QFileDialog.getExistingDirectory(
            None, self.tr("Select Model & Dependency Download Folder"), current
        )
        if not folder:
            return
        resolved = str(Path(folder).expanduser().resolve())
        self._download_root = resolved
        self._download_root_edited = True
        if self._controller is not None and hasattr(
            self._controller, "set_model_download_root"
        ):
            self._controller.set_model_download_root(resolved)
        if self._download_dialog_open:
            self._refresh_dialog_destination()
        self.modelsChanged.emit()

    @staticmethod
    def _disk_free_line(dest_path: str) -> str:
        probe = Path(dest_path)
        while not probe.exists():
            parent = probe.parent
            if parent == probe:
                break
            probe = parent
        try:
            free_gib = shutil.disk_usage(probe).free / (1024.0 ** 3)
            return f"{free_gib:.1f} GB"
        except OSError:
            return "—"

    # -- batch download dialog ---------------------------------------------
    def _missing_download_rows(self) -> list[tuple[str, str, dict[str, Any]]]:
        """Downloadable items that are still missing, as (item key, group, row).

        XMem is not downloadable and is never listed.
        """
        found: list[tuple[str, str, dict[str, Any]]] = []
        for row in self.modelCheckpoints:
            if row.get("missing") and row.get("downloadable") and row.get("download_url"):
                found.append((str(row.get("asset_key", "")), "model", row))
        for row in self.thirdPartySources:
            # Never pick the CPU build silently while the GPU only needs a driver.
            if row.get("needs_driver"):
                continue
            if not row.get("present") and row.get("download_url"):
                found.append((str(row.get("item_key", "")), "library", row))
        return found

    def _download_source(self, group: str, item_key: str, revision: str = "") -> Any:
        """Catalogue entry (or sandbox row) behind one item, captured when the dialog opens."""
        if group == "model" and item_key.startswith("llm:"):
            entry = next((e for e in self._llm_catalog() if f"llm:{e.key}" == item_key), None)
            return self._llm_asset(entry, self._llm_source())
        if group == "model":
            entry = next(
                (e for e in self._catalog_entries() if str(getattr(e, "asset_key", "")) == item_key),
                None,
            )
            if entry is not None:
                return entry
            return next(
                (dict(item) for item in _DEFAULT_MODEL_CHECKPOINTS if item["asset_key"] == item_key),
                None,
            )
        component_id = item_key.split(":", 1)[1] if ":" in item_key else item_key
        if self._model_import_port is not None and hasattr(self._model_import_port, "get_third_party_source"):
            try:
                entry = self._model_import_port.get_third_party_source(component_id, revision=revision)
            except Exception:
                entry = None
            if entry is not None:
                return entry
        return next(
            (dict(item) for item in _DEFAULT_THIRD_PARTY_SOURCES if item["component_id"] == component_id),
            None,
        )

    def _dialog_item(self, group: str, row: dict[str, Any]) -> dict[str, Any]:
        """One dialog card: English terms are kept for the consent record, the rest is translated."""
        key = str(row.get("asset_key") if group == "model" else (row.get("item_key") or ""))
        entry_name = str(row.get("component") if group == "model" else (row.get("name") or key))
        english_name = catalogue.card_name(key, entry_name)
        commercial_ok = bool(row.get("commercial_use_allowed", False))
        redistribution_ok = bool(row.get("redistribution_allowed", True))
        restrictions_en = catalogue.restriction_labels(commercial_ok, redistribution_ok)
        size_bytes = int(row.get("size_bytes") or 0)
        url = str(row.get("download_url") or "")
        upstream = str(row.get("upstream_repo_url") or "")
        summary_en = str(row.get("license_summary") or "")
        license_name = str(row.get("license") or "")
        links_en = [
            (str(link.get("label", "")), str(link.get("url", "")))
            for link in (row.get("license_links") or ())
        ]
        version = str(row.get("sha256") or "") if group == "model" else str(row.get("revision") or "")
        terms = catalogue.terms_sha256(
            license_name=license_name,
            summary=summary_en,
            commercial_ok=commercial_ok,
            redistribution_ok=redistribution_ok,
            links=links_en,
        )
        return {
            "key": key,
            "group": group,
            "name": catalogue.translate(english_name),
            "nameEn": english_name,
            "usage": catalogue.translate(catalogue.card_usage(key)),
            "license": license_name,
            "sizeBytes": size_bytes,
            "sizeKnown": size_bytes > 0,
            "sizeText": catalogue.format_size(size_bytes) if size_bytes > 0 else self.tr("Size unknown"),
            "restricted": bool(restrictions_en),
            "restrictions": [catalogue.translate(label) for label in restrictions_en],
            "restrictionShort": " · ".join(catalogue.translate(label) for label in restrictions_en),
            "summary": str(translate_core(summary_en)),
            "source": catalogue.strip_scheme(upstream or url),
            "method": catalogue.method_text(group, str(row.get("delivery") or "")),
            "links": [{"label": str(translate_core(label)), "url": link_url} for label, link_url in links_en],
            "version": version,
            "sourceUrl": url,
            "licenseUrls": [link_url for _, link_url in links_en],
            "termsSha256": terms,
        }

    def _open_download_dialog(
        self, selections: list[tuple[str, str, dict[str, Any]]], *, single: bool
    ) -> None:
        items: list[dict[str, Any]] = []
        sources: dict[str, Any] = {}
        for item_key, group, row in selections:
            items.append(self._dialog_item(group, row))
            revision = str(row.get("revision") or "") if group == "library" else ""
            sources[item_key] = self._download_source(group, item_key, revision)
        self._download_dialog_items = items
        self._download_dialog_sources = sources
        self._download_dialog_single = bool(single)
        self._refresh_dialog_destination()
        self._download_dialog_open = True
        self.downloadDialogChanged.emit()

    def _refresh_dialog_destination(self) -> None:
        destination, _ = self._resolved_download_root_and_mode()
        self._download_dialog_destination = str(destination)
        self._download_dialog_free_text = self.tr("Available: {space}").format(
            space=self._disk_free_line(str(destination))
        )
        self.downloadDestinationChanged.emit()

    def _close_download_dialog(self) -> None:
        self._download_dialog_open = False
        self._download_dialog_single = False
        self._download_dialog_items = []
        self._download_dialog_sources = {}
        self.downloadDialogChanged.emit()

    def _consent_record(self, selected: list[dict[str, Any]], *, restricted_confirmed: bool) -> dict[str, Any]:
        """One consent line for the local log. Only English terms and public URLs, no paths."""
        return {
            "schema": 1,
            "batch_id": uuid.uuid4().hex,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
            "app_version": str(APP_VERSION),
            "language": str(self._language),
            "terms_confirmed": True,
            "restricted_confirmed": bool(restricted_confirmed),
            "items": [
                {
                    "key": item["key"],
                    "name": item["nameEn"],
                    "version": item["version"],
                    "license": item["license"],
                    "restricted": bool(item["restricted"]),
                    "source_url": item["sourceUrl"],
                    "license_urls": list(item["licenseUrls"]),
                    "terms_sha256": item["termsSha256"],
                }
                for item in selected
            ],
        }

    def _queue_item(self, item: dict[str, Any], target_root: str, persist: bool) -> DownloadQueueItem:
        """Queue payload carries the folder agreed now, so a later change cannot reach it."""
        key = str(item["key"])
        group = str(item["group"])
        payload: dict[str, Any] = {
            "entry": self._download_dialog_sources.get(key),
            "target_root": target_root,
            "persist_download_root": bool(persist),
            "revision": str(item["version"]) if group == "library" else "",
        }
        if group == "library":
            payload["component_id"] = key.split(":", 1)[1] if ":" in key else key
        return DownloadQueueItem(
            key=key,
            kind=group,
            name=str(item["nameEn"]),
            size_bytes=int(item["sizeBytes"]),
            payload=payload,
        )

    # ------------------------------------------------------------------
    # AI assistant: local model recommendation and optional downloads
    # ------------------------------------------------------------------
    @Property("QVariantMap", notify=assistantChanged)
    def assistantRecommendation(self) -> dict[str, Any]:
        return self._assistant_recommendation

    @Property("QVariantList", notify=assistantChanged)
    def assistantModels(self) -> list[dict[str, Any]]:
        return self._assistant_models

    @Property(str, notify=assistantChanged)
    def assistantSource(self) -> str:
        return self._assistant_source

    @Property(str, notify=assistantChanged)
    def assistantSourceText(self) -> str:
        return self._assistant_source_text

    @Property(str, constant=True)
    def assistantNote(self) -> str:
        return self.tr("Models run on this computer and nothing is uploaded. Downloading and choosing models does not start anything; only Start loads them.")

    @Slot(str)
    def setAssistantSource(self, source: str) -> None:
        if source not in ("auto", "huggingface", "modelscope"):
            return
        self._assistant_source = source
        self._save_assistant_settings(llm_download_source=source)
        self._refresh_assistant()

    def _llm_catalog(self) -> list[Any]:
        if self._llm_catalog_cache is None:
            port = self._model_import_port
            entries: list[Any] = []
            if port is None:
                entries = _demo_llm_catalog()
            elif hasattr(port, "load_llm_catalog"):
                try:
                    entries = list(port.load_llm_catalog() or ())
                except Exception:
                    entries = []
            self._llm_catalog_cache = entries
        return self._llm_catalog_cache

    def _llm_hardware_facts(self) -> tuple[bool, int | None, float | None]:
        """(CUDA available, VRAM total MiB, RAM total GiB); None where unknown."""
        if self._demo_hardware is not None:
            cuda, vram, ram = self._demo_hardware
            return cuda, vram, ram
        report = self._hardware_report
        if report is None:
            return False, None, None
        cuda = getattr(report, "cuda_available", None)
        if cuda is None:
            cuda_item = getattr(report, "cuda_runtime", None)
            cuda = bool(cuda_item is not None and getattr(cuda_item, "status", "") == "ok")
        vram = getattr(report, "gpu_vram_total_mib", None)
        if vram is None:
            vram = _first_number(getattr(getattr(report, "gpu_memory", None), "value", ""))
        ram = getattr(report, "ram_total_gib", None)
        if ram is None:
            ram = _first_number(getattr(getattr(report, "ram_total", None), "value", ""))
        return bool(cuda), (int(vram) if vram is not None else None), (float(ram) if ram is not None else None)

    @staticmethod
    def _free_disk_bytes(root: str) -> int | None:
        probe = Path(root or ".")
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            return int(shutil.disk_usage(probe).free)
        except OSError:
            return None

    def _llm_source(self) -> str:
        """Download site: the chosen one, or the automatic pick from the last network check."""
        if self._assistant_source in ("huggingface", "modelscope"):
            return self._assistant_source
        port = self._model_import_port
        if port is not None and hasattr(port, "choose_llm_source"):
            try:
                return str(port.choose_llm_source(dict(self._network_reachable)))
            except Exception:
                pass
        reach = self._network_reachable
        if reach.get("modelscope") and not reach.get("huggingface"):
            return "modelscope"
        return "huggingface"

    def _llm_asset(self, entry: Any, source: str) -> Any:
        port = self._model_import_port
        if port is None or entry is None or not hasattr(port, "llm_asset_entry"):
            return None
        try:
            return port.llm_asset_entry(entry, source)
        except Exception:
            return None

    def _llm_source_note(self, entry: Any) -> str:
        """Caption for a model that is offered from one site only; empty when both sites have it."""
        sources = tuple(getattr(entry, "available_sources", None) or ("huggingface", "modelscope"))
        if "modelscope" not in sources:
            return self.tr("Hugging Face only")
        if "huggingface" not in sources:
            return self.tr("ModelScope only")
        return ""

    def _llm_installed(self, entry: Any, root: str) -> bool:
        return self._llm_installed_path(entry, root) is not None

    def _llm_installed_path(self, entry: Any, root: str) -> Path | None:
        """Where the installed model file is: the linked file, else the download folder. None when missing."""
        port = self._model_import_port
        if port is None:
            # Sandbox: only the models named by set_demo_assistant_state count as downloaded.
            return Path(f"{entry.key}.gguf") if str(entry.key) in self._demo_installed_llm else None
        link = self._model_links.get(f"llm:{entry.key}")
        linked = str(getattr(link, "path", "") or "").strip() if link else ""
        if linked and Path(linked).is_file():
            return Path(linked)
        asset = self._llm_asset(entry, "huggingface")
        if asset is None or not hasattr(port, "resolve_model_destination"):
            return None
        try:
            dest = Path(port.resolve_model_destination(asset, root))
            if dest.is_file() and dest.stat().st_size == int(entry.size_bytes):
                return dest
        except (OSError, ValueError):
            return None
        return None

    def _llm_tier_text(self, tier: str) -> str:
        return {
            "light": self.tr("Light"),
            "standard": self.tr("Standard"),
            "advanced": self.tr("Advanced"),
            "not_recommended": self.tr("Not recommended"),
        }.get(tier, tier)

    def _llm_recommendation(
        self, catalog: list[Any], cuda: bool, vram: int | None, ram: float | None, free: int | None,
        cap_mib: int = DEFAULT_ASSISTANT_CAP_MIB,
    ) -> Any:
        port = self._model_import_port
        if port is None or not hasattr(port, "recommend_llm"):
            return _demo_llm_recommendation(cuda, vram, cap_mib)
        return port.recommend_llm(
            catalog,
            cuda_available=cuda,
            vram_total_mib=vram,
            ram_total_gib=ram,
            free_disk_bytes=free,
            cap_mib=int(cap_mib),
        )

    def _refresh_assistant(self) -> None:
        """Recompute the recommendation, model rows and source line. Cheap: no hashing, no network."""
        cuda, vram, ram = self._llm_hardware_facts()
        root = self._resolved_download_root_and_mode()[0]
        catalog = self._llm_catalog()
        self._assistant_cap_max = self._compute_cap_max()
        self._assistant_runtime_row = self._assistant_runtime()
        rec = self._llm_recommendation(
            catalog, cuda, vram, ram, self._free_disk_bytes(root), cap_mib=self._assistant_cap_effective()
        )
        tier = str(rec.tier)
        chat_key = rec.chat_model_key
        embedding_key = rec.embedding_model_key
        self._assistant_rec_chat_key = str(chat_key or "")
        self._assistant_rec_embedding_key = str(embedding_key or "")
        by_key = {str(entry.key): entry for entry in catalog}
        chat_entry = by_key.get(str(chat_key or ""))
        cap = int(rec.vram_cap_mib or 0)

        if tier == "not_recommended":
            summary = self.tr("A local model is not recommended on this computer")
        elif chat_entry is not None:
            summary = self.tr("Recommended for this computer: {tier} — {model}").format(
                tier=self._llm_tier_text(tier), model=chat_entry.display_name
            )
        else:
            summary = self._llm_tier_text(tier)
        placement = {
            "cpu": self.tr("Runs on the processor"),
            "gpu_partial": self.tr("Partly on the graphics card"),
            "gpu_full": self.tr("Fully on the graphics card"),
        }.get(str(rec.placement), "")
        if cap > 0:
            cap_text = self.tr("Graphics memory limit: {gb} GB (at most 30% of this card)").format(gb=_cap_gb_text(cap))
        else:
            cap_text = self.tr("No graphics card memory is used")
        reason_text = {
            "low_ram": self.tr("This computer has less than 12 GB of memory. A local model is not recommended."),
            "no_gpu": self.tr("No usable graphics card: the model runs on the processor and answers slowly."),
            "ram_below_16gb": self.tr("Less than 16 GB of memory: answers will be slow."),
            "low_disk": self.tr("Not enough free disk space for the recommended model."),
        }
        reasons = [reason_text[r] for r in rec.reasons if r in reason_text]
        self._assistant_recommendation = {
            "tier": tier,
            "tierText": self._llm_tier_text(tier),
            "summaryText": summary,
            "placementText": placement,
            "capText": cap_text,
            "reasonTexts": reasons,
            "tone": "warning" if tier == "not_recommended" or reasons else "info",
        }

        recommended_keys = {str(chat_key or ""), str(embedding_key or "")}
        ordered = [e for e in catalog if e.role == "chat"] + [e for e in catalog if e.role != "chat"]
        rows: list[dict[str, Any]] = []
        for entry in ordered:
            installed = self._llm_installed(entry, root)
            rows.append({
                "key": str(entry.key),
                "role": str(entry.role),
                "name": str(entry.display_name),
                "detail": f"{float(entry.params_b):g}B · {entry.quant} · {entry.license}",
                "sizeText": catalogue.format_size(int(entry.size_bytes)),
                "roleText": self.tr("Chat model") if entry.role == "chat" else self.tr("Search model (for documentation search)"),
                "tierText": ", ".join(self._llm_tier_text(t) for t in entry.tiers),
                "recommended": str(entry.key) in recommended_keys,
                "installed": installed,
                "statusText": self.tr("Downloaded") if installed else self.tr("Not downloaded"),
                "sourceNote": self._llm_source_note(entry),
            })
        self._assistant_models = rows
        self.assistantRunChanged.emit()  # installed models and the runtime decide what Start can do

        source = self._llm_source()
        source_name = "ModelScope" if source == "modelscope" else "Hugging Face"
        if self._assistant_source == "auto":
            self._assistant_source_text = self.tr("Automatic: {source}").format(source=source_name)
        else:
            self._assistant_source_text = source_name
        self.assistantChanged.emit()

    # ------------------------------------------------------------------
    # AI assistant: llama.cpp runtime, graphics memory limit and model test (step L2)
    # ------------------------------------------------------------------
    @Property("QVariantMap", notify=assistantChanged)
    def assistantRuntime(self) -> dict[str, Any]:
        return self._assistant_runtime_row

    @Property(int, notify=assistantChanged)
    def assistantCapMib(self) -> int:
        return int(self._assistant_cap_mib)

    @Property(int, notify=assistantChanged)
    def assistantCapMaxMib(self) -> int:
        return int(self._assistant_cap_max)

    @Property("QVariantMap", notify=assistantChanged)
    def assistantTest(self) -> dict[str, Any]:
        return self._assistant_test

    def _compute_cap_max(self) -> int:
        """Largest limit offered: 30% of the card, in 256 MiB steps. 0 without a usable card."""
        cuda, vram, _ = self._llm_hardware_facts()
        if not cuda or not vram or int(vram) <= 0:
            return 0
        steps = int(int(vram) * _ASSISTANT_CAP_RATIO) // _ASSISTANT_CAP_STEP_MIB
        return steps * _ASSISTANT_CAP_STEP_MIB

    def assistant_cap_effective_mib(self) -> int:
        """Graphics memory limit for local models: the saved cap within 30% of the card."""
        return self._assistant_cap_effective()

    def _assistant_cap_effective(self) -> int:
        if self._assistant_cap_max <= 0:
            return 0
        return min(int(self._assistant_cap_mib), self._assistant_cap_max)

    def _save_assistant_settings(self, **changes: Any) -> None:
        saver = getattr(self._controller, "set_model_assistant_settings", None)
        if self._controller is not None and callable(saver):
            saver(**changes)

    @Slot(int)
    def setAssistantCapMib(self, value: int) -> None:
        if self._assistant_cap_max <= 0:
            return
        steps = int(round(int(value) / _ASSISTANT_CAP_STEP_MIB))
        clean = max(0, min(steps * _ASSISTANT_CAP_STEP_MIB, self._assistant_cap_max))
        self._assistant_cap_mib = clean
        self._save_assistant_settings(llm_vram_cap_mib=clean)
        self._refresh_assistant()

    def _llama_entry_and_status(self) -> tuple[Any, Any]:
        """Core entry and install status for the llama.cpp runtime; (None, None) when unavailable."""
        port = self._model_import_port
        if port is None or not hasattr(port, "get_third_party_source"):
            return None, None
        link = self._third_party_links.get(_LLAMA_CPP_ID)
        linked_root = (str(getattr(link, "path", "") or "").strip() or None) if link else None
        revision = (str(getattr(link, "revision", "") or "").strip()) if link else ""
        try:
            entry = self._llama_entry_cache.get(revision)
            if entry is None:
                entry = port.get_third_party_source(_LLAMA_CPP_ID, revision=revision)
                self._llama_entry_cache[revision] = entry
            status = port.check_third_party_status(entry, linked_root=linked_root)
        except Exception:  # noqa: BLE001 - a failed check shows as "not downloaded"
            return None, None
        return entry, status

    def _assistant_runtime(self) -> dict[str, Any]:
        entry, status = self._llama_entry_and_status()
        if entry is None and self._model_import_port is None:
            # Sandbox: the Vulkan build, downloaded only when the demo says so.
            revision, installed, size_bytes = "b13024-vulkan", self._demo_runtime_installed, 38680276
        elif entry is None:
            revision, installed, size_bytes = "", False, 0
        else:
            revision = str(getattr(entry, "revision", "") or "")
            installed = bool(getattr(status, "present", False))
            size_bytes = sum(int(getattr(part, "size_bytes", 0) or 0) for part in getattr(entry, "parts", ()))
        if revision.endswith("-cpu"):
            name = self.tr("llama.cpp runtime (CPU)")
        elif revision.endswith("-vulkan"):
            name = self.tr("llama.cpp runtime (Vulkan)")
        else:
            name = self.tr("llama.cpp runtime")
        return {
            "name": name,
            "sizeText": catalogue.format_size(size_bytes) if size_bytes > 0 else self.tr("Size unknown"),
            "installed": bool(installed),
            "statusText": self.tr("Downloaded") if installed else self.tr("Not downloaded"),
            "revision": revision,
        }

    @Slot()
    def requestRuntimeDownload(self) -> None:
        if self._download_busy() or self._download_dialog_open or self._assistant_test.get("busy"):
            return
        if self._model_import_port is None:
            self.set_notice(self.tr("Model downloads are not available in the sandbox."))
            return
        entry, _ = self._llama_entry_and_status()
        row = self._third_party_row(entry) if entry is not None else {}
        if not row.get("download_url"):
            self.set_notice(self.tr("The llama.cpp runtime cannot be downloaded in this version."))
            return
        self._open_download_dialog([(f"third_party:{_LLAMA_CPP_ID}", "library", row)], single=True)

    @Slot(str)
    def testLocalModel(self, key: str) -> None:
        if self._assistant_test.get("busy") or self._assistant_run_state in ("loading", "ready"):
            return  # the test stops the model when it ends, so it waits for Stop
        entry = next((e for e in self._llm_catalog() if str(e.key) == key), None)
        if entry is None or entry.role != "chat":
            return
        root = self._resolved_download_root_and_mode()[0]
        model_path = self._llm_installed_path(entry, root)
        manager = self._current_local_model_manager()
        if manager is None:
            problem = self.tr("The local model runtime is not available in this version.")
        elif not self._assistant_runtime_row.get("installed"):
            problem = self.tr("Download the runtime first.")
        elif model_path is None:
            problem = self.tr("Download this model first.")
        else:
            problem = ""
        if problem:
            self._assistant_test = {
                "busy": False, "modelKey": key, "ok": False, "title": self.tr("Test failed"),
                "lines": [problem], "tone": "danger",
            }
            self.assistantChanged.emit()
            return
        self._assistant_test = {
            "busy": True, "modelKey": key, "ok": False,
            "title": self.tr("Testing. Loading the model can take a minute."), "lines": [], "tone": "info",
        }
        self.assistantChanged.emit()
        threading.Thread(
            target=self._run_local_model_test,
            args=(key, manager, model_path, self._assistant_cap_effective()),
            name="local-model-test",
            daemon=True,
        ).start()

    def _run_local_model_test(self, key: str, manager: Any, model_path: Path, cap: int) -> None:
        """Worker thread: load the model, ask one question, stop it. Sends raw values back."""
        data: dict[str, Any] = {"key": key, "ok": False, "reason": "", "cap": int(cap)}
        started = _monotonic()
        try:
            try:
                info = manager.ensure_chat(model_path, int(cap))
                data["load_s"] = _monotonic() - started
                data["layers"] = int(info.n_gpu_layers)
                # -ngl counts the output layer too, so the total matches llama.cpp (e.g. 22 of 43).
                data["layer_count"] = int(info.layer_count) + 1
                data["measured"] = None if info.measured_vram_mib is None else int(info.measured_vram_mib)
                data["est"] = int(info.est_vram_mib)
                result = manager.chat(list(_LOCAL_TEST_MESSAGES), max_tokens=64, temperature=0.2)
                timings = result.get("timings") or {}
                tps = timings.get("predicted_per_second")
                data["reply"] = str(result.get("content", "") or "").strip()
                data["tps"] = None if tps is None else float(tps)
                data["ok"] = True
            finally:
                manager.stop("settings test finished")
        except Exception as exc:  # noqa: BLE001 - every failure maps to one short message
            data["reason"] = str(getattr(exc, "reason", "") or "error")
        self._assistantTestDone.emit(data)

    def _local_model_error_text(self, reason: str) -> str:
        texts = {
            "exe_missing": self.tr("Download the runtime first."),
            "model_missing": self.tr("The model file is missing. Download it again."),
            "exited": self.tr("The runtime stopped while loading the model. See the log."),
            "timeout": self.tr("The runtime did not become ready in time. See the log."),
            "over_cap": self.tr("The model needs more graphics memory than the limit. Lower the limit to run it on the processor or choose a smaller model."),
            "port_unavailable": self.tr("No free local port was found. Close other programs and try again."),
            "http_error": self.tr("The model server returned an error. See the log."),
            "network_error": self.tr("The model server did not answer. See the log."),
            "bad_response": self.tr("The model server sent an unexpected answer. See the log."),
        }
        return texts.get(reason, self.tr("The test failed. See the log."))

    def _on_assistant_test_done(self, data: Any) -> None:
        info = dict(data or {})
        key = str(info.get("key", ""))
        if info.get("ok"):
            lines: list[str] = [str(info.get("reply") or "") or self.tr("The model gave an empty reply.")]
            layers = int(info.get("layers", 0))
            total = int(info.get("layer_count", 0))
            if layers > 0:
                lines.append(self.tr("Graphics card layers: {n} of {total}").format(n=layers, total=total))
            else:
                lines.append(self.tr("Runs on the processor"))
            cap = int(info.get("cap", 0))
            measured = info.get("measured")
            if measured is not None:
                lines.append(self.tr("Graphics memory used: {used} MiB (limit {cap} MiB)").format(used=int(measured), cap=cap))
            else:
                lines.append(
                    self.tr("Graphics memory used: estimated {used} MiB (limit {cap} MiB)").format(
                        used=int(info.get("est", 0)), cap=cap
                    )
                )
            tps = info.get("tps")
            if tps is not None:
                lines.append(self.tr("Speed: {tps:.1f} tokens/s").format(tps=float(tps)))
            lines.append(self.tr("Load time: {sec:.1f} s").format(sec=float(info.get("load_s", 0.0))))
            self._assistant_test = {
                "busy": False, "modelKey": key, "ok": True,
                "title": self.tr("The model answered"), "lines": lines, "tone": "success",
            }
        else:
            self._assistant_test = {
                "busy": False, "modelKey": key, "ok": False, "title": self.tr("Test failed"),
                "lines": [self._local_model_error_text(str(info.get("reason", "")))], "tone": "danger",
            }
        self.assistantChanged.emit()

    # ------------------------------------------------------------------
    # AI assistant: models to load, context size, Start / Stop
    # ------------------------------------------------------------------
    @Property("QVariantList", notify=assistantRunChanged)
    def assistantChatOptions(self) -> list[dict[str, Any]]:
        """Chat model choices: "Automatic" first (names the model it loads), then every downloaded chat model."""
        rows = [r for r in self._assistant_models if r.get("role") == "chat"]
        auto_row = self._assistant_auto_chat_row()
        rec_row = next((r for r in rows if r["key"] == self._assistant_rec_chat_key), None)
        auto_detail = ""
        if rec_row is not None and (auto_row is None or auto_row["key"] != rec_row["key"]):
            auto_detail = self.tr("Recommended {model} is not downloaded").format(model=rec_row["name"])
        options: list[dict[str, Any]] = [{
            "key": "",
            "text": (
                self.tr("Automatic ({model})").format(model=auto_row["name"])
                if auto_row is not None and auto_row.get("installed") else self.tr("Automatic")
            ),
            "detail": auto_detail,
        }]
        for row in rows:
            if row.get("installed") or row["key"] == self._assistant_chat_choice:
                detail = "" if row.get("installed") else self.tr("Not downloaded")
                options.append({"key": row["key"], "text": row["name"], "detail": detail})
        return options

    @Property(int, notify=assistantRunChanged)
    def assistantChatIndex(self) -> int:
        keys = [o["key"] for o in self.assistantChatOptions]
        return keys.index(self._assistant_chat_choice) if self._assistant_chat_choice in keys else 0

    @Slot(str)
    def setAssistantChatModel(self, key: str) -> None:
        key = str(key or "")
        if key == self._assistant_chat_choice:
            return
        self._assistant_chat_choice = key
        self._save_assistant_settings(llm_chat_model=key)
        self.assistantRunChanged.emit()

    @Property(bool, notify=assistantRunChanged)
    def assistantLoadEmbedding(self) -> bool:
        return self._assistant_load_embedding

    @Property(str, notify=assistantRunChanged)
    def assistantEmbeddingText(self) -> str:
        row = self._assistant_embedding_row()
        if row is None:
            return self.tr("No search model in the catalogue.")
        if not row.get("installed"):
            return self.tr("{model} is not downloaded; Start loads the chat model only.").format(model=row["name"])
        return self.tr("{model}, for documentation search. Uses a little more memory.").format(model=row["name"])

    @Slot(bool)
    def setAssistantLoadEmbedding(self, on: bool) -> None:
        on = bool(on)
        if on == self._assistant_load_embedding:
            return
        self._assistant_load_embedding = on
        self._save_assistant_settings(llm_load_embedding=on)
        self.assistantRunChanged.emit()

    @Property("QVariantList", notify=assistantRunChanged)
    def assistantCtxOptions(self) -> list[str]:
        return [self.tr("{n}K tokens").format(n=n // 1024) for n in LLM_CTX_TOKEN_CHOICES]

    @Property(int, notify=assistantRunChanged)
    def assistantCtxIndex(self) -> int:
        return LLM_CTX_TOKEN_CHOICES.index(self._assistant_ctx_tokens)

    @Slot(int)
    def setAssistantCtxIndex(self, index: int) -> None:
        if not 0 <= int(index) < len(LLM_CTX_TOKEN_CHOICES):
            return
        ctx = LLM_CTX_TOKEN_CHOICES[int(index)]
        if ctx == self._assistant_ctx_tokens:
            return
        self._assistant_ctx_tokens = ctx
        self._save_assistant_settings(llm_ctx_tokens=ctx)
        manager = self._current_local_model_manager()
        setter = getattr(manager, "set_chat_ctx_tokens", None)
        if callable(setter):
            setter(ctx)  # used the next time a model is loaded
        self.assistantRunChanged.emit()

    def assistant_ctx_tokens(self) -> int:
        """Chat context size chosen in Settings (the app hands it to the model manager)."""
        return int(self._assistant_ctx_tokens)

    def assistant_chat_model_key(self) -> str:
        """Chat model the assistant uses: the chosen one, else the automatic choice ("" when none)."""
        row = self._assistant_chat_row()
        return str(row["key"]) if row is not None else ""

    def _assistant_embedding_row(self) -> dict[str, Any] | None:
        rows = [r for r in self._assistant_models if r.get("role") == "embedding"]
        return next((r for r in rows if r["key"] == self._assistant_rec_embedding_key), rows[0] if rows else None)

    def _assistant_chat_row(self) -> dict[str, Any] | None:
        """Row of the chat model Start loads: the chosen one, else the automatic choice."""
        if self._assistant_chat_choice:
            rows = [r for r in self._assistant_models if r.get("role") == "chat"]
            return next((r for r in rows if r["key"] == self._assistant_chat_choice), None)
        return self._assistant_auto_chat_row()

    def _assistant_auto_chat_row(self) -> dict[str, Any] | None:
        """The automatic choice: the recommendation when downloaded, else the first downloaded chat model."""
        rows = [r for r in self._assistant_models if r.get("role") == "chat"]
        rec = next((r for r in rows if r["key"] == self._assistant_rec_chat_key), None)
        if rec is not None and rec.get("installed"):
            return rec
        return next((r for r in rows if r.get("installed")), rec)

    def _assistant_start_problem(self) -> str:
        """Why Start cannot run now; empty when it can."""
        if not self._ai_assist_enabled:
            return self.tr("Turn on AI assist above to start the model.")
        if self._current_local_model_manager() is None:
            return self.tr("The local model runtime is not available in this version.")
        if not self._assistant_runtime_row.get("installed"):
            return self.tr("Download the llama.cpp runtime first.")
        row = self._assistant_chat_row()
        if row is None or not row.get("installed"):
            return self.tr("Download a chat model first.")
        if self._assistant_test.get("busy"):
            return self.tr("Wait for the model test to finish.")
        return ""

    def _set_assistant_run(self, state: str, *, detail: dict[str, Any] | None = None, reason: str = "", note: str = "") -> None:
        self._assistant_run_state = state
        self._assistant_run_detail = dict(detail or {})
        self._assistant_run_reason = reason
        self._assistant_run_note = note
        self.assistantRunChanged.emit()

    @Property("QVariantMap", notify=assistantRunChanged)
    def assistantRun(self) -> dict[str, Any]:
        """State row for Start / Stop: state, badge text and tone, detail lines, buttons."""
        state = self._assistant_run_state
        problem = self._assistant_start_problem() if state in ("stopped", "failed") else ""
        lines: list[str] = []
        detail = self._assistant_run_detail
        if state == "ready":
            title = self.tr("Ready: {model}").format(model=detail.get("model", ""))
            layers, total = int(detail.get("layers", 0)), int(detail.get("layer_count", 0))
            if layers > 0:
                lines.append(self.tr("Graphics card layers: {n} of {total}").format(n=layers, total=total))
            else:
                lines.append(self.tr("Runs on the processor"))
            used = detail.get("measured")
            if used is None:
                used = detail.get("est")
            if used is not None:
                lines.append(self.tr("Graphics memory used: about {used} MiB").format(used=int(used)))
            lines.append(self.tr("Context: {n}K tokens").format(n=int(detail.get("ctx", 0)) // 1024))
            if detail.get("embedding"):
                lines.append(self.tr("Search model loaded: {model}").format(model=detail["embedding"]))
            elif detail.get("embedding_failed"):
                lines.append(self.tr("The search model did not start; documentation search uses keywords only."))
            lines.append(self.tr("Load time: {sec:.1f} s").format(sec=float(detail.get("load_s", 0.0))))
            tone, badge = "success", self.tr("Ready")
        elif state == "loading":
            title = self.tr("Loading {model} into memory. This can take a minute.").format(model=detail.get("model", ""))
            tone, badge = "info", self.tr("Loading")
        elif state == "failed":
            title = self.tr("The model did not start")
            lines.append(self._local_model_error_text(self._assistant_run_reason))
            tone, badge = "danger", self.tr("Failed")
        else:
            title = self.tr("Not loaded")
            if self._assistant_run_note:
                lines.append(self._assistant_run_note)
            tone, badge = "neutral", self.tr("Stopped")
        return {
            "state": state,
            "badgeText": badge,
            "tone": tone,
            "title": title,
            "lines": lines,
            "canStart": state in ("stopped", "failed") and problem == "",
            "canStop": state == "ready",
            "blockedText": problem,
        }

    @Slot()
    def startAssistant(self) -> None:
        """Load the chosen chat model (and the search model) on a worker thread and keep them loaded."""
        if self._assistant_run_state in ("loading", "ready") or self._assistant_start_problem():
            return
        manager = self._current_local_model_manager()
        root = self._resolved_download_root_and_mode()[0]
        by_key = {str(e.key): e for e in self._llm_catalog()}
        chat_row = self._assistant_chat_row() or {}
        chat_entry = by_key.get(str(chat_row.get("key", "")))
        chat_path = self._llm_installed_path(chat_entry, root) if chat_entry is not None else None
        if chat_path is None:
            self._set_assistant_run("failed", reason="model_missing")
            return
        embed_path = None
        embed_name = ""
        embed_row = self._assistant_embedding_row() if self._assistant_load_embedding else None
        if embed_row is not None and embed_row.get("installed"):
            embed_entry = by_key.get(str(embed_row["key"]))
            embed_path = self._llm_installed_path(embed_entry, root) if embed_entry is not None else None
            embed_name = str(embed_row["name"])
        self._assistant_run_generation += 1
        generation = self._assistant_run_generation
        self._set_assistant_run("loading", detail={"model": chat_row.get("name", "")})
        threading.Thread(
            target=self._run_assistant_start,
            args=(generation, manager, chat_path, str(chat_row.get("name", "")), embed_path, embed_name,
                  self._assistant_cap_effective(), int(self._assistant_ctx_tokens)),
            name="assistant-start",
            daemon=True,
        ).start()

    def _run_assistant_start(
        self, generation: int, manager: Any, chat_path: Path, chat_name: str,
        embed_path: Path | None, embed_name: str, cap: int, ctx: int,
    ) -> None:
        """Worker thread: load the models and keep them loaded. Sends raw values back."""
        data: dict[str, Any] = {"generation": generation, "ok": False, "reason": "", "model": chat_name, "ctx": ctx}
        started = _monotonic()
        try:
            setter = getattr(manager, "set_chat_ctx_tokens", None)
            if callable(setter):
                setter(ctx)
            info = manager.ensure_chat(chat_path, int(cap), ctx_tokens=int(ctx))
            data["layers"] = int(info.n_gpu_layers)
            data["layer_count"] = int(info.layer_count) + 1  # -ngl counts the output layer too
            data["measured"] = None if info.measured_vram_mib is None else int(info.measured_vram_mib)
            data["est"] = int(info.est_vram_mib)
            if embed_path is not None:
                try:
                    manager.ensure_embedding(embed_path, int(cap))
                    data["embedding"] = embed_name
                except Exception as exc:  # noqa: BLE001 - the chat model alone is still useful
                    data["embedding_failed"] = str(getattr(exc, "reason", "") or "error")
            keep = getattr(manager, "set_keep_loaded", None)
            if callable(keep):
                keep(True)
            warm_up = getattr(manager, "warm_up", None)
            if callable(warm_up):
                try:
                    warm_up()  # the first long prompt is about 10x slower than later ones
                except Exception:  # noqa: BLE001 - the model still answers, only slower once
                    pass
            data["load_s"] = _monotonic() - started
            data["ok"] = True
        except Exception as exc:  # noqa: BLE001 - every failure maps to one short message
            data["reason"] = str(getattr(exc, "reason", "") or "error")
            try:
                manager.stop("assistant start failed")
            except Exception:  # noqa: BLE001
                pass
        try:
            self._assistantStartDone.emit(data)
        except RuntimeError:
            pass  # the view model was deleted while the model loaded (app closing)

    def _on_assistant_start_done(self, data: Any) -> None:
        info = dict(data or {})
        if int(info.get("generation", -1)) != self._assistant_run_generation:
            return  # AI assist was switched off meanwhile; the gate already stopped everything
        if info.get("ok"):
            self._set_assistant_run("ready", detail=info)
            self._assistant_watch.start()
        else:
            self._set_assistant_run("failed", reason=str(info.get("reason", "")))

    @Slot()
    def stopAssistant(self) -> None:
        """Unload the models now. Only while ready: a loading model cannot be interrupted."""
        if self._assistant_run_state != "ready":
            return
        self._assistant_run_generation += 1
        self._assistant_watch.stop()
        manager = self._current_local_model_manager()
        if manager is not None:
            keep = getattr(manager, "set_keep_loaded", None)
            if callable(keep):
                keep(False)
            try:
                manager.stop("stopped in Settings")
            except Exception:  # noqa: BLE001 - the state goes to stopped either way
                pass
        self._set_assistant_run("stopped")

    def _check_assistant_running(self) -> None:
        if self._assistant_run_state != "ready":
            self._assistant_watch.stop()
            return
        manager = self._current_local_model_manager()
        if manager is None:
            self._assistant_watch.stop()
            self._set_assistant_run("stopped")
            return
        status_fn = getattr(manager, "try_status", None) or getattr(manager, "status", None)
        try:
            status = status_fn() if status_fn is not None else {}
        except Exception:  # noqa: BLE001
            return
        if status is None or status.get("running"):
            return  # busy (another task is loading) or still running
        self._assistant_watch.stop()
        keep = getattr(manager, "set_keep_loaded", None)
        if callable(keep):
            keep(False)
        paused = status.get("paused_for_gpu")
        note = (
            self.tr("Stopped to free the graphics card for another task. Start it again when that task ends.")
            if paused else self.tr("The model stopped on its own. See the log, then start it again.")
        )
        self._set_assistant_run("stopped", note=note)

    def set_demo_assistant_state(self, *, installed_llm_keys: Any = (), runtime_installed: bool = False) -> None:
        """Sandbox only: which models and the runtime count as downloaded."""
        self._demo_installed_llm = {str(key) for key in installed_llm_keys}
        self._demo_runtime_installed = bool(runtime_installed)
        self._refresh_assistant()

    @Slot(str)
    def requestLlmDownload(self, key: str) -> None:
        """Open the batch dialog with one local model. Not part of the batch 'download all missing' list."""
        if self._download_busy() or self._download_dialog_open:
            return
        entry = next((e for e in self._llm_catalog() if str(e.key) == key), None)
        if entry is None:
            self.set_notice(self.tr("This model is not in the catalogue."))
            return
        if self._model_import_port is None:
            self.set_notice(self.tr("Model downloads are not available in the sandbox."))
            return
        source = self._llm_source()
        asset = self._llm_asset(entry, source)
        if asset is None:
            self.set_notice(self.tr("This model cannot be downloaded in this version."))
            return
        row = {
            "asset_key": f"llm:{entry.key}",
            "component": str(entry.display_name),
            "size_bytes": int(entry.size_bytes),
            "sha256": str(entry.sha256),
            "license": str(entry.license),
            "download_url": str(asset.download_url or ""),
            "upstream_repo_url": str(asset.upstream_repo_url or ""),
            "license_summary": str(getattr(asset, "license_summary", "") or entry.license),
            "license_links": [{"label": str(entry.license), "url": str(entry.license_url)}],
            "commercial_use_allowed": True,
            "redistribution_allowed": True,
        }
        self._open_download_dialog([(f"llm:{entry.key}", "model", row)], single=True)

    @Slot()
    def openBatchDownload(self) -> None:
        if self._download_busy() or self._download_dialog_open:
            return
        selections = self._missing_download_rows()
        if not selections:
            return
        self._open_download_dialog(selections, single=False)

    @Slot(str)
    def requestModelDownload(self, asset_key: str) -> None:
        if self._download_busy():
            return
        row = next((r for r in self.modelCheckpoints if r.get("asset_key") == asset_key), None)
        if row is None or not row.get("downloadable") or not row.get("download_url"):
            self.set_notice(self.tr("Direct download is disabled for this optional item."))
            return
        self._open_download_dialog([(str(asset_key), "model", row)], single=True)

    @Slot(str)
    def requestThirdPartyDownload(self, component_id: str) -> None:
        if self._download_busy():
            return
        row = next((r for r in self.thirdPartySources if r.get("component_id") == component_id), None)
        if row is None or row.get("needs_driver"):
            return
        self._open_download_dialog([(f"third_party:{component_id}", "library", row)], single=True)

    @Slot()
    def requestPytorchCpuDownload(self) -> None:
        """Offer the CPU build when the user does not want to update the driver."""
        if self._download_busy() or self._model_import_port is None:
            return
        row = next(
            (r for r in self.thirdPartySources if r.get("item_key") == catalogue.PYTORCH_KEY), None
        )
        if row is None or not row.get("can_use_cpu"):
            return
        try:
            entry = self._model_import_port.get_third_party_source("pytorch")
        except Exception:
            return
        # While a driver is needed, Core's own entry is the CPU build. Check it
        # again here, because a background check may just have found the driver.
        if not str(getattr(entry, "revision", "")).endswith("+cpu"):
            self.modelsChanged.emit()
            return
        self._open_download_dialog(
            [(catalogue.PYTORCH_KEY, "library", self._third_party_row(entry))], single=True
        )

    @Slot()
    def openDriverPage(self) -> None:
        self.openExternalUrl("https://www.nvidia.com/drivers/")

    @Slot()
    def closeDownloadDialog(self) -> None:
        if self._download_dialog_open:
            self._close_download_dialog()

    @Slot("QVariantList", result=str)
    def downloadSizeText(self, keys: list) -> str:
        wanted = {str(key) for key in (keys or [])}
        known = 0
        unknown = 0
        for item in self._download_dialog_items:
            if item["key"] not in wanted:
                continue
            if item["sizeKnown"]:
                known += int(item["sizeBytes"])
            else:
                unknown += 1
        return catalogue.size_text(known, unknown)

    @Slot("QVariantList", bool, bool, float, float, result=bool)
    def agreeBatchDownload(
        self,
        keys: list,
        restricted_confirmed: bool,
        terms_confirmed: bool,
        gx: float,
        gy: float,
    ) -> bool:
        if not self._download_dialog_open or self._download_busy() or self._download_queue is None:
            return False
        selected_keys = [str(key) for key in (keys or [])]
        if not selected_keys or len(set(selected_keys)) != len(selected_keys):
            return False
        known_keys = {item["key"] for item in self._download_dialog_items}
        if any(key not in known_keys for key in selected_keys):
            return False
        if not terms_confirmed:
            return False
        selected_set = set(selected_keys)
        selected = [item for item in self._download_dialog_items if item["key"] in selected_set]
        if any(item["restricted"] for item in selected) and not restricted_confirmed:
            return False
        failure_notice = self.tr("The agreement could not be recorded, so nothing was downloaded.")
        if self._consent_recorder is None:
            self.set_notice(failure_notice)
            return False
        try:
            self._consent_recorder(
                self._consent_record(selected, restricted_confirmed=bool(restricted_confirmed))
            )
        except OSError:
            self.set_notice(failure_notice)
            return False
        target_root, _ = self._resolved_download_root_and_mode()
        persist = bool(self._download_root_edited)
        queue_items = [self._queue_item(item, str(target_root), persist) for item in selected]
        if not self._download_queue.start_batch(queue_items):
            return False
        self._close_download_dialog()
        self.downloadLaunchRequested.emit(len(queue_items), float(gx), float(gy))
        return True

    @Slot()
    def cancelActiveDownload(self) -> None:
        if self._queue_active():
            self._download_queue.skip_current()
            return
        if self._controller is not None and hasattr(
            self._controller, "cancel_active_download"
        ):
            self._controller.cancel_active_download()

    @Slot(str)
    def openExternalUrl(self, url: str) -> None:
        clean = str(url or "").strip()
        if clean.startswith("https://"):
            QDesktopServices.openUrl(QUrl(clean))

    @Slot()
    def copyFeedbackUrl(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(_FEEDBACK_SURVEY_URL)
        self._feedback_link_copied = True
        self.feedbackChanged.emit()
        self.set_notice(self.tr("Feedback link copied to clipboard"))

    @Slot()
    def openLogFolder(self) -> None:
        folder = self._resolved_log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot(str)
    def resetSectionDefaults(self, group: str) -> None:
        if group == "model_import" and self._download_busy():
            return
        if self._controller is not None and hasattr(self._controller, "reset_group_to_defaults"):
            self._controller.reset_group_to_defaults(group)
            self.set_notice(self.tr("Reset {group} to built-in defaults (save to apply)").format(group=group))
            return
        if group == "general":
            self._default_workspace_root = self._engine_storage_path
            self._default_export_root = ""
            self._log_location = ""
            self._basemap_library = ""
        elif group == "video":
            self._decode_mode = "auto"
            self._auto_discover_external_video = True
            self._external_video_label = DEFAULT_EXTERNAL_VIDEO_LABEL
            self._external_video_names = ", ".join(DEFAULT_EXTERNAL_VIDEO_NAMES)
        elif group == "sync":
            self._sync_mapping_phase = SYNC_DEFAULT_MAPPING_PHASE
            self._sync_mapping_mode = SYNC_DEFAULT_MAPPING_MODE
            self._sync_output_profile = SYNC_DEFAULT_OUTPUT_PROFILE
            self._sync_ransac_threshold = f"{SYNC_DEFAULT_RANSAC_THRESHOLD_NORM:.3f}"
            self._sync_mast3r_input_size = SYNC_DEFAULT_MAST3R_INPUT_SIZE
            self._sync_mast3r_precision = SYNC_DEFAULT_MAST3R_PRECISION
        elif group == "aoi":
            self._aoi_coverage_mode = AOI_DEFAULT_COVERAGE_MODE
            self._aoi_shortlist_max = AOI_DEFAULT_SHORTLIST_MAX_PER_FRAME
            self._aoi_score_min = f"{AOI_DEFAULT_MATCHED_SCORE_MINIMUM:.2f}"
            self._aoi_margin_min = f"{AOI_DEFAULT_MATCHED_MARGIN_MINIMUM:.2f}"
        elif group == "model_import":
            self._model_links = {}
            self._model_scan_status = self.tr("All model links reset to defaults.")
            self.modelsChanged.emit()
        self._dirty = True
        self.settingsChanged.emit()
        self.set_notice(self.tr("Reset {group} to built-in defaults").format(group=group))

    @Slot(str)
    def setCitationFormat(self, fmt: str) -> None:
        norm = "bibtex" if str(fmt).lower() == "bibtex" else "apa"
        if self._citation_format != norm:
            self._citation_format = norm
            self._citation_copied = False
            self.aboutChanged.emit()

    @Slot()
    def copyCitation(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.citationText)
        self._citation_copied = True
        self.aboutChanged.emit()
        self.set_notice(self.tr("Citation copied to clipboard"))

    @Slot(str)
    def openRepoDocument(self, doc_name: str) -> None:
        path = _find_repo_doc(doc_name)
        if path is None:
            self._notice_document_title = doc_name
            self._notice_document_text = (
                self.tr('{doc_name} was not found in the local repository checkout.\nPlease refer to https://github.com/Tsehao/HMETAnalyzer.').format(doc_name=doc_name)
            )
            self._notice_document_path = ""
        else:
            self._notice_document_title = doc_name
            self._notice_document_path = str(path)
            try:
                self._notice_document_text = path.read_text(encoding="utf-8")
            except OSError as exc:
                self._notice_document_text = self.tr("Unable to read {path}: {exc}").format(path=path, exc=exc)
        self._notice_modal_open = True
        self.aboutChanged.emit()

    @Slot()
    def closeRepoDocument(self) -> None:
        if self._notice_modal_open:
            self._notice_modal_open = False
            self.aboutChanged.emit()

    @Slot()
    def openRepoDocumentExternal(self) -> None:
        if self._notice_document_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._notice_document_path))

    @Slot()
    def copyRepoDocument(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None and self._notice_document_text:
            clipboard.setText(self._notice_document_text)
        self.set_notice(self.tr("Copied {notice_document_title}").format(notice_document_title=self._notice_document_title))

    @Slot()
    def applySettings(self) -> None:
        if self._controller is not None:
            self._controller.apply()
        else:
            self._dirty = False
            self.settingsChanged.emit()
            self.set_notice(self.tr("Settings saved (Sandbox)"))

    @Slot()
    def discardSettings(self) -> None:
        if self._controller is not None:
            self._controller.discard()
        else:
            self._dirty = False
            self.settingsChanged.emit()
            self.set_notice(self.tr("Draft discarded (Sandbox)"))

    @Slot()
    def goBack(self) -> None:
        self.back_requested.emit()
