from __future__ import annotations

from pathlib import Path
from typing import Optional

from headgaze_v01.adapters.base import AdapterError
from headgaze_v01.adapters.registry import AdapterRegistry, get_global_registry
from headgaze_v01.api.contracts import (
    QuickInspectSourceFilesRequest,
    QuickSourceFileInspection,
)
from headgaze_v01.api.errors import ErrorCode, HeadGazeError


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

        try:
            adapter = self.registry.get(request.adapter_id)
        except AdapterError as e:
            raise HeadGazeError(
                ErrorCode.ADAPTER_NOT_RECOGNIZED,
                f"Unsupported adapter_id: '{request.adapter_id}'",
            ) from e

        inspection = adapter.quick_inspect_files(source)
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
        )