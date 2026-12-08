"""V01 port for the model-asset import, download, and third-party source core.

The GUI layer reaches the shared catalog/scan/verify/download services only
through this adapter, keeping ``headgaze_v01`` imports inside the
infrastructure boundary (see ``engine_factory``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from headgaze_v01.api.model_assets import (
    DEFAULT_LLM_VRAM_CAP_MIB,
    AssetVerifyStatus,
    DownloadProgress,
    DownloadResult,
    LlmHardware,
    LlmModelEntry,
    LlmRecommendation,
    ModelAssetEntry,
    NetworkDiagnosis,
    PytorchBuildChoice,
    ScanReport,
    ThirdPartySourceEntry,
    ThirdPartySourceStatus,
    check_third_party_status,
    choose_llm_source,
    download_file,
    download_third_party_source,
    get_third_party_source,
    list_third_party_sources,
    load_import_catalog,
    load_llm_catalog,
    llm_asset_entry,
    probe_directory_writable,
    pytorch_build_choice,
    recommend_llm,
    resolve_default_download_root,
    run_network_check,
    scan_folder,
    verify_file,
)
from hmet_analyzer.infrastructure.ffmpeg.build_check import check_ffmpeg_build


class V01ModelImportAdapter:
    """Catalog/scan/verify/download facade over the shared stdlib import services."""

    def load_catalog(self) -> list[ModelAssetEntry]:
        return load_import_catalog()

    def list_third_party_sources(self) -> list[ThirdPartySourceEntry]:
        return list_third_party_sources()

    def get_third_party_source(
        self, component_id: str, *, revision: str = ""
    ) -> ThirdPartySourceEntry:
        return get_third_party_source(component_id, revision=revision)

    def pytorch_build_choice(self, *, refresh: bool = False) -> PytorchBuildChoice:
        return pytorch_build_choice(refresh=refresh)

    def check_third_party_status(
        self,
        entry: ThirdPartySourceEntry,
        *,
        linked_root: str | None = None,
        base_root: str | None = None,
    ) -> ThirdPartySourceStatus:
        return check_third_party_status(
            entry, linked_root=linked_root, base_root=base_root
        )

    def run_network_check(self) -> NetworkDiagnosis:
        return run_network_check()

    def load_llm_catalog(self) -> tuple[LlmModelEntry, ...]:
        return load_llm_catalog()

    def recommend_llm(
        self,
        catalog: Sequence[LlmModelEntry],
        *,
        cuda_available: bool,
        vram_total_mib: int | None,
        ram_total_gib: float | None,
        free_disk_bytes: int | None,
        cap_mib: int = DEFAULT_LLM_VRAM_CAP_MIB,
    ) -> LlmRecommendation:
        """Plain values in, so the UI layer never builds Core types."""
        hw = LlmHardware(
            cuda_available=bool(cuda_available),
            vram_total_mib=vram_total_mib,
            ram_total_gib=ram_total_gib,
            free_disk_bytes=free_disk_bytes,
        )
        return recommend_llm(hw, catalog, cap_mib=cap_mib)

    def llm_asset_entry(self, entry: LlmModelEntry, source: str) -> ModelAssetEntry:
        return llm_asset_entry(entry, source)

    def choose_llm_source(self, reachable: Mapping[str, bool]) -> str:
        return choose_llm_source(reachable)

    def default_download_root(self, custom_root: str = "") -> tuple[str, str]:
        root, mode = resolve_default_download_root(custom_root=custom_root or None)
        return str(root), mode

    def probe_writable(self, directory: str) -> bool:
        return probe_directory_writable(directory)

    def scan_folder(
        self,
        folder: str,
        *,
        entries: Iterable[ModelAssetEntry] | None = None,
        progress: Callable[[int, str], None] | None = None,
    ) -> ScanReport:
        catalog = list(entries) if entries is not None else self.load_catalog()
        return scan_folder(folder, catalog, progress)

    def verify_file(self, entry: ModelAssetEntry, path: str) -> AssetVerifyStatus:
        return verify_file(entry, path)

    def resolve_model_destination(
        self, entry: ModelAssetEntry, target_root: str = ""
    ) -> Path:
        root_str = str(target_root or "").strip()
        if root_str:
            base = Path(root_str).expanduser().resolve()
        else:
            base, _ = resolve_default_download_root()
        parts: list[str] = []
        default_root = str(getattr(entry, "default_root", "") or "").strip()
        if default_root:
            parts.append(default_root)
        parts.append(str(entry.relative_path))
        return (base.joinpath(*parts)).resolve()

    def download_model_asset(
        self,
        entry: ModelAssetEntry,
        *,
        target_root: str = "",
        cancel_check: Callable[[], bool] | None = None,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        url_override: str | None = None,
        allow_untrusted_localhost: bool = False,
    ) -> DownloadResult:
        url = url_override if url_override is not None else str(entry.download_url or "")
        dest = self.resolve_model_destination(entry, target_root)
        return download_file(
            url,
            dest,
            expected_size=int(entry.size_bytes) if entry.size_bytes else None,
            expected_sha256=str(entry.sha256 or "") or None,
            cancel_check=cancel_check,
            progress_cb=progress_cb,
            allow_untrusted_localhost=allow_untrusted_localhost,
        )

    def download_third_party_source(
        self,
        component_id: str,
        *,
        target_root: str = "",
        revision: str = "",
        cancel_check: Callable[[], bool] | None = None,
        progress_cb: Callable[[DownloadProgress], None] | None = None,
        url_override_map: dict[str, str] | None = None,
        allow_untrusted_localhost: bool = False,
    ) -> DownloadResult:
        root_str = str(target_root or "").strip()
        if root_str:
            base = Path(root_str).expanduser().resolve()
        else:
            base, _ = resolve_default_download_root()
        return download_third_party_source(
            component_id,
            base,
            revision=revision,
            verify_staged=(
                (lambda staged: check_ffmpeg_build(staged / "bin"))
                if component_id == "ffmpeg"
                else None
            ),
            cancel_check=cancel_check,
            progress_cb=progress_cb,
            url_override_map=url_override_map,
            allow_untrusted_localhost=allow_untrusted_localhost,
        )
