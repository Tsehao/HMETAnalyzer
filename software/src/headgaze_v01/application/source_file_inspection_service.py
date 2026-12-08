from __future__ import annotations

from pathlib import Path
from typing import Optional

from headgaze_v01.adapters.base import AdapterError, AdapterQuickInspection
from headgaze_v01.adapters.registry import AdapterRegistry, get_global_registry
from headgaze_v01.api.contracts import (
    QuickInspectSourceFilesRequest,
    QuickSourceFileInspection,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError
from headgaze_v01.application.stream_bindings import device_streams_in_folder


class SourceFileInspectionService:
    """Perform a side-effect-free device file inventory.

    This service is device-agnostic: it resolves the adapter for the
    requested ``adapter_id`` from the registry and delegates the file
    rules to that adapter's ``quick_inspect_files``. Adding a new device
    type only requires registering a new adapter; nothing here hard-codes
    device filenames.
    """

    def __init__(self, registry: Optional[AdapterRegistry] = None) -> None:
        self.registry = registry or get_global_registry()

    def quick_inspect(
        self, request: QuickInspectSourceFilesRequest
    ) -> QuickSourceFileInspection:
        source = Path(request.source_dir).resolve()
        if not source.is_dir():
            raise HeadGazeError(
                ErrorCode.SOURCE_NOT_FOUND,
                f"Source directory not found: '{source}'",
            )

        requested = (request.adapter_id or "").strip()
        if not requested or requested.casefold() == "auto":
            return self._quick_inspect_auto(source)

        try:
            adapter = self.registry.get(requested)
        except AdapterError as e:
            raise HeadGazeError(
                ErrorCode.ADAPTER_NOT_RECOGNIZED,
                f"Unsupported adapter_id: '{request.adapter_id}'",
            ) from e

        return self._to_dto(source, adapter.quick_inspect_files(source))

    def _quick_inspect_auto(self, source: Path) -> QuickSourceFileInspection:
        try:
            adapter, _match = self.registry.detect(source)
            return self._to_dto(source, adapter.quick_inspect_files(source))
        except AdapterError:
            pass

        candidates: list[AdapterQuickInspection] = []
        for desc in self.registry.list_descriptors():
            adapter_id = desc.get("adapter_id")
            if not adapter_id:
                continue
            try:
                adapter = self.registry.get(adapter_id)
                candidates.append(adapter.quick_inspect_files(source))
            except Exception:
                continue

        partial = [item for item in candidates if item.required_found]
        if partial:
            best = max(
                partial,
                key=lambda item: (len(item.required_found), -len(item.required_missing)),
            )
            missing = list(best.required_missing)
            if not missing:
                missing = ["Source schema could not be verified"]
            return QuickSourceFileInspection(
                adapter_id=best.adapter_id,
                source_dir=str(source),
                required_found=list(best.required_found),
                required_missing=missing,
                optional_found=list(best.optional_found),
                optional_missing=list(best.optional_missing),
                unreadable_files=list(best.unreadable_files),
                import_eligible=False,
                has_warnings=best.has_warnings,
                streams_found=device_streams_in_folder(source),
            )

        return QuickSourceFileInspection(
            adapter_id="unknown",
            source_dir=str(source),
            required_found=[],
            required_missing=[],
            optional_found=[],
            optional_missing=[],
            unreadable_files=[],
            import_eligible=False,
            has_warnings=False,
        )

    @staticmethod
    def _to_dto(
        source: Path, inspection: AdapterQuickInspection
    ) -> QuickSourceFileInspection:
        return QuickSourceFileInspection(
            adapter_id=inspection.adapter_id,
            source_dir=str(source),
            required_found=list(inspection.required_found),
            required_missing=list(inspection.required_missing),
            optional_found=list(inspection.optional_found),
            optional_missing=list(inspection.optional_missing),
            unreadable_files=list(inspection.unreadable_files),
            import_eligible=inspection.import_eligible,
            has_warnings=inspection.has_warnings,
            streams_found=device_streams_in_folder(source),
        )