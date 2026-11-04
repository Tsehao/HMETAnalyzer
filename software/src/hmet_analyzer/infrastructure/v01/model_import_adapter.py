"""V01 port for the model-asset import core (settings "model import" page).

The GUI layer reaches the shared catalog/scan/verify service only through
this adapter, keeping ``headgaze_v01`` imports inside the infrastructure
boundary (see ``engine_factory``).  The wrapped service is pure stdlib, so a
future CLI can call it directly without this adapter.
"""

from __future__ import annotations

from typing import Callable, Iterable

from headgaze_v01.application.model_asset_import_service import (
    AssetVerifyStatus,
    ModelAssetEntry,
    ScanReport,
    load_import_catalog,
    scan_folder,
    verify_file,
)


class V01ModelImportAdapter:
    """Catalog/scan/verify facade over the shared stdlib import service."""

    def load_catalog(self) -> list[ModelAssetEntry]:
        return load_import_catalog()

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
