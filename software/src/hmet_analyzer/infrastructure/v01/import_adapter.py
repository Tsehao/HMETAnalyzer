"""V01 Import Adapter implementing ImportPort."""

from __future__ import annotations

import logging
from pathlib import Path

from headgaze_v01 import HeadGazeEngine
from headgaze_v01.api.contracts import (
    DiscoverImportRecordingsRequest,
    ImportStoragePreflightRequest,
    InspectSourceRequest,
    QuickInspectSourceFilesRequest,
    StartImportRequest,
)
from headgaze_v01.api.errors import HeadGazeError

from hmet_analyzer.application.dto.common import ProgressSink, ProgressView, TaskState
from hmet_analyzer.application.dto.project import (
    ImportJobView,
    ImportRequest,
    RecordingSourceCheckView,
    SourceInspectionView,
)
from hmet_analyzer.application.dto.summary_recording import (
    ImportRecordingCandidateView,
    ImportRecordingDiscoveryView,
)
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.application.ports.cancellation_port import CancellationPort
from hmet_analyzer.application.ports.import_port import ImportPort
from hmet_analyzer.infrastructure.v01.cancellation_adapter import (
    to_v01_cancellation_token,
)
from hmet_analyzer.infrastructure.v01.error_mapper import map_v01_error
from PySide6.QtCore import QCoreApplication

logger = logging.getLogger(__name__)


