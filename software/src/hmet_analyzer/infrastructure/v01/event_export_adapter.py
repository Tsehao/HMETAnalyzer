"""V01 Event Export Adapter implementing EventExportPort."""

from __future__ import annotations

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import ExportEventArtifactsRequest
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.analysis import (
    ExportEventArtifactsCommand,
    ExportReceipt,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.event_export_port import EventExportPort
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication


class V01EventExportAdapter(EventExportPort):
    """Adapter delegating all V01 artifact export work to the V01 service."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def export(self, command: ExportEventArtifactsCommand) -> ExportReceipt:
        try:
            receipt = self._engine.export_event_artifacts(
                ExportEventArtifactsRequest(
                    project_id=command.project_id,
                    recording_id=command.recording_id,
                    event_run_id=command.event_run_id,
                    output_dir=command.output_dir,
                    fixations_csv=command.options.fixations_csv,
                    fixations_json=command.options.fixations_json,
                    saccades_csv=command.options.saccades_csv,
                    blinks_csv=command.options.blinks_csv,
                    gaze_labeled_parquet=command.options.gaze_labeled_parquet,
                    vendor_events_csv=command.options.vendor_events_csv,
                    summary_pdf=command.options.summary_pdf,
                )
            )
            return ExportReceipt(
                event_run_id=receipt.event_run_id,
                exported_files=tuple(
                    item.file_name for item in receipt.items if item.exported
                ),
                output_dir=receipt.output_dir,
                created_at_utc=receipt.created_at_utc.isoformat()
                if hasattr(receipt.created_at_utc, "isoformat")
                else str(receipt.created_at_utc),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e
        except UserError:
            raise
        except Exception as e:
            raise UserError(
                code="EVENT_EXPORT_FAILED",
                title=QCoreApplication.translate("V01EventExportAdapter", "Export failed"),
                message=str(e),
                retryable=False,
            ) from e
