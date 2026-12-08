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
from headgaze_v01.application.llm_model_catalog import (
    DEFAULT_LLM_VRAM_CAP_MIB,
    LLM_SOURCES,
    LLM_TIERS,
    LlmHardware,
    LlmModelEntry,
    LlmRecommendation,
    choose_llm_source,
    effective_vram_cap_mib,
    load_llm_catalog,
    llm_asset_entry,
    recommend_llm,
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
from headgaze_v01.application.network_diagnostics import (
    NetworkDiagnosis,
    ProbeResult,
    run_network_check,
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
    "DEFAULT_LLM_VRAM_CAP_MIB",
    "DownloadProgress",
    "DownloadResult",
    "LLM_SOURCES",
    "LLM_TIERS",
    "LlmHardware",
    "LlmModelEntry",
    "LlmRecommendation",
    "ModelAssetEntry",
    "NetworkDiagnosis",
    "ProbeResult",
    "PytorchBuildChoice",
    "ScanReport",
    "ThirdPartySourceEntry",
    "ThirdPartySourcePart",
    "ThirdPartySourceStatus",
    "UnsafeDownloadUrlError",
    "apply_pending_pytorch",
    "check_third_party_status",
    "choose_llm_source",
    "download_file",
    "download_third_party_source",
    "effective_vram_cap_mib",
    "get_third_party_link_overrides",
    "get_third_party_source",
    "list_third_party_sources",
    "llm_asset_entry",
    "load_import_catalog",
    "load_llm_catalog",
    "probe_directory_writable",
    "pytorch_build_choice",
    "recommend_llm",
    "resolve_default_download_root",
    "run_network_check",
    "scan_folder",
    "set_third_party_link_overrides",
    "validate_official_url",
    "verify_file",
]
