"""View model for binding a recording's optional data streams (U2).

Three surfaces share it, all opened from the project overview:

- the bind dialog (steps: file -> columns -> time -> check; a video has only
  file -> check),
- the unbind confirmation,
- the batch dialog that applies a project rule to the other recordings.

The port (``StreamBindingPort``, Bridge) does the work. Slow calls run on worker
threads; a generation number drops results of a dialog the user already left.
Each surface is one plain dict property, so QML only reads keys.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.viewmodels._base import PageViewModel

logger = logging.getLogger(__name__)

STREAM_ROLES = ("gps", "imu", "markers", "external_video")
TABLE_STEPS = ("file", "columns", "time", "check")
VIDEO_STEPS = ("file", "check")
ALIGN_MODES = ("same_clock", "utc", "manual")
VIDEO_FILTER = "*.mp4 *.mov *.m4v *.avi *.mkv"
TABLE_FILTER = "*.csv *.tsv *.txt"
MARKER_FILTER = "*.csv *.tsv *.txt *.json"
SAMPLE_ROWS = 3


def _size_text(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _rate_text(rate: float | None) -> str:
    if rate is None:
        return "–"
    if rate >= 10:
        return f"{rate:.0f} Hz"
    if rate >= 0.1:
        return f"{rate:.1f} Hz"
    return f"{rate:.3f} Hz"


def _pct(value: float | None) -> str:
    return "–" if value is None else f"{value * 100:.0f}%"


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "–"
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    minutes = int(seconds // 60)
    return f"{sign}{minutes:02d}:{seconds - minutes * 60:04.1f}"


def _error_text(error: Exception) -> str:
    message = getattr(error, "message", None)
    return str(message) if message else str(error)


def _error_code(error: Exception) -> str:
    return str(getattr(error, "code", "") or "")


class StreamBindingViewModel(PageViewModel):
    """State of the bind dialog, the unbind confirmation and the batch dialog."""

    dialogChanged = Signal()
    unbindChanged = Signal()
    batchChanged = Signal()
    # QML opens and closes the dialogs on these.
    dialogOpenRequested = Signal()
    dialogCloseRequested = Signal()
    unbindOpenRequested = Signal()
    unbindCloseRequested = Signal()
    batchOpenRequested = Signal()
    batchCloseRequested = Signal()
    # A recording's streams changed: the owner reloads the overview rows.
    streamsChanged = Signal(str)
    # Short message for the page toast after a change.
    notice = Signal(str)

    # Worker -> GUI thread (queued).
    _filesDone = Signal(int, object, str)
    _inspectDone = Signal(int, object, str)
    _previewDone = Signal(int, object, str, str)
    _bindDone = Signal(int, object, str, str)
    _dependentsDone = Signal(int, object, str)
    _unbindDone = Signal(int, object, str)
    _batchRuleDone = Signal(int, object, str)
    _batchProgress = Signal(int, int, int)
    _batchChecksDone = Signal(int, object, str)
    _batchApplyDone = Signal(int, object, str)
    _staleDone = Signal(str)

    def __init__(
        self,
        port: Any = None,
        *,
        file_picker: Callable[[str, str], str] | None = None,
        run_in_thread: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._port = port
        self._file_picker = file_picker
        self._threaded = run_in_thread
        self._project_id = ""
        self._names: dict[str, str] = {}
        self._order: list[str] = []
        self._generation = 0
        self._unbind_generation = 0
        self._batch_generation = 0
        self._batch_cancel = threading.Event()
        self._filesDone.connect(self._on_files)
        self._inspectDone.connect(self._on_inspect)
        self._previewDone.connect(self._on_preview)
        self._bindDone.connect(self._on_bind)
        self._dependentsDone.connect(self._on_dependents)
        self._unbindDone.connect(self._on_unbind)
        self._batchRuleDone.connect(self._on_batch_rule)
        self._batchProgress.connect(self._on_batch_progress)
        self._batchChecksDone.connect(self._on_batch_checks)
        self._batchApplyDone.connect(self._on_batch_apply)
        self._staleDone.connect(self.streamsChanged)
        self._reset_dialog()
        self._reset_unbind()
        self._reset_batch()

    # ------------------------------------------------------------ context

    def set_port(self, port: Any) -> None:
        self._port = port

    def set_context(self, project_id: str, recordings: list[tuple[str, str]]) -> None:
        """Project and its recordings (id, shown name) in overview order."""
        self._project_id = str(project_id or "")
        self._order = [str(rid) for rid, _ in recordings]
        self._names = {str(rid): str(name) for rid, name in recordings}

    @property
    def project_id(self) -> str:
        return self._project_id

    def _run(self, name: str, work: Callable[[], None]) -> None:
        if self._threaded:
            threading.Thread(target=work, name=name, daemon=True).start()
        else:
            work()

    # ------------------------------------------------------------- labels

    def role_name(self, role: str) -> str:
        return {
            "gps": self.tr("GPS"),
            "imu": self.tr("IMU"),
            "markers": self.tr("External events"),
            "external_video": self.tr("External video"),
        }.get(role, role)

    def _field_label(self, key: str) -> str:
        labels = {
            "time": self.tr("Time"),
            "latitude": self.tr("Latitude"),
            "longitude": self.tr("Longitude"),
            "speed": self.tr("Speed"),
            "bearing": self.tr("Heading"),
            "altitude": self.tr("Altitude"),
            "accuracy": self.tr("Position accuracy"),
            "label": self.tr("Event name"),
            "duration": self.tr("Duration"),
        }
        if key in labels:
            return labels[key]
        if key.startswith("gyro_"):
            return self.tr("Rotation %1").replace("%1", key[-1].upper())
        if key.startswith("accel_"):
            return self.tr("Acceleration %1").replace("%1", key[-1].upper())
        return key

    def _unit_label(self, unit: str) -> str:
        return {
            "s": self.tr("Seconds"),
            "ms": self.tr("Milliseconds"),
            "us": self.tr("Microseconds"),
            "ns": self.tr("Nanoseconds"),
            "iso": self.tr("ISO date and time"),
        }.get(unit, unit)

    def _fixed_unit(self, key: str) -> str:
        if key in ("latitude", "longitude", "bearing"):
            return self.tr("degrees")
        if key in ("altitude", "accuracy"):
            return self.tr("metres")
        if key == "label":
            return self.tr("text")
        return ""

    def _kind_text(self, kind: str) -> str:
        return {
            "gps_epochs": self.tr("GPS Epochs"),
            "marker_epochs": self.tr("Epochs made from events"),
            "gaze_mapping": self.tr("gaze mapping runs"),
            "sync_results": self.tr("sync results"),
        }.get(kind, kind)

    def _issue_text(self, code: str) -> tuple[str, str]:
        texts = {
            "no_rows": (self.tr("No rows could be read"), self.tr("Check the time column and its unit.")),
            "no_overlap": (
                self.tr("No row falls inside the recording"),
                self.tr("Usually the time unit or the way the clocks match is wrong. Go back and try another one."),
            ),
            "low_overlap": (
                self.tr("Less than half of the rows fall inside the recording"),
                self.tr("Fine when the file is longer than the recording; otherwise check how the clocks match."),
            ),
            "rate_implausible": (
                self.tr("The sample rate looks wrong"),
                self.tr("Check the time unit of the time column."),
            ),
            "out_of_order": (self.tr("Some times are out of order"), self.tr("Rows are kept in file order.")),
            "naive_iso_times": (
                self.tr("The times have no time zone"),
                self.tr("They are read as UTC. If the device wrote local time, shift them in the time step."),
            ),
        }
        return texts.get(code, (code, ""))

    def _status_text(self, status: str) -> str:
        return {
            "native": self.tr("From the device"),
            "bound": self.tr("Bound by hand"),
            "missing": self.tr("None"),
            "detached": self.tr("Unbound"),
            "broken": self.tr("File missing"),
        }.get(status, status)

    # ================================================================ bind

    def _reset_dialog(self) -> None:
        self._dlg_open = False
        self._recording_id = ""
        self._role = "gps"
        self._step = "file"
        self._files: list[Any] = []
        self._files_loading = False
        self._path = ""
        self._inspection: Any = None
        self._profile: dict[str, Any] | None = None
        self._alignment: dict[str, Any] = {"mode": "utc", "offset_ms": 0.0, "session_start_utc": None}
        self._offset_text = "0"
        self._start_text = ""
        self._preview: Any = None
        self._preview_key = ""
        self._preview_busy = False
        self._preview_error = ""
        self._busy_kind = ""
        self._error = ""
        self._accept_stale = False
        self._apply_to_others = False

    def _steps(self) -> tuple[str, ...]:
        return VIDEO_STEPS if self._role == "external_video" else TABLE_STEPS

    def _changed(self) -> None:
        self.dialogChanged.emit()

    @Slot(str, str)
    def openBind(self, recording_id: str, role: str) -> None:
        if role not in STREAM_ROLES or self._port is None:
            return
        self._generation += 1
        self._reset_dialog()
        self._dlg_open = True
        self._recording_id = str(recording_id)
        self._role = role
        self._load_files()
        self.dialogOpenRequested.emit()

    @Slot(int)
    def setRole(self, index: int) -> None:
        if not 0 <= index < len(STREAM_ROLES) or STREAM_ROLES[index] == self._role or self._step != "file":
            return
        self._generation += 1
        self._role = STREAM_ROLES[index]
        self._path = ""
        self._inspection = None
        self._profile = None
        self._preview = None
        self._error = ""
        self._load_files()

    def _load_files(self) -> None:
        generation = self._generation
        project, recording, role = self._project_id, self._recording_id, self._role
        self._files = []
        self._files_loading = role != "external_video"
        self._changed()
        if role == "external_video":
            return

        def work() -> None:
            files, error = None, ""
            try:
                files = self._port.candidate_files(project, recording, role)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                logger.warning("Stream binding: listing files failed: %s", exc)
                error = _error_text(exc)
            self._filesDone.emit(generation, files, error)

        self._run("stream-binding-files", work)

    def _on_files(self, generation: int, files: Any, error: str) -> None:
        if generation != self._generation:
            return
        self._files_loading = False
        self._files = list(files or ())
        self._error = error
        if self._files and not self._path:
            first = self._files[0]
            if first.likeness and first.likeness >= 0.99:
                self._path = first.path
        self._changed()

    @Slot(int)
    def chooseFile(self, index: int) -> None:
        if 0 <= index < len(self._files) and self._step == "file":
            self._path = self._files[index].path
            self._inspection = None
            self._error = ""
            self._changed()

    @Slot()
    def browse(self) -> None:
        if self._step != "file":
            return
        pattern = VIDEO_FILTER if self._role == "external_video" else (
            MARKER_FILTER if self._role == "markers" else TABLE_FILTER
        )
        caption = self.tr("Choose the %1 file").replace("%1", self.role_name(self._role))
        picked = self._pick(caption, self.tr("Data files (%1)").replace("%1", pattern))
        if picked:
            self._path = picked
            self._inspection = None
            self._error = ""
            self._changed()

    def _pick(self, caption: str, filter_text: str) -> str:
        if self._file_picker is not None:
            return self._file_picker(caption, filter_text) or ""
        path, _ = QFileDialog.getOpenFileName(None, caption, "", filter_text)
        return path or ""

    @Slot()
    def next(self) -> None:
        if self._busy_kind or not self._dlg_open:
            return
        if self._step == "file":
            if self._path:
                self._inspect()
        elif self._step == "columns":
            if not self._missing_required():
                self._step = "time"
                self._request_preview()
        elif self._step == "time":
            self._step = "check"
            self._request_preview()
        self._changed()

    @Slot()
    def back(self) -> None:
        if self._busy_kind == "saving":
            return
        steps = self._steps()
        index = steps.index(self._step)
        if index > 0:
            self._step = steps[index - 1]
            self._error = ""
            self._changed()

    def _inspect(self) -> None:
        generation = self._generation
        project, recording, role, path = self._project_id, self._recording_id, self._role, self._path
        self._busy_kind = "inspecting"
        self._error = ""
        self._changed()

        def work() -> None:
            found, error = None, ""
            try:
                found = self._port.inspect_file(project, recording, role, path)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._inspectDone.emit(generation, found, error)

        self._run("stream-binding-inspect", work)

    def _on_inspect(self, generation: int, found: Any, error: str) -> None:
        if generation != self._generation:
            return
        self._busy_kind = ""
        if error or found is None:
            self._error = error or self.tr("The file cannot be read.")
            self._changed()
            return
        self._inspection = found
        if self._role == "external_video":
            self._profile = None
            self._step = "check"
        else:
            self._profile = dict(found.profile or {})
            self._profile["columns"] = dict(self._profile.get("columns") or {})
            self._profile["units"] = dict(self._profile.get("units") or {})
            mode = "utc" if found.recording_start_utc_known else "same_clock"
            self._alignment = {"mode": mode, "offset_ms": 0.0, "session_start_utc": None}
            self._offset_text = "0"
            self._start_text = ""
            self._step = "columns"
        self._preview = None
        self._changed()

    # ---- columns

    def _field_views(self) -> list[Any]:
        return list(getattr(self._inspection, "fields", ()) or ())

    def _column_names(self) -> list[str]:
        return [column.name for column in getattr(self._inspection, "columns", ()) or ()]

    def _missing_required(self) -> list[str]:
        if self._profile is None:
            return []
        columns = self._profile.get("columns") or {}
        units = self._profile.get("units") or {}
        missing = []
        for spec in self._field_views():
            if not spec.required:
                continue
            if not columns.get(spec.key) or (spec.units and not units.get(spec.key)):
                missing.append(spec.key)
        return missing

    @Slot(int, int)
    def setColumn(self, field_index: int, option_index: int) -> None:
        """``option_index`` 0 is "not used" for optional fields; columns follow."""
        fields = self._field_views()
        if self._profile is None or not 0 <= field_index < len(fields):
            return
        spec = fields[field_index]
        names = self._column_names()
        offset = 0 if spec.required else 1
        columns = self._profile["columns"]
        if not spec.required and option_index == 0:
            columns.pop(spec.key, None)
            self._profile["units"].pop(spec.key, None)
        elif 0 <= option_index - offset < len(names):
            columns[spec.key] = names[option_index - offset]
            if spec.units and spec.key not in self._profile["units"]:
                self._profile["units"][spec.key] = spec.unit or spec.units[0]
        self._preview = None
        self._changed()

    @Slot(int, int)
    def setUnit(self, field_index: int, unit_index: int) -> None:
        fields = self._field_views()
        if self._profile is None or not 0 <= field_index < len(fields):
            return
        spec = fields[field_index]
        if 0 <= unit_index < len(spec.units):
            self._profile["units"][spec.key] = spec.units[unit_index]
            self._preview = None
            self._changed()

    # ---- time

    @Slot(str)
    def setAlignmentMode(self, mode: str) -> None:
        if mode in ALIGN_MODES and mode != self._alignment.get("mode"):
            self._alignment["mode"] = mode
            self._request_preview()
            self._changed()

    @Slot(str)
    def setOffsetMs(self, text: str) -> None:
        self._offset_text = text
        try:
            value = float(text.strip() or "0")
        except ValueError:
            self._changed()
            return
        if value != self._alignment.get("offset_ms"):
            self._alignment["offset_ms"] = value
            self._request_preview()
        self._changed()

    @Slot(str)
    def setSessionStart(self, text: str) -> None:
        self._start_text = text
        self._alignment["session_start_utc"] = text.strip() or None
        self._request_preview()
        self._changed()

    def _offset_valid(self) -> bool:
        try:
            float(self._offset_text.strip() or "0")
        except ValueError:
            return False
        return True

    def _preview_inputs(self) -> str:
        return repr((self._path, self._profile, sorted(self._alignment.items())))

    def _request_preview(self) -> None:
        if self._role == "external_video" or self._profile is None or not self._offset_valid():
            return
        key = self._preview_inputs()
        if key == self._preview_key and (self._preview is not None or self._preview_busy):
            return
        self._preview_key = key
        generation = self._generation
        project, recording, role, path = self._project_id, self._recording_id, self._role, self._path
        profile = {"reader": self._profile.get("reader"), "columns": dict(self._profile["columns"]), "units": dict(self._profile["units"])}
        alignment = dict(self._alignment)
        self._preview_busy = True
        self._preview_error = ""

        def work() -> None:
            result, error, code = None, "", ""
            try:
                result = self._port.preview(project, recording, role, path, profile, alignment)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error, code = _error_text(exc), _error_code(exc)
            self._previewDone.emit(generation, result, error, key)

        self._run("stream-binding-preview", work)

    def _on_preview(self, generation: int, result: Any, error: str, key: str) -> None:
        if generation != self._generation or key != self._preview_key:
            return
        self._preview_busy = False
        self._preview = result
        self._preview_error = error
        if result is not None and not result.dependents:
            self._accept_stale = False
        self._changed()

    # ---- save

    @Slot(bool)
    def setAcceptStale(self, value: bool) -> None:
        self._accept_stale = bool(value)
        self._changed()

    @Slot(bool)
    def setApplyToOthers(self, value: bool) -> None:
        self._apply_to_others = bool(value)
        self._changed()

    def _can_save(self) -> bool:
        if self._busy_kind or self._step != "check":
            return False
        if self._role == "external_video":
            return self._inspection is not None
        preview = self._preview
        if preview is None or self._preview_busy or preview.blocking:
            return False
        return not preview.dependents or self._accept_stale

    @Slot()
    def save(self) -> None:
        if not self._can_save():
            return
        generation = self._generation
        project, recording, role, path = self._project_id, self._recording_id, self._role, self._path
        profile = None if self._profile is None else {
            "reader": self._profile.get("reader"),
            "columns": dict(self._profile["columns"]),
            "units": dict(self._profile["units"]),
        }
        alignment = None if role == "external_video" else dict(self._alignment)
        accept = self._accept_stale
        self._busy_kind = "saving"
        self._error = ""
        self._changed()

        def work() -> None:
            state, error, code = None, "", ""
            try:
                state = self._port.bind(project, recording, role, path, profile, alignment, accept_stale=accept)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error, code = _error_text(exc), _error_code(exc)
            self._bindDone.emit(generation, state, error, code)

        self._run("stream-binding-save", work)

    def _on_bind(self, generation: int, state: Any, error: str, code: str) -> None:
        if generation != self._generation:
            return
        self._busy_kind = ""
        if error or state is None:
            self._error = error or self.tr("The binding could not be saved.")
            self._changed()
            return
        recording, role = self._recording_id, self._role
        then_batch = self._apply_to_others and role != "external_video"
        self._dlg_open = False
        self._changed()
        self.dialogCloseRequested.emit()
        self.streamsChanged.emit(recording)
        self.notice.emit(
            self.tr("%1 bound to %2.").replace("%1", self.role_name(role)).replace("%2", self._names.get(recording, recording))
        )
        if then_batch:
            self.openBatchFrom(recording, role)

    @Slot()
    def cancel(self) -> None:
        self._generation += 1
        self._dlg_open = False
        self._busy_kind = ""
        self._changed()
        self.dialogCloseRequested.emit()

    # ---- the dict QML reads

    def _file_rows(self) -> list[dict[str, Any]]:
        rows = []
        for item in self._files:
            hint, tone = "", "neutral"
            if item.detached_role:
                hint = self.tr("%1 from the device, unbound").replace("%1", self.role_name(item.detached_role))
            elif item.looks_like:
                hint = self.tr("Looks like %1").replace("%1", self.role_name(item.looks_like))
                tone = "success" if item.looks_like == self._role else "neutral"
            elif item.likeness is None:
                hint = self.tr("Not read")
            else:
                hint = self.tr("Not clear")
            rows.append({
                "path": item.path,
                "name": item.file_name,
                "sizeText": _size_text(item.size_bytes),
                "hint": hint,
                "hintTone": tone,
                "selected": item.path == self._path,
            })
        return rows

    def _field_rows(self) -> list[dict[str, Any]]:
        if self._profile is None:
            return []
        names = self._column_names()
        samples = {column.name: list(column.sample_values) for column in self._inspection.columns}
        columns = self._profile["columns"]
        units = self._profile["units"]
        rows = []
        for spec in self._field_views():
            chosen = columns.get(spec.key)
            offset = 0 if spec.required else 1
            column_index = names.index(chosen) + offset if chosen in names else (-1 if spec.required else 0)
            unit_codes = list(spec.units)
            unit = units.get(spec.key)
            confidence = spec.confidence if chosen == spec.column else "user"
            rows.append({
                "key": spec.key,
                "label": self._field_label(spec.key),
                "required": spec.required,
                "columnOptions": ([] if spec.required else [self.tr("Not used")]) + names,
                "columnIndex": column_index,
                "unitOptions": [self._unit_label(code) for code in unit_codes],
                "unitIndex": unit_codes.index(unit) if unit in unit_codes else -1,
                "fixedUnit": self._fixed_unit(spec.key) if not unit_codes else "",
                "sample": ", ".join(samples.get(chosen, [])[:2]) if chosen else "–",
                "confidenceText": {"high": self.tr("High"), "medium": self.tr("Check"), "low": self.tr("Check")}.get(confidence, "") if chosen else "",
                "confidenceTone": "success" if confidence == "high" else ("warning" if confidence in ("medium", "low") and chosen else "neutral"),
            })
        return rows

    def _reader_text(self) -> str:
        reader = (self._profile or {}).get("reader") or {}
        delimiter = {",": self.tr("comma"), "\t": self.tr("tab"), ";": self.tr("semicolon"), "|": self.tr("bar")}.get(
            reader.get("delimiter", ","), reader.get("delimiter", "")
        )
        return self.tr("%1 separated · %2 · header on line %3 · %4 columns").replace("%1", delimiter).replace(
            "%2", str(reader.get("encoding", "utf-8")).upper()
        ).replace("%3", str(int(reader.get("header_line", 0)) + 1)).replace("%4", str(len(self._column_names())))

    def _bar(self) -> dict[str, Any]:
        preview = self._preview
        if preview is None or preview.recording_start_s is None or preview.stream_first_s is None:
            return {"valid": False}
        rec0, rec1 = preview.recording_start_s, preview.recording_end_s or preview.recording_start_s
        f0, f1 = preview.stream_first_s, preview.stream_last_s if preview.stream_last_s is not None else preview.stream_first_s
        lo, hi = min(rec0, f0), max(rec1, f1)
        span = max(hi - lo, 1e-6)
        ov0, ov1 = max(rec0, f0), min(rec1, f1)
        return {
            "valid": True,
            "recX": (rec0 - lo) / span, "recW": max(0.004, (rec1 - rec0) / span),
            "fileX": (f0 - lo) / span, "fileW": max(0.004, (f1 - f0) / span),
            "overlap": ov1 > ov0,
            "ovX": (ov0 - lo) / span if ov1 > ov0 else 0.0,
            "ovW": max(0.004, (ov1 - ov0) / span) if ov1 > ov0 else 0.0,
            "axis": [_clock(lo + span * k / 4) for k in range(5)],
        }

    def _preview_dict(self) -> dict[str, Any]:
        preview = self._preview
        if preview is None:
            return {"ready": False}
        codes = {code for code, _ in preview.issues}
        severity = dict(preview.issues)
        kpis = [
            {"label": self.tr("Rows read"), "value": f"{preview.rows_read:,}", "tone": "danger" if "no_rows" in codes else ""},
            {"label": self.tr("Inside the recording"), "value": f"{preview.rows_in_recording:,}", "tone": "danger" if "no_overlap" in codes else ""},
            {"label": self.tr("Share of rows inside"), "value": _pct(preview.inside_ratio), "tone": "danger" if "no_overlap" in codes else ("warning" if "low_overlap" in codes else "")},
            {"label": self.tr("Recording covered"), "value": _pct(preview.recording_coverage), "tone": "danger" if "no_overlap" in codes else ""},
            {"label": self.tr("Sample rate"), "value": _rate_text(preview.rate_hz), "tone": "warning" if "rate_implausible" in codes else ""},
        ]
        issues = []
        for code, sev in preview.issues:
            title, sub = self._issue_text(code)
            issues.append({"title": title, "sub": sub, "tone": "danger" if sev == "blocking" else "warning"})
        if "no_overlap" not in codes and "no_rows" not in codes:
            issues.append({"title": self.tr("The times overlap the recording"), "sub": "", "tone": "success"})
        if "rate_implausible" not in codes:
            issues.append({"title": self.tr("The sample rate is plausible"), "sub": _rate_text(preview.rate_hz), "tone": "success"})
        rows = [dict(row) for row in preview.sample_rows[:SAMPLE_ROWS]]
        headers = [key for key in (rows[0].keys() if rows else []) if key != "t_source_ns"]
        if "t_session_us" in headers:
            headers.remove("t_session_us")
            headers.insert(0, "t_session_us")
        sample = [
            [f"{int(row[h]) / 1e6:.3f}" if h == "t_session_us" and row.get(h, "").lstrip("-").isdigit() else row.get(h, "") for h in headers]
            for row in rows
        ]
        return {
            "ready": True,
            "blocking": preview.blocking,
            "kpis": kpis,
            "issues": sorted(issues, key=lambda item: {"danger": 0, "warning": 1, "success": 2}[item["tone"]]),
            "sampleHeaders": [self.tr("Recording time (s)") if h == "t_session_us" else h for h in headers],
            "sampleRows": sample,
            "dependents": [self._kind_text(kind) for kind in preview.dependents],
            "noteText": self.tr("%1 of %2 rows fall inside the recording.").replace("%1", f"{preview.rows_in_recording:,}").replace("%2", f"{preview.rows_written:,}"),
            "noteTone": "danger" if preview.blocking else ("warning" if severity else "success"),
        }

    def _dialog_dict(self) -> dict[str, Any]:
        steps = self._steps()
        inspection = self._inspection
        video = {}
        if self._role == "external_video" and inspection is not None:
            video = {
                "path": self._path,
                "size": f"{inspection.video_width or 0} × {inspection.video_height or 0}",
                "duration": _clock(inspection.video_duration_s),
                "recording": _clock(inspection.recording_duration_s),
            }
        timeline_known = bool(getattr(inspection, "recording_start_utc_known", False))
        missing = self._missing_required()
        return {
            "open": self._dlg_open,
            "recordingId": self._recording_id,
            "recordingName": self._names.get(self._recording_id, self._recording_id),
            "role": self._role,
            "roleIndex": STREAM_ROLES.index(self._role),
            "roleName": self.role_name(self._role),
            "step": self._step,
            "stepIndex": steps.index(self._step),
            "stepLabels": (
                [self.tr("1 Choose file"), self.tr("2 Check and save")] if self._role == "external_video"
                else [self.tr("1 Choose file"), self.tr("2 Columns"), self.tr("3 Time"), self.tr("4 Check and save")]
            ),
            "files": self._file_rows(),
            "filesLoading": self._files_loading,
            "filePath": self._path,
            "fileName": self._path.replace("\\", "/").rsplit("/", 1)[-1] if self._path else "",
            "fields": self._field_rows(),
            "readerText": self._reader_text() if self._profile is not None else "",
            "missingText": ", ".join(self._field_label(key) for key in missing),
            "alignMode": self._alignment.get("mode", "utc"),
            "utcKnown": timeline_known,
            "offsetText": self._offset_text,
            "offsetValid": self._offset_valid(),
            "startText": self._start_text,
            "previewBusy": self._preview_busy,
            "previewError": self._preview_error,
            "preview": self._preview_dict(),
            "bar": self._bar(),
            "video": video,
            "acceptStale": self._accept_stale,
            "applyToOthers": self._apply_to_others,
            "busy": bool(self._busy_kind),
            "busyKind": self._busy_kind,
            "error": self._error,
            "canNext": (
                (self._step == "file" and bool(self._path) and not self._busy_kind)
                or (self._step == "columns" and not missing)
                or (self._step == "time" and self._offset_valid())
            ),
            "canSave": self._can_save(),
        }

    @Property("QVariant", notify=dialogChanged)
    def dialog(self) -> dict[str, Any]:
        return self._dialog_dict()

    # ============================================================== unbind

    def _reset_unbind(self) -> None:
        self._unbind = {"open": False, "recordingId": "", "role": "", "dependents": [], "loading": False, "busy": False, "error": ""}

    def _unbind_dict(self) -> dict[str, Any]:
        state = dict(self._unbind)
        recording, role = state["recordingId"], state["role"]
        state["title"] = self.tr("Unbind %1 from %2?").replace("%1", self.role_name(role)).replace(
            "%2", self._names.get(recording, recording)
        ) if role else ""
        state["body"] = self.tr(
            "The analysis stops using this file. The file itself is not deleted, and you can bind it again later."
        )
        state["dependentsText"] = ", ".join(self._kind_text(kind) for kind in state["dependents"])
        return state

    @Property("QVariant", notify=unbindChanged)
    def unbind(self) -> dict[str, Any]:
        return self._unbind_dict()

    @Slot(str, str)
    def requestUnbind(self, recording_id: str, role: str) -> None:
        if role not in STREAM_ROLES or self._port is None:
            return
        self._unbind_generation += 1
        generation = self._unbind_generation
        self._unbind = {"open": True, "recordingId": str(recording_id), "role": role, "dependents": [], "loading": True, "busy": False, "error": ""}
        self.unbindChanged.emit()
        self.unbindOpenRequested.emit()
        project = self._project_id

        def work() -> None:
            found, error = None, ""
            try:
                found = self._port.dependents(project, recording_id, role)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._dependentsDone.emit(generation, found, error)

        self._run("stream-binding-dependents", work)

    def _on_dependents(self, generation: int, found: Any, error: str) -> None:
        if generation != self._unbind_generation:
            return
        self._unbind["loading"] = False
        self._unbind["dependents"] = list(found or ())
        self._unbind["error"] = error
        self.unbindChanged.emit()

    @Slot()
    def confirmUnbind(self) -> None:
        state = self._unbind
        if not state["open"] or state["loading"] or state["busy"]:
            return
        generation = self._unbind_generation
        project, recording, role = self._project_id, state["recordingId"], state["role"]
        accept = bool(state["dependents"])
        state["busy"] = True
        state["error"] = ""
        self.unbindChanged.emit()

        def work() -> None:
            result, error = None, ""
            try:
                result = self._port.unbind(project, recording, role, accept_stale=accept)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._unbindDone.emit(generation, result, error)

        self._run("stream-binding-unbind", work)

    def _on_unbind(self, generation: int, result: Any, error: str) -> None:
        if generation != self._unbind_generation:
            return
        state = self._unbind
        state["busy"] = False
        if error or result is None:
            state["error"] = error or self.tr("The stream could not be unbound.")
            self.unbindChanged.emit()
            return
        recording, role = state["recordingId"], state["role"]
        state["open"] = False
        self.unbindChanged.emit()
        self.unbindCloseRequested.emit()
        self.streamsChanged.emit(recording)
        self.notice.emit(self.tr("%1 unbound from %2.").replace("%1", self.role_name(role)).replace("%2", self._names.get(recording, recording)))

    @Slot()
    def cancelUnbind(self) -> None:
        if not self._unbind["open"]:
            return
        self._unbind_generation += 1
        self._unbind["open"] = False
        self.unbindChanged.emit()
        self.unbindCloseRequested.emit()

    @Slot(str, str)
    def dismissStale(self, recording_id: str, role: str) -> None:
        if self._port is None:
            return
        project = self._project_id

        def work() -> None:
            try:
                self._port.dismiss_stale(project, recording_id, role)
            except Exception as exc:  # noqa: BLE001 - nothing to show; the mark stays
                logger.warning("Stream binding: clearing the stale note failed: %s", exc)
                return
            self._staleDone.emit(recording_id)

        self._run("stream-binding-dismiss", work)

    # =============================================================== batch

    def _reset_batch(self) -> None:
        self._batch_open = False
        self._batch_role = "gps"
        self._batch_rule: Any = None
        self._batch_base = "recording"
        self._batch_pattern = ""
        self._batch_auto = True
        self._batch_checks: list[Any] = []
        self._batch_matches: dict[str, Any] = {}
        self._batch_choices: dict[str, str] = {}
        self._batch_checked: set[str] = set()
        self._batch_busy = ""
        self._batch_progress = (0, 0)
        self._batch_error = ""
        self._batch_empty = ""
        self._batch_result = ""

    def _batch_changed(self) -> None:
        self.batchChanged.emit()

    @Slot()
    def openBatch(self) -> None:
        """Header button: start from a saved rule, else from a binding made by hand."""
        self.openBatchFrom("", "")

    @Slot(str, str)
    def openBatchFrom(self, recording_id: str, role: str) -> None:
        if self._port is None:
            return
        self._batch_cancel.set()
        self._batch_generation += 1
        self._reset_batch()
        self._batch_open = True
        if role in STREAM_ROLES and role != "external_video":
            self._batch_role = role
        self._load_rule(recording_id)
        self.batchOpenRequested.emit()

    @Slot(int)
    def setBatchRole(self, index: int) -> None:
        roles = STREAM_ROLES[:3]
        if 0 <= index < len(roles) and roles[index] != self._batch_role and not self._batch_busy == "applying":
            self._batch_cancel.set()
            self._batch_generation += 1
            role = roles[index]
            self._reset_batch()
            self._batch_open = True
            self._batch_role = role
            self._load_rule("")

    def _load_rule(self, recording_id: str) -> None:
        generation = self._batch_generation
        project, role, order = self._project_id, self._batch_role, list(self._order)
        self._batch_busy = "rule"
        self._batch_changed()

        def work() -> None:
            rule, error = None, ""
            try:
                saved = {item.role: item for item in self._port.list_rules(project)}
                if recording_id:
                    rule = self._port.rule_from_binding(project, recording_id, role)
                    if role in saved:
                        rule = _with(rule, auto_apply=saved[role].auto_apply)
                elif role in saved:
                    rule = saved[role]
                else:
                    for rid in order:
                        streams = {s.role: s for s in self._port.list_streams(project, rid)}
                        if streams.get(role) is not None and streams[role].status == "bound":
                            rule = self._port.rule_from_binding(project, rid, role)
                            break
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._batchRuleDone.emit(generation, rule, error)

        self._run("stream-binding-rule", work)

    def _on_batch_rule(self, generation: int, rule: Any, error: str) -> None:
        if generation != self._batch_generation:
            return
        self._batch_busy = ""
        self._batch_error = error
        if rule is None:
            self._batch_rule = None
            self._batch_empty = self.tr(
                "Bind a %1 file in one recording first. Its file name, columns and time settings become the rule."
            ).replace("%1", self.role_name(self._batch_role))
            self._batch_changed()
            return
        self._batch_rule = rule
        self._batch_base = rule.base
        self._batch_pattern = rule.pattern
        self._batch_auto = rule.auto_apply
        self._batch_changed()
        self.refreshBatch()

    @Slot(int)
    def setBatchBase(self, index: int) -> None:
        base = ("recording", "workspace")[index] if index in (0, 1) else self._batch_base
        if base != self._batch_base:
            self._batch_base = base
            self._batch_changed()

    @Slot(str)
    def setBatchPattern(self, text: str) -> None:
        if text != self._batch_pattern:
            self._batch_pattern = text
            self._batch_changed()

    @Slot(bool)
    def setBatchAutoApply(self, value: bool) -> None:
        self._batch_auto = bool(value)
        self._batch_changed()

    def _current_rule(self) -> Any:
        if self._batch_rule is None:
            return None
        return _with(self._batch_rule, base=self._batch_base, pattern=self._batch_pattern.strip(), auto_apply=self._batch_auto)

    @Slot()
    def refreshBatch(self) -> None:
        rule = self._current_rule()
        if rule is None or self._batch_busy == "applying":
            return
        self._batch_cancel.set()
        self._batch_cancel = threading.Event()
        cancel = self._batch_cancel
        self._batch_generation += 1
        generation = self._batch_generation
        project = self._project_id
        self._batch_busy = "checking"
        self._batch_error = ""
        self._batch_result = ""
        self._batch_progress = (0, len(self._order))
        self._batch_changed()

        def work() -> None:
            checks, error = None, ""
            try:
                matches = self._port.match_rule(project, rule)
                choices = {m.recording_id: m.files[0] for m in matches if m.status == "ambiguous" and m.files}
                checks = (
                    self._port.preview_rule(
                        project, rule, None, files=choices or None,
                        should_cancel=cancel.is_set,
                        on_progress=lambda done, total: self._batchProgress.emit(generation, done, total),
                    ),
                    {m.recording_id: m for m in matches},
                    choices,
                )
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._batchChecksDone.emit(generation, checks, error)

        self._run("stream-binding-batch-check", work)

    def _on_batch_progress(self, generation: int, done: int, total: int) -> None:
        if generation == self._batch_generation:
            self._batch_progress = (done, total)
            self._batch_changed()

    def _on_batch_checks(self, generation: int, result: Any, error: str) -> None:
        if generation != self._batch_generation:
            return
        self._batch_busy = ""
        self._batch_error = error
        if result is None:
            self._batch_checks = []
            self._batch_changed()
            return
        checks, matches, choices = result
        self._batch_matches = matches
        self._batch_choices = dict(choices)
        self._batch_checks = list(checks)
        self._batch_checked = {
            item.recording_id
            for item in checks
            if item.status in ("ready", "warning") and item.current_status in ("missing", "broken")
        }
        self._batch_changed()

    @Slot(int, bool)
    def setBatchRowChecked(self, row: int, value: bool) -> None:
        if not 0 <= row < len(self._batch_checks):
            return
        item = self._batch_checks[row]
        if item.status not in ("ready", "warning"):
            return
        if value:
            self._batch_checked.add(item.recording_id)
        else:
            self._batch_checked.discard(item.recording_id)
        self._batch_changed()

    @Slot(int, int)
    def setBatchRowFile(self, row: int, index: int) -> None:
        if not 0 <= row < len(self._batch_checks):
            return
        item = self._batch_checks[row]
        files = list(item.files)
        if 0 <= index < len(files) and self._batch_choices.get(item.recording_id) != files[index]:
            self._batch_choices[item.recording_id] = files[index]
            self._recheck_row(row)

    @Slot(int)
    def browseBatchRow(self, row: int) -> None:
        if not 0 <= row < len(self._batch_checks):
            return
        picked = self._pick(
            self.tr("Choose the %1 file").replace("%1", self.role_name(self._batch_role)),
            self.tr("Data files (%1)").replace("%1", MARKER_FILTER if self._batch_role == "markers" else TABLE_FILTER),
        )
        if picked:
            self._batch_choices[self._batch_checks[row].recording_id] = picked
            self._recheck_row(row)

    def _recheck_row(self, row: int) -> None:
        rule = self._current_rule()
        if rule is None:
            return
        recording = self._batch_checks[row].recording_id
        generation = self._batch_generation
        project, files = self._project_id, dict(self._batch_choices)
        self._batch_busy = "checking"
        self._batch_changed()

        def work() -> None:
            result, error = None, ""
            try:
                fresh = self._port.preview_rule(project, rule, (recording,), files=files)
                merged = [fresh[0] if item.recording_id == recording and fresh else item for item in self._batch_checks]
                result = (merged, self._batch_matches, files)
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._batchChecksDone.emit(generation, result, error)

        self._run("stream-binding-batch-row", work)

    @Slot()
    def saveRuleOnly(self) -> None:
        rule = self._current_rule()
        if rule is None or self._batch_busy:
            return
        try:
            self._batch_rule = self._port.save_rule(self._project_id, rule)
        except Exception as exc:  # noqa: BLE001 - shown in the dialog
            self._batch_error = _error_text(exc)
            self._batch_changed()
            return
        self.notice.emit(self.tr("Rule for %1 saved.").replace("%1", self.role_name(self._batch_role)))
        self.cancelBatch()

    @Slot()
    def applyBatch(self) -> None:
        rule = self._current_rule()
        targets = [item.recording_id for item in self._batch_checks if item.recording_id in self._batch_checked]
        if rule is None or not targets or self._batch_busy:
            return
        generation = self._batch_generation
        project = self._project_id
        files = {rid: path for rid, path in self._batch_choices.items() if rid in targets}
        self._batch_busy = "applying"
        self._batch_progress = (0, len(targets))
        self._batch_error = ""
        self._batch_changed()

        def work() -> None:
            outcomes, error = None, ""
            try:
                self._port.save_rule(project, rule)
                outcomes = self._port.apply_rule(
                    project, rule, tuple(targets), files=files or None, accept_stale=True,
                    on_progress=lambda done, total: self._batchProgress.emit(generation, done, total),
                )
            except Exception as exc:  # noqa: BLE001 - shown in the dialog
                error = _error_text(exc)
            self._batchApplyDone.emit(generation, outcomes, error)

        self._run("stream-binding-batch-apply", work)

    def _on_batch_apply(self, generation: int, outcomes: Any, error: str) -> None:
        if generation != self._batch_generation:
            return
        self._batch_busy = ""
        if error or outcomes is None:
            self._batch_error = error or self.tr("The files could not be bound.")
            self._batch_changed()
            return
        bound = [item for item in outcomes if item.status == "bound"]
        failed = [item for item in outcomes if item.status == "failed"]
        for item in bound:
            self.streamsChanged.emit(item.recording_id)
        if failed:
            self._batch_result = self.tr("%1 bound, %2 failed: %3").replace("%1", str(len(bound))).replace(
                "%2", str(len(failed))
            ).replace("%3", "; ".join(f"{self._names.get(i.recording_id, i.recording_id)}: {i.message or i.reason}" for i in failed))
            self._batch_changed()
            self.refreshBatch()
            return
        self.notice.emit(self.tr("%1 recording(s) bound.").replace("%1", str(len(bound))))
        self.cancelBatch()

    @Slot()
    def cancelBatch(self) -> None:
        self._batch_cancel.set()
        self._batch_generation += 1
        self._batch_open = False
        self._batch_busy = ""
        self._batch_changed()
        self.batchCloseRequested.emit()

    def _batch_row(self, index: int, item: Any) -> dict[str, Any]:
        files = list(item.files)
        chosen = self._batch_choices.get(item.recording_id) or item.file
        badge, tone, sub = "", "neutral", ""
        status = item.status
        if status == "ready":
            badge, tone = self.tr("Can bind"), "success"
        elif status == "warning":
            badge, tone = self.tr("Warning"), "warning"
            sub = "; ".join(self._issue_text(code)[0] for code in item.issues)
        elif status == "blocked":
            badge, tone = self.tr("Blocked"), "danger"
            sub = "; ".join(self._issue_text(code)[0] for code in item.issues)
        elif status == "unchanged":
            badge, sub = self.tr("Unchanged"), self.tr("This file is bound already")
        elif status == "error":
            badge, tone, sub = self.tr("Error"), "danger", item.error_code or ""
        notes = []
        if len(files) > 1:
            notes.append(self.tr("%1 files found; check the one chosen").replace("%1", str(len(files))))
        if status in ("ready", "warning") and item.current_status in ("native", "bound"):
            notes.append(self.tr("replaces the file used now"))
        if item.dependents and status in ("ready", "warning"):
            notes.append(self.tr("%1 will be marked out of date").replace("%1", ", ".join(self._kind_text(k) for k in item.dependents)))
        sub = "; ".join(part for part in [sub, *notes] if part)
        return {
            "recordingId": item.recording_id,
            "name": self._names.get(item.recording_id, item.recording_id),
            "participant": item.participant_id or "–",
            "currentStatus": item.current_status,
            "currentText": self._status_text(item.current_status),
            "fileText": (chosen or "").replace("\\", "/").split("/recordings/", 1)[-1].split("/", 1)[-1] if chosen else "",
            "files": [path.replace("\\", "/").rsplit("/", 1)[-1] for path in files],
            "fileIndex": files.index(chosen) if chosen in files else -1,
            "found": status not in ("no_match",),
            "badge": badge,
            "tone": tone,
            "sub": sub,
            "checked": item.recording_id in self._batch_checked,
            "enabled": status in ("ready", "warning") and not self._batch_busy,
        }

    def _batch_dict(self) -> dict[str, Any]:
        rows = [self._batch_row(i, item) for i, item in enumerate(self._batch_checks)]
        counts = {key: sum(1 for item in self._batch_checks if item.status == key) for key in ("ready", "warning", "blocked", "no_match")}
        checked = len(self._batch_checked)
        done, total = self._batch_progress
        return {
            "open": self._batch_open,
            "role": self._batch_role,
            "roleIndex": STREAM_ROLES.index(self._batch_role),
            "roleName": self.role_name(self._batch_role),
            "hasRule": self._batch_rule is not None,
            "emptyText": self._batch_empty,
            "baseIndex": 0 if self._batch_base == "recording" else 1,
            "pattern": self._batch_pattern,
            "autoApply": self._batch_auto,
            "busy": bool(self._batch_busy),
            "busyKind": self._batch_busy,
            "progressText": self.tr("Checking %1 of %2…").replace("%1", str(done)).replace("%2", str(total)) if self._batch_busy == "checking"
            else (self.tr("Binding %1 of %2…").replace("%1", str(done)).replace("%2", str(total)) if self._batch_busy == "applying" else ""),
            "rows": rows,
            "summary": self.tr("Found %1 · can bind %2 · warnings %3 · blocked %4 · not found %5").replace(
                "%1", str(len(rows) - counts["no_match"])
            ).replace("%2", str(counts["ready"])).replace("%3", str(counts["warning"])).replace("%4", str(counts["blocked"])).replace(
                "%5", str(counts["no_match"])
            ) if rows else "",
            "applyText": self.tr("Bind %1 recording(s)").replace("%1", str(checked)),
            "canApply": checked > 0 and not self._batch_busy,
            "error": self._batch_error,
            "result": self._batch_result,
        }

    @Property("QVariant", notify=batchChanged)
    def batch(self) -> dict[str, Any]:
        return self._batch_dict()


def _with(rule: Any, **changes: Any) -> Any:
    """A copy of a frozen rule view with some fields changed."""
    from dataclasses import replace

    return replace(rule, **changes)


__all__ = ["STREAM_ROLES", "StreamBindingViewModel"]
