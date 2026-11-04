"""Event Export Port — Protocol for exporting event detection artifacts."""

from __future__ import annotations

from typing import Protocol

from hmet_analyzer.application.dto.analysis import (
    ExportEventArtifactsCommand,
    ExportReceipt,
)


class EventExportPort(Protocol):
    """Port for exporting event detection results into user-requested artifacts."""

    def export(self, command: ExportEventArtifactsCommand) -> ExportReceipt:
        """Export event results according to specified options using atomic file writes."""
        ...
