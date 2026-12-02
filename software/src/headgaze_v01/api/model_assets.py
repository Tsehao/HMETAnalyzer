"""Public model-asset catalog, download, verification & third-party source API."""

from __future__ import annotations

from headgaze_v01.application.asset_download_service import (
    DownloadProgress,
    DownloadResult,
    UnsafeDownloadUrlError,
    download_file,
    probe_directory_writable,
    resolve_default_download_root,
    validate_official_url,
)
from headgaze_v01.application.asset_paths import (
    apply_pending_pytorch,
    get_third_party_link_overrides,
    set_third_party_link_overrides,
)
from headgaze_v01.application.model_asset_import_service import (
    ASSET_KEY_BDD100K_YOLO,
    AssetVerifyStatus,
    ModelAssetEntry,
    ScanReport,
    load_import_catalog,
    scan_folder,
    verify_file,
)
from headgaze_v01.application.third_party_source_service import (
    PytorchBuildChoice,
    ThirdPartySourceEntry,
    ThirdPartySourcePart,
    ThirdPartySourceStatus,
    check_third_party_status,
    download_third_party_source,
    get_third_party_source,
    list_third_party_sources,
    pytorch_build_choice,
)

__all__ = [
    "ASSET_KEY_BDD100K_YOLO",
    "AssetVerifyStatus",
    "DownloadProgress",
    "DownloadResult",
    "ModelAssetEntry",
    "PytorchBuildChoice",
    "ScanReport",
    "ThirdPartySourceEntry",
    "ThirdPartySourcePart",
    "ThirdPartySourceStatus",
    "UnsafeDownloadUrlError",
    "apply_pending_pytorch",
    "check_third_party_status",
    "download_file",
    "download_third_party_source",
    "get_third_party_link_overrides",
    "get_third_party_source",
    "list_third_party_sources",
    "load_import_catalog",
    "probe_directory_writable",
    "pytorch_build_choice",
    "resolve_default_download_root",
    "scan_folder",
    "set_third_party_link_overrides",
    "validate_official_url",
    "verify_file",
]