class V01ImportAdapter(ImportPort):
    """Adapts HeadGazeEngine import services to ImportPort."""

    def __init__(self, engine: HeadGazeEngine) -> None:
        self._engine = engine

    def preflight_storage(self, source_dir: Path, storage_mode: str) -> None:
        try:
            self._engine.preflight_import_storage(
                ImportStoragePreflightRequest(
                    source_dir=str(source_dir),
                    storage_mode=storage_mode,
                )
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error

    def inspect_source(
        self,
        source_dir: Path,
        adapter_id: str | None = None,
    ) -> SourceInspectionView:
        try:
            cleaned = (adapter_id or "").strip()
            effective_adapter_id = (
                None if not cleaned or cleaned.casefold() == "auto" else cleaned
            )
            req = InspectSourceRequest(
                source_dir=str(source_dir), adapter_id=effective_adapter_id
            )
            res = self._engine.inspect_source(req)

            blocking = tuple(
                UserError(
                    code=iss.code,
                    title=QCoreApplication.translate("V01ImportAdapter", "Blocking issues"),
                    message=iss.message,
                    retryable=False,
                )
                for iss in res.blocking_issues
            )
            warnings = tuple(
                UserError(
                    code=iss.code,
                    title=QCoreApplication.translate("V01ImportAdapter", "Warnings"),
                    message=iss.message,
                    retryable=True,
                )
                for iss in res.warnings
            )

            return SourceInspectionView(
                adapter_id=res.adapter_id,
                matched=res.matched,
                confidence=res.confidence,
                blocking_issues=blocking,
                warnings=warnings,
                adapter_version=res.adapter_version,
                duration_s=res.scene_duration_s,
                scene_width_px=res.scene_width,
                scene_height_px=res.scene_height,
                gaze_rows_estimated=res.gaze_rows_estimated,
                files=tuple(res.files),
                ignored_pii_fields=tuple(res.ignored_pii_fields),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def quick_inspect_source_files(
        self, source_dir: Path, adapter_id: str
    ) -> RecordingSourceCheckView:
        try:
            result = self._engine.quick_inspect_source_files(
                QuickInspectSourceFilesRequest(
                    source_dir=str(source_dir), adapter_id=adapter_id
                )
            )
            if not result.import_eligible:
                status = "blocked"
            elif result.has_warnings:
                status = "warning"
            else:
                status = "ready"

            # Compute quick fingerprint from found files
            fp_parts: list[str] = []
            for name in sorted(result.required_found + result.optional_found):
                p = source_dir / name
                if p.exists() and p.is_file():
                    try:
                        st = p.stat()
                        fp_parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
                    except OSError:
                        pass
            quick_fp = None
            if fp_parts:
                import hashlib
                quick_fp = hashlib.sha256(";".join(fp_parts).encode()).hexdigest()

            return RecordingSourceCheckView(
                group_name=source_dir.name,
                source_dir=source_dir.resolve(),
                adapter_id=result.adapter_id,
                status=status,
                required_found=tuple(result.required_found),
                required_missing=tuple(result.required_missing),
                optional_found=tuple(result.optional_found),
                optional_missing=tuple(result.optional_missing),
                unreadable_files=tuple(result.unreadable_files),
                import_eligible=result.import_eligible,
                quick_fingerprint=quick_fp,
                streams_found=tuple(result.streams_found.items()),
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def start_import(
        self,
        request: ImportRequest,
        progress: ProgressSink,
        cancellation: CancellationPort | None = None,
    ) -> ImportJobView:
        try:
            v01_token = to_v01_cancellation_token(cancellation)

            def _v01_cb(evt) -> None:
                pv = ProgressView(
                    task_id=evt.job_id,
                    stage=evt.stage,
                    completed=evt.completed_units,
                    total=evt.total_units,
                    percent=evt.percent,
                    message=evt.message_code,
                )
                progress(pv)

            cleaned = (request.adapter_id or "").strip()
            effective_adapter_id = (
                None if not cleaned or cleaned.casefold() == "auto" else cleaned
            )
            req = StartImportRequest(
                project_id=request.project_id,
                source_dir=str(request.source_dir),
                adapter_id=effective_adapter_id,
                recording_label=request.recording_label,
                participant_label=request.participant_label,
                storage_mode=request.storage_mode,
            )
            summary = self._engine.start_import(
                request=req,
                cancellation=v01_token,
                progress_callback=_v01_cb,
            )

            if summary.status.value == "succeeded" and summary.recording_id:
                self._apply_saved_stream_rules(str(summary.project_id), str(summary.recording_id))

            state_map = {
                "succeeded": TaskState.SUCCEEDED,
                "failed": TaskState.FAILED,
                "cancelled": TaskState.CANCELLED,
                "running": TaskState.RUNNING,
            }

            err = None
            if summary.error_code:
                err = UserError(
                    code=summary.error_code,
                    title=QCoreApplication.translate("V01ImportAdapter", "Import failed"),
                    message=summary.error_message or QCoreApplication.translate("V01ImportAdapter", "Unknown error"),
                    retryable=True,
                )

            return ImportJobView(
                job_id=summary.job_id,
                project_id=summary.project_id,
                recording_id=summary.recording_id,
                state=state_map.get(summary.status.value, TaskState.FAILED),
                error=err,
            )
        except HeadGazeError as e:
            raise map_v01_error(e) from e

    def _apply_saved_stream_rules(self, project_id: str, recording_id: str) -> None:
        """Bind the new recording's missing streams by the project's saved rules (B5).

        Runs on the import worker. A rule that cannot be applied never fails
        the import; the overview shows the stream as missing and the user can
        bind it by hand.
        """
        try:
            outcomes = self._engine.apply_saved_stream_rules(project_id, [recording_id])
        except Exception:  # noqa: BLE001 - the import itself succeeded
            logger.exception("Saved stream rules could not be applied to %s", recording_id)
            return
        for item in outcomes:
            if item.status != "bound":
                logger.info("Stream rule not applied to %s: %s (%s)", item.recording_id, item.status, item.reason)

    def discover_import_recordings(
        self,
        selection_root: Path,
        adapter_id: str | None = None,
    ) -> ImportRecordingDiscoveryView:
        """Return bounded leaf candidates without importing or writing files."""

        try:
            result = self._engine.discover_import_recordings(
                DiscoverImportRecordingsRequest(
                    selection_root=str(selection_root),
                    adapter_id=adapter_id,
                )
            )
            candidates = tuple(
                ImportRecordingCandidateView(
                    candidate_id=item.candidate_id,
                    source_dir=Path(item.source_dir),
                    display_name=item.display_name,
                    adapter_id=item.adapter_id,
                    adapter_version=item.adapter_version,
                    required_found=tuple(item.required_found),
                    required_missing=tuple(item.required_missing),
                    optional_found=tuple(item.optional_found),
                    optional_missing=tuple(item.optional_missing),
                    unreadable_files=tuple(item.unreadable_files),
                    warnings=tuple(item.warnings),
                    import_eligible=item.import_eligible,
                    fingerprint=item.fingerprint,
                )
                for item in result.candidates
            )
            return ImportRecordingDiscoveryView(
                selection_root=Path(result.selection_root),
                candidates=candidates,
                warnings=tuple(result.warnings),
            )
        except HeadGazeError as error:
            raise map_v01_error(error) from error
