"""View-model for the QML Run Monitor page (Q5.5).

The page shows two things for this launch of the app: the run history (every
task the workspace activity bar has seen, finished ones included) and the
session terminal (what the console prints, from the shared logging module).
The tracking/preflight methods below stay because the bootstrap still calls
them; the page no longer has controls for them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QStandardPaths, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.infrastructure.logging import console_lines_since, export_console, log_event
from hmet_analyzer.version import app_version_tag

# Lines kept for the on-screen terminal; the export holds the full session buffer.
_VIEW_LINES = 5000
from hmet_analyzer.app.viewmodels.recording_list_model import (
    recording_display_name,
    sort_recordings,
)


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


class RunMonitorViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``RunMonitorPage``'s contract."""

    hold_notifies_when_hidden = True

    # --- Original RunMonitorPage signals (11) ---
    cancel_requested = Signal(str)  # task id, connected to TaskRunner.cancel
    mapping_cancel_requested = Signal()
    refresh_requested = Signal()
    preflight_requested = Signal()
    start_requested = Signal()
    review_requested = Signal()
    history_requested = Signal()
    scope_changed = Signal()
    aoi_definition_requested = Signal()
    analysis_source_changed = Signal(str, str)
    _cutie_devices_ready = Signal(object)

    # --- QML notify signals ---
    configChanged = Signal()
    preflightChanged = Signal()
    progressChanged = Signal()
    logsChanged = Signal()
    stateChanged = Signal()
    activeTasksChanged = Signal()
    consoleAppended = Signal("QVariantList")
    consoleCountsChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tracker_id = "cutie"
        self._frame_range_mode = "FULL_VIDEO"
        self._readiness_text = self.tr("Ready")
        self._active_step = 0  # 0=config, 1=preflight, 2=monitor
        self._running = False
        self._overall_progress = 0.0
        self._active_run_label = "—"
        self._elapsed_text = "00:00"
        self._review_available = False
        self._active_tasks: list[dict[str, Any]] = []

        self._recordings: list[Any] = []
        self._selected_recording_ids: tuple[str, ...] = ()
        self._aois: list[Any] = []
        self._selected_aoi_ids: tuple[str, ...] = ()
        self._analysis_sources_by_recording: dict[str, Any] = {}
        self._selected_source_by_recording: dict[str, str] = {}

        self._preflight_items: list[dict[str, str]] = [
            {"text": self.tr("Gaze stream metadata"), "detail": "pending", "state": "pending"},
            {"text": self.tr("Tracking model"), "detail": "pending", "state": "pending"},
            {"text": self.tr("Blocking issues"), "detail": "none", "state": "passed"},
        ]
        self._preflight_passed = False
        self._recording_progress_rows: list[dict[str, Any]] = []
        self._log_lines: list[str] = []

        # Session terminal: polled from the logging buffer on the GUI thread.
        self._console_seq = 0
        self._console_rows: list[dict[str, str]] = []
        self._warning_count = 0
        self._error_count = 0
        self._console_timer = QTimer(self)
        self._console_timer.setInterval(300)
        self._console_timer.timeout.connect(self._poll_console)
        self._console_timer.start()
        self._poll_console()
    # ------------------------------------------------------------------
    # Deep-access replacements (§4.3)
    # ------------------------------------------------------------------
    def tracker_id(self) -> str:
        return self._tracker_id or "cutie"

    def frame_range_mode(self) -> str:
        return self._frame_range_mode or "FULL_VIDEO"

    def set_readiness_text(self, text: str) -> None:
        self._readiness_text = str(text or "")
        self.stateChanged.emit()

    # ------------------------------------------------------------------
    # Public methods matching RunMonitorPage contract (19+)
    # ------------------------------------------------------------------
    def showEvent(self, *_args: Any) -> None:  # noqa: N802
        pass

    def ensure_cutie_devices_probed(self) -> None:
        pass

    def cutie_runtime_settings_applied(self) -> None:
        pass

    def set_external_camera_enabled(self, *_args: Any) -> None:
        pass

    def set_tasks(self, tasks: Iterable[Any]) -> None:
        rows = []
        for t in tasks or ():
            rows.append(
                {
                    "name": str(_val(t, "recording_label") or _val(t, "title") or _val(t, "id") or ""),
                    "progress": float(_val(t, "progress") or 0.0),
                    "status": str(_val(t, "status") or _val(t, "state") or "ready"),
                }
            )
        self._recording_progress_rows = rows
        self.progressChanged.emit()

    def set_analysis_sources_by_recording(self, mapping: Mapping[str, Any]) -> None:
        self._analysis_sources_by_recording = dict(mapping or {})
        self.configChanged.emit()

    def analysis_source_ids_by_recording(self, recording_ids: Iterable[str]) -> dict[str, str]:
        return {
            str(r): self._selected_source_by_recording.get(str(r), "original_scene")
            for r in (recording_ids or ())
        }

    def cutie_runtime_options(self) -> None:
        """This page has no Cutie controls, so Core applies its validated defaults."""
        return None

    def set_context(self, context: Any = None, *_args: Any) -> None:
        self.configChanged.emit()

    def selected_recording_ids(self) -> tuple[str, ...]:
        if self._selected_recording_ids:
            return self._selected_recording_ids
        return tuple(str(_val(r, "recording_id") or _val(r, "id") or "") for r in self._recordings if _val(r, "recording_id") or _val(r, "id"))

    def selected_aoi_ids(self) -> tuple[str, ...]:
        if self._selected_aoi_ids:
            return self._selected_aoi_ids
        # The Bridge publishes plain AOI ids; rows/DTOs remain accepted.
        ids = (
            a if isinstance(a, str) else str(_val(a, "aoi_id") or _val(a, "id") or "")
            for a in self._aois
        )
        return tuple(aoi_id for aoi_id in ids if aoi_id)

    def set_recordings(self, recordings: Iterable[Any], selected_recording_id: str | None = None) -> None:
        self._recordings = sort_recordings(recordings)
        if selected_recording_id:
            self._selected_recording_ids = (str(selected_recording_id),)
        self._recording_progress_rows = [
            {
                "name": recording_display_name(r),
                "progress": 0.0,
                "status": self.tr("Ready"),
            }
            for r in self._recordings
        ]
        self.configChanged.emit()
        self.progressChanged.emit()

    def set_active_tasks(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """Every task the app is running (AOI mapping, Sync, SAM2 ...), not only tracking."""
        rows = [dict(row) for row in rows or ()]
        if rows != self._active_tasks:
            self._active_tasks = rows
            self.activeTasksChanged.emit()

    @Property("QVariantList", notify=activeTasksChanged)
    def activeTasks(self) -> list[dict[str, Any]]:
        return self._active_tasks

    @Property(int, notify=activeTasksChanged)
    def activeTaskCount(self) -> int:
        return sum(1 for row in self._active_tasks if row.get("state") in {"running", "queued"})

    def set_aois(self, aois: Iterable[Any]) -> None:
        self._aois = list(aois or ())
        self.configChanged.emit()

    def set_tracker_capabilities(self, *_args: Any) -> None:
        self.configChanged.emit()

    def update_step_states(self, *_args: Any) -> None:
        self.stateChanged.emit()

    def begin_preflight(self, message: str = "Checking mapping conditions…") -> None:
        self._active_step = 1
        self._preflight_passed = False
        self._readiness_text = str(message or "")
        self.preflightChanged.emit()
        self.stateChanged.emit()

    def set_preflight_result(self, result: Any) -> None:
        passed = bool(_val(result, "ready", _val(result, "passed", True)))
        self._preflight_passed = passed
        self._preflight_items = [
            {"text": self.tr("Gaze stream metadata"), "detail": "ready" if passed else "check", "state": "passed" if passed else "warning"},
            {"text": self.tr("Tracking model"), "detail": f"{self._tracker_id} loaded", "state": "passed" if passed else "warning"},
            {"text": self.tr("Blocking issues"), "detail": "none" if passed else self.tr("see details"), "state": "passed" if passed else "failed"},
        ]
        self.preflightChanged.emit()
        self.stateChanged.emit()

    def selected_frame_range(self) -> tuple[int | None, int | None]:
        return (None, None)

    def set_tracking_started(self, run_id: str = "#R-0001", *_args: Any) -> None:
        self._running = True
        self._active_step = 2
        self._active_run_label = str(run_id or self.tr("Running"))
        self._overall_progress = 0.0
        self._append_log(self.tr("INFO  run {active_run_label} started · tracker {tracker_id}").format(active_run_label=self._active_run_label, tracker_id=self._tracker_id))
        self.progressChanged.emit()
        self.stateChanged.emit()

    def set_tracking_progress(self, progress: Any) -> None:
        pct = getattr(progress, "percent", None)
        frac = float(pct) / 100.0 if pct is not None else float(getattr(progress, "fraction", 0.0) or 0.0)
        self._overall_progress = max(0.0, min(1.0, frac))
        msg = str(getattr(progress, "message", "") or "")
        if msg:
            self._append_log(f"INFO  {msg}")
        self.progressChanged.emit()

    def set_tracking_finished(self, *_args: Any) -> None:
        self._running = False
        self._overall_progress = 1.0
        self._review_available = True
        self._append_log(self.tr("OK    tracking finished"))
        self.progressChanged.emit()
        self.stateChanged.emit()

    def set_tracking_cancelled(self, *_args: Any) -> None:
        self._running = False
        self._append_log(self.tr("WARN  tracking cancelled"))
        self.progressChanged.emit()
        self.stateChanged.emit()

    def set_tracking_error(self, message: str | None = None) -> None:
        self._running = False
        if message:
            self.set_error(message)
            self._append_log(f"ERR   {message}")
        self.progressChanged.emit()
        self.stateChanged.emit()

    def set_review_available(self, available: bool) -> None:
        self._review_available = bool(available)
        self.stateChanged.emit()

    def _append_log(self, line: str) -> None:
        self._log_lines = (self._log_lines + [line])[-200:]
        self.logsChanged.emit()

    # ------------------------------------------------------------------
    # Qt Properties for QML
    # ------------------------------------------------------------------
    @Property(int, notify=stateChanged)
    def activeStep(self) -> int:
        return self._active_step

    @Property(bool, notify=stateChanged)
    def running(self) -> bool:
        return self._running

    @Property(float, notify=progressChanged)
    def overallProgress(self) -> float:
        return self._overall_progress

    @Property(str, notify=stateChanged)
    def activeRunLabel(self) -> str:
        return self._active_run_label

    @Property(str, notify=stateChanged)
    def elapsedText(self) -> str:
        return self._elapsed_text

    @Property(str, notify=configChanged)
    def trackerName(self) -> str:
        return self._tracker_id

    @Property(int, notify=configChanged)
    def trackerIndex(self) -> int:
        return 0 if self._tracker_id == "cutie" else 1

    @Property(int, notify=configChanged)
    def rangeIndex(self) -> int:
        return 0 if self._frame_range_mode == "FULL_VIDEO" else 1

    @Property(str, notify=stateChanged)
    def readinessText(self) -> str:
        return self._readiness_text

    @Property(bool, notify=stateChanged)
    def reviewAvailable(self) -> bool:
        return self._review_available

    @Property(bool, notify=stateChanged)
    def canOpenReview(self) -> bool:
        # Only a run in progress is plain disabled; otherwise a click explains what is missing.
        return self._review_available or not self._running

    @Property(bool, notify=stateChanged)
    def reviewBlocked(self) -> bool:
        return bool(self._review_block_reason())

    def _review_block_reason(self) -> str:
        """Guard key when no finished run can be reviewed yet, else ""."""
        if self._running or self._review_available:
            return ""
        return "no_run_result"

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "no_run_result":
            return (
                self.tr("Finish a run first"),
                self.tr(
                    "Open review unlocks after a run has finished. Use Start run here, and open "
                    "the review when the run completes."
                ),
            )
        return super()._guard_text(key)

    @Property("QVariantList", notify=preflightChanged)
    def preflightItems(self) -> list[dict[str, str]]:
        return self._preflight_items

    @Property(bool, notify=preflightChanged)
    def preflightPassed(self) -> bool:
        return self._preflight_passed

    @Property("QVariantList", notify=progressChanged)
    def recordingProgressRows(self) -> list[dict[str, Any]]:
        return self._recording_progress_rows

    @Property(str, notify=logsChanged)
    def logText(self) -> str:
        return "\n".join(self._log_lines) if self._log_lines else self.tr("No run logs yet.")

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot(int)
    def setTrackerIndex(self, idx: int) -> None:
        self._tracker_id = "cutie" if int(idx) == 0 else "sam2"
        self.configChanged.emit()
        self.scope_changed.emit()

    @Slot(int)
    def setRangeIndex(self, idx: int) -> None:
        self._frame_range_mode = "FULL_VIDEO" if int(idx) == 0 else "CUSTOM_RANGE"
        self.configChanged.emit()
        self.scope_changed.emit()

    @Slot()
    def runPreflight(self) -> None:
        self.preflight_requested.emit()

    @Slot()
    def startOrCancel(self) -> None:
        if self._running:
            self.mapping_cancel_requested.emit()
        else:
            self.start_requested.emit()

    @Slot()
    def openReview(self) -> None:
        if reason := self._review_block_reason():
            self._show_guard(reason)
            return
        if self.canOpenReview:  # a run in progress is plain disabled: nothing to open yet
            self.review_requested.emit()

    @Slot()
    def openHistory(self) -> None:
        self.history_requested.emit()

    # ------------------------------------------------------------------
    # Session terminal
    # ------------------------------------------------------------------
    def _poll_console(self) -> None:
        seq, lines = console_lines_since(self._console_seq)
        self._console_seq = seq
        if not lines:
            return
        rows = []
        warnings = errors = 0
        for line in lines:
            level = line.level.upper()
            if level == "WARNING":
                warnings += 1
            elif level in {"ERROR", "CRITICAL"}:
                errors += 1
            rows.append({"text": line.display(), "level": level})
        self._console_rows = (self._console_rows + rows)[-_VIEW_LINES:]
        if warnings or errors:
            self._warning_count += warnings
            self._error_count += errors
            self.consoleCountsChanged.emit()
        self.consoleAppended.emit(rows)

    @Slot(result="QVariantList")
    def consoleSnapshot(self) -> list[dict[str, str]]:
        """Lines already received, for a terminal view that is created later."""
        return list(self._console_rows)

    @Property(int, notify=consoleCountsChanged)
    def consoleWarningCount(self) -> int:
        return self._warning_count

    @Property(int, notify=consoleCountsChanged)
    def consoleErrorCount(self) -> int:
        return self._error_count

    @Slot()
    def clearConsoleView(self) -> None:
        """Empty the on-screen terminal only; Export still writes the whole session."""
        self._console_rows = []
        self._warning_count = 0
        self._error_count = 0
        self.consoleCountsChanged.emit()

    @Slot()
    def exportConsole(self) -> None:
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        default = Path(documents or Path.home()) / f"hmet_terminal_{datetime.now():%Y%m%d_%H%M%S}.log"
        path, _ = QFileDialog.getSaveFileName(
            None,
            self.tr("Export terminal"),
            str(default),
            self.tr("Log files (*.log *.txt);;All files (*)"),
        )
        if not path:
            return
        try:
            written = export_console(path, header=(f"HMET Analyzer {app_version_tag()}",))
        except OSError as error:
            log_event("run_monitor.console_export_failed", "Terminal export failed", level="ERROR", exc=error)
            self.set_error(self.tr("The terminal could not be exported: {error}").format(error=error))
            return
        self.set_notice(self.tr("Terminal exported to {path}").format(path=str(written)))
