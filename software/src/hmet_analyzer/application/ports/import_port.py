"""Import Port — Protocol for source inspection and atomic import execution."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from hmet_analyzer.application.dto.common import ProgressSink
from hmet_analyzer.application.dto.project import (
    ImportJobView,
    ImportRequest,
    RecordingSourceCheckView,
    SourceInspectionView,
)
from hmet_analyzer.application.dto.summary_recording import ImportRecordingDiscoveryView
from hmet_analyzer.application.ports.cancellation_port import CancellationPort


class ImportPort(Protocol):
    """Protocol decoupling import controllers from V01 import service."""

    def preflight_storage(self, source_dir: Path, storage_mode: str) -> None:
        """Check required storage capabilities before creating/importing a project."""
        ...

    def inspect_source(
        self,
        source_dir: Path,
        adapter_id: str | None = None,
    ) -> SourceInspectionView:
        """Inspect a raw data source directory."""
        ...

    def quick_inspect_source_files(
        self,
        source_dir: Path,
        adapter_id: str,
    ) -> RecordingSourceCheckView:
        """Perform a filename-only, read-only check for one recording folder."""
        ...

    def start_import(
        self,
        request: ImportRequest,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> ImportJobView:
        """Execute atomic import of raw data into V01 package format."""
        ...

    def discover_import_recordings(
        self,
        selection_root: Path,
        adapter_id: str | None = None,
    ) -> ImportRecordingDiscoveryView:
        """Find deepest import-eligible folders without writing or importing."""
        ...
