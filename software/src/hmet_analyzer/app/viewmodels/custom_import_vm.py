"""View model of the "Add unsupported data" wizard (X1).

Steps: source -> notice -> analysing -> mapping -> check. The flow object (Bridge,
``hmet_analyzer.agent.flows.custom_import.CustomImportFlow``) does the work; this
class only keeps the wizard state, runs slow calls on worker threads and turns
codes into the text the dialog shows. Every choice the user makes comes from a
list built here, so no free text reaches a rule except the names.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.viewmodels._base import PageViewModel

logger = logging.getLogger(__name__)

STEPS = ("source", "notice", "analysing", "mapping", "check")
STEP_INDEX = {"source": 0, "notice": 1, "analysing": 2, "mapping": 2, "check": 3}
VENDORS = ("pupil_labs", "tobii", "other")
VENDOR_NAMES = {"pupil_labs": "Pupil Labs", "tobii": "Tobii"}
TARGETS = ("timestamp", "gaze", "validity", "left_pupil", "right_pupil")
UNITS = ("s", "ms", "us", "ns")
UNIT_MS = {"s": 1000.0, "ms": 1.0, "us": 0.001, "ns": 0.000001}
SPACES = ("px", "normalized_top_left", "normalized_bottom_left")
RATE_MIN_HZ = 30.0
RATE_MAX_HZ = 2000.0
THRESHOLD_DEFAULT = 0.6
MAX_FOLDER_ROWS = 12
SPOT_WIDTH = 320


def _size_text(size: int) -> str:
    value = float(max(0, int(size)))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _pct(value: float | None) -> str:
    if value is None:
        return "–"
    return f"{value * 100:.0f}%"


def _rate_text(rate: float | None) -> str:
    if rate is None:
        return "–"
    if rate >= 10:
        return f"{rate:.0f} Hz"
    if rate >= 1:
        return f"{rate:.1f} Hz"
    if rate >= 0.001:
        return f"{rate * 1000:.1f} mHz"
    return f"{rate * 1_000_000:.1f} µHz"


def _clock_text(seconds: float) -> str:
    seconds = max(0.0, seconds)
    minutes = int(seconds // 60)
    return f"{minutes}:{seconds - minutes * 60:04.1f}"


class CustomImportViewModel(PageViewModel):
    """Wizard state for one custom device. Also lists, renames and removes saved devices."""

    stateChanged = Signal()
    devicesChanged = Signal()
    # Emitted after a save: adapter id, display name. The New Project form selects it.
    deviceSaved = Signal(str, str)
    deviceRemoved = Signal(str)
    # Bootstrap refreshes the shared device-name table on this.
    devicesUpdated = Signal()
    openRequested = Signal()
    closeRequested = Signal()

    # Worker -> GUI thread (queued).
    _analysisProgress = Signal(int, str, int, int)
    _analysisDone = Signal(int, object, str)
    _reselectDone = Signal(int, object, str)
    _checkDone = Signal(int, object, object, object, str)

    def __init__(
        self,
        flow: Any = None,
        *,
        frame_grabber: Callable[[str, int, int, int], Any] | None = None,
        work_dir: Path | None = None,
        folder_picker: Callable[[str], str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._flow = flow
        self._frame_grabber = frame_grabber
        self._work_dir = Path(work_dir) if work_dir else None
        self._folder_picker = folder_picker
        self._generation = 0
        self._cancel = threading.Event()
        self._devices: list[dict[str, Any]] = []
        self._analysisProgress.connect(self._on_progress)
        self._analysisDone.connect(self._on_analysis_done)
        self._reselectDone.connect(self._on_reselect_done)
        self._checkDone.connect(self._on_check_done)
        self._reset_state()
        self.refresh_devices()

    def attach(
        self,
        flow: Any,
        *,
        frame_grabber: Callable[[str, int, int, int], Any] | None = None,
        work_dir: Path | None = None,
    ) -> None:
        """Late wiring: the New Project page is built before the flow exists."""
        self._flow = flow
        if frame_grabber is not None:
            self._frame_grabber = frame_grabber
        if work_dir is not None:
            self._work_dir = Path(work_dir)
        self.refresh_devices()

    # ------------------------------------------------------------------ state

    def _reset_state(self) -> None:
        self._step = "source"
        self._vendor = "pupil_labs"
        self._vendor_other = ""
        self._model_name = ""
        self._folder = ""
        self._folder_files: list[Any] = []
        self._notice_accepted = False
        self._busy_kind = ""  # "analysing" | "reselect" | "check" | "save"
        self._progress_rows: list[dict[str, Any]] = []
        self._model_line = ""
        self._draft: Any = None
        self._rows: dict[str, dict[str, Any]] = {}
        self._edited: set[str] = set()
        self._error_text = ""
        self._trial: Any = None
        self._trial_rule: Any = None
        self._spot_frames: list[dict[str, Any]] = []
        self._device_name = ""
        self._editing_id = ""

    def _changed(self) -> None:
        self.stateChanged.emit()

    @property
    def flow(self) -> Any:
        return self._flow

    # ------------------------------------------------------------------ devices

    def refresh_devices(self) -> None:
        devices: list[dict[str, Any]] = []
        if self._flow is not None:
            try:
                rules = list(self._flow.list_devices())
            except Exception as exc:  # noqa: BLE001 - an unreadable folder lists nothing
                logger.warning("Custom import: cannot list saved devices: %s", exc)
                rules = []
            for rule in rules:
                created = str(getattr(rule, "created_at", "") or "")[:10]
                maker = " ".join(
                    part for part in (str(rule.vendor_name or ""), str(rule.model_name or "")) if part
                )
                maker = maker or self.tr("Custom device")
                detail = self.tr("%1 · added %2").replace("%1", maker).replace("%2", created) if created else maker
                devices.append({"id": str(rule.adapter_id), "name": str(rule.display_name), "detail": detail})
        devices.sort(key=lambda item: item["name"].casefold())
        self._devices = devices
        self.devicesChanged.emit()
        self.devicesUpdated.emit()

    def device_names(self) -> dict[str, str]:
        return {item["id"]: item["name"] for item in self._devices}

    @Property("QVariantList", notify=devicesChanged)
    def devices(self) -> list[dict[str, Any]]:
        return list(self._devices)

    @Property(bool, notify=devicesChanged)
    def available(self) -> bool:
        return self._flow is not None

    @Slot(str, str, result=bool)
    def renameDevice(self, adapter_id: str, name: str) -> bool:
        name = " ".join(str(name or "").split())
        if self._flow is None or not name:
            return False
        try:
            self._flow.rename(adapter_id, name)
        except Exception as exc:  # noqa: BLE001 - shown as a notice
            logger.warning("Custom import: rename failed: %s", exc)
            self.set_error(self.tr("The device could not be renamed."))
            return False
        self.refresh_devices()
        return True

    @Slot(str, result=bool)
    def removeDevice(self, adapter_id: str) -> bool:
        if self._flow is None:
            return False
        try:
            self._flow.delete(adapter_id)
        except Exception as exc:  # noqa: BLE001 - shown as a notice
            logger.warning("Custom import: remove failed: %s", exc)
            self.set_error(self.tr("The device could not be removed."))
            return False
        self.refresh_devices()
        self.deviceRemoved.emit(adapter_id)
        return True

    @Slot(str, result=str)
    def deviceNameFor(self, adapter_id: str) -> str:
        for item in self._devices:
            if item["id"] == adapter_id:
                return item["name"]
        return ""

    # ------------------------------------------------------------------ open / close

    @Slot()
    def start(self) -> None:
        """Open the wizard for a new device."""
        self._abandon()
        self._reset_state()
        self._changed()
        self.openRequested.emit()

    @Slot(str)
    def editDevice(self, adapter_id: str) -> None:
        """Open the wizard to map a saved device again. Saving replaces that device."""
        rule = None
        if self._flow is not None:
            rule = next((item for item in self._flow.list_devices() if item.adapter_id == adapter_id), None)
        if rule is None:
            return
        self._abandon()
        self._reset_state()
        vendor_name = str(rule.vendor_name or "")
        vendor = next((key for key, name in VENDOR_NAMES.items() if name.casefold() == vendor_name.casefold()), "other")
        self._vendor = vendor
        self._vendor_other = vendor_name if vendor == "other" else ""
        self._model_name = str(rule.model_name or "")
        self._device_name = str(rule.display_name or "")
        self._editing_id = str(rule.adapter_id)
        self._changed()
        self.openRequested.emit()

    @Slot()
    def cancel(self) -> None:
        self._abandon()
        self._reset_state()
        self._changed()
        self.closeRequested.emit()

    def _abandon(self) -> None:
        """Drop the running worker's result and ask it to stop between steps."""
        self._generation += 1
        self._cancel.set()
        self._cancel = threading.Event()

    # ------------------------------------------------------------------ properties

    @Property(str, notify=stateChanged)
    def step(self) -> str:
        return self._step

    @Property(int, notify=stateChanged)
    def stepIndex(self) -> int:
        return STEP_INDEX.get(self._step, 0)

    @Property(bool, notify=stateChanged)
    def editing(self) -> bool:
        return bool(self._editing_id)

    @Property(bool, notify=stateChanged)
    def working(self) -> bool:
        return bool(self._busy_kind)

    @Property(str, notify=stateChanged)
    def busyKind(self) -> str:
        return self._busy_kind

    @Property(str, notify=stateChanged)
    def errorText(self) -> str:
        return self._error_text

    @Property(str, notify=stateChanged)
    def vendor(self) -> str:
        return self._vendor

    @Slot(str)
    def setVendor(self, vendor: str) -> None:
        if vendor in VENDORS and vendor != self._vendor:
            self._vendor = vendor
            self._changed()

    @Property(str, notify=stateChanged)
    def vendorOther(self) -> str:
        return self._vendor_other

    @Slot(str)
    def setVendorOther(self, text: str) -> None:
        if text != self._vendor_other:
            self._vendor_other = text
            self._changed()

    @Property(str, notify=stateChanged)
    def modelName(self) -> str:
        return self._model_name

    @Slot(str)
    def setModelName(self, text: str) -> None:
        if text != self._model_name:
            self._model_name = text
            self._changed()

    @Property(str, notify=stateChanged)
    def folder(self) -> str:
        return self._folder

    @Slot(str)
    def setFolder(self, path: str) -> None:
        path = str(path or "").strip()
        if path == self._folder:
            return
        self._folder = path
        self._folder_files = []
        self._error_text = ""
        if path and self._flow is not None:
            self._folder_files = list(self._flow.list_files(Path(path)))
            if not self._folder_files:
                if Path(path).is_dir():
                    self._error_text = self.tr("No readable files were found in this folder.")
                else:
                    self._error_text = self.tr("This folder does not exist.")
        self._changed()

    @Slot()
    def browseFolder(self) -> None:
        if self._folder_picker is not None:
            selected = self._folder_picker(self._folder)
        else:
            selected = QFileDialog.getExistingDirectory(
                None, self.tr("Select one sample recording folder"), self._folder or ""
            )
        if selected:
            self.setFolder(selected)

    @Property("QVariantList", notify=stateChanged)
    def folderFiles(self) -> list[dict[str, Any]]:
        kinds = {
            "table": self.tr("table"),
            "jsonl": self.tr("JSON lines"),
            "video": self.tr("video"),
        }
        rows = [
            {"name": item.path, "kind": item.kind, "kindText": kinds.get(item.kind, item.kind), "size": _size_text(item.size_bytes)}
            for item in self._folder_files[:MAX_FOLDER_ROWS]
        ]
        extra = len(self._folder_files) - MAX_FOLDER_ROWS
        if extra > 0:
            rows.append({"name": self.tr("and %1 more files").replace("%1", str(extra)), "kind": "more", "kindText": "", "size": ""})
        return rows

    @Property(bool, notify=stateChanged)
    def noticeAccepted(self) -> bool:
        return self._notice_accepted

    @Slot(bool)
    def setNoticeAccepted(self, value: bool) -> None:
        if bool(value) != self._notice_accepted:
            self._notice_accepted = bool(value)
            self._changed()

    @Property(bool, notify=stateChanged)
    def canGoNext(self) -> bool:
        if self._busy_kind:
            return False
        if self._step == "source":
            has_vendor = self._vendor != "other" or bool(self._vendor_other.strip())
            return has_vendor and bool(self._folder_files)
        if self._step == "notice":
            return self._notice_accepted
        if self._step == "mapping":
            return self._draft is not None
        if self._step == "check":
            return self._trial is not None and not self._trial.blocking and bool(self._device_name.strip())
        return False

    # ------------------------------------------------------------------ navigation

    @Slot()
    def next(self) -> None:
        if not self.canGoNext:
            return
        if self._step == "source":
            self._step = "notice"
            self._error_text = ""
            self._changed()
        elif self._step == "notice":
            self._start_analysis()
        elif self._step == "mapping":
            self.runCheck()
        elif self._step == "check":
            self.save()

    @Slot()
    def back(self) -> None:
        if self._step == "notice":
            self._step = "source"
        elif self._step == "analysing":
            self._abandon()
            self._busy_kind = ""
            self._step = "notice"
        elif self._step == "mapping":
            self._step = "notice"
        elif self._step == "check":
            self._abandon()
            self._busy_kind = ""
            self._step = "mapping"
        else:
            return
        self._error_text = ""
        self._changed()

    # ------------------------------------------------------------------ analysis

    def _vendor_name(self) -> str:
        if self._vendor == "other":
            return " ".join(self._vendor_other.split())
        return VENDOR_NAMES[self._vendor]

    def _vendor_hint(self) -> str:
        return " ".join(part for part in (self._vendor_name(), " ".join(self._model_name.split())) if part)

    def _progress_template(self) -> list[dict[str, Any]]:
        return [
            {"key": "list", "label": self.tr("List the files"), "state": "pending", "detail": ""},
            {"key": "sniff", "label": self.tr("Read the tables"), "state": "pending", "detail": ""},
            {"key": "files", "label": self.tr("Choose the gaze file, video and frame times"), "state": "pending", "detail": ""},
            {"key": "timestamp", "label": self.tr("Time column"), "state": "pending", "detail": ""},
            {"key": "gaze", "label": self.tr("Gaze point"), "state": "pending", "detail": ""},
            {"key": "validity", "label": self.tr("Valid sample"), "state": "pending", "detail": ""},
            {"key": "pupil", "label": self.tr("Pupil size"), "state": "pending", "detail": ""},
        ]

    def _start_analysis(self) -> None:
        if self._flow is None:
            self._error_text = self.tr("Custom import is not available in this version.")
            self._changed()
            return
        self._abandon()
        generation = self._generation
        cancel = self._cancel
        self._step = "analysing"
        self._busy_kind = "analysing"
        self._error_text = ""
        self._progress_rows = self._progress_template()
        self._model_line = self.tr("Looking for a local model…")
        self._changed()
        folder = Path(self._folder)
        vendor_hint = self._vendor_hint()

        def work() -> None:
            draft, error = None, ""
            try:
                draft = self._flow.analyze(
                    folder,
                    vendor_hint=vendor_hint,
                    cancel=cancel.is_set,
                    progress=lambda stage, done, total: self._analysisProgress.emit(generation, stage, done, total),
                )
            except Exception as exc:  # noqa: BLE001 - FlowCancelled included; mapped below
                error = type(exc).__name__
                if error != "FlowCancelled":
                    logger.warning("Custom import: analysis failed: %s", exc, exc_info=True)
            self._analysisDone.emit(generation, draft, error)

        threading.Thread(target=work, name="custom-import-analyse", daemon=True).start()

    def _mark(self, key: str, state: str, detail: str | None = None) -> None:
        order = [row["key"] for row in self._progress_rows]
        if key not in order:
            return
        index = order.index(key)
        asking = self.tr("asking the local model…")
        for i, row in enumerate(self._progress_rows):
            if i < index and row["state"] != "done":
                row["state"] = "done"
                if row["detail"] == asking:
                    row["detail"] = ""
        row = self._progress_rows[index]
        row["state"] = state
        if detail is not None:
            row["detail"] = detail

    def _on_progress(self, generation: int, stage: str, done: int, total: int) -> None:
        if generation != self._generation:
            return
        if stage == "list":
            self._mark("list", "active")
        elif stage == "sniff":
            self._mark("sniff", "active", self.tr("%1 of %2").replace("%1", str(done + 1)).replace("%2", str(total)))
        elif stage == "model_loading":
            self._model_line = self.tr("Loading the local model. This can take a minute…")
        elif stage.startswith("model:"):
            name = stage.split(":", 1)[1]
            if total > 0:
                self._model_line = (
                    self.tr("Local model: %1 · %2 of %3 layers on the graphics card")
                    .replace("%1", name).replace("%2", str(done)).replace("%3", str(total))
                )
            else:
                self._model_line = self.tr("Local model: %1").replace("%1", name)
        elif stage == "files":
            self._mark("files", "active", self.tr("asking the local model…"))
        elif stage.startswith("field:"):
            target = stage.split(":", 1)[1]
            key = "pupil" if target.endswith("pupil") else target
            self._mark(key, "active", self.tr("asking the local model…"))
        self._changed()

    def _on_analysis_done(self, generation: int, draft: Any, error: str) -> None:
        if generation != self._generation:
            return
        self._busy_kind = ""
        if draft is None:
            self._step = "notice"
            if error != "FlowCancelled":
                self._error_text = self.tr("The sample could not be analysed. See the log for details.")
            self._changed()
            return
        for row in self._progress_rows:
            row["state"] = "done"
            if row["key"] != "sniff":
                row["detail"] = ""
        if not draft.model_used:
            self._model_line = self.tr("No local model answer: the program filled in what it could. Check every row.")
        self._set_draft(draft)
        self._step = "mapping"
        self._changed()

    def _set_draft(self, draft: Any) -> None:
        self._draft = draft
        self._rows = {
            row.target: {
                "sources": list(row.sources),
                "params": dict(row.params),
                "confidence": row.confidence,
                "note": row.note_code,
                "options": dict(row.options),
            }
            for row in draft.rows
        }
        self._edited = set()
        self._trial = None
        self._trial_rule = None
        if not self._device_name:
            self._device_name = self._vendor_hint() or self.tr("Custom device")

    @Property("QVariantList", notify=stateChanged)
    def progressRows(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._progress_rows]

    @Property(str, notify=stateChanged)
    def modelLine(self) -> str:
        return self._model_line

    # ------------------------------------------------------------------ files

    def _summaries(self) -> dict[str, Any]:
        return {item.path: item for item in (self._draft.sniffed if self._draft else ())}

    def _table_paths(self) -> list[str]:
        paths = [item.path for item in self._folder_files if item.kind in ("table", "jsonl")]
        for path in self._summaries():
            if path not in paths:
                paths.append(path)
        return paths

    def _video_paths(self) -> list[str]:
        return [item.path for item in self._folder_files if item.kind == "video"]

    @Property("QVariantMap", notify=stateChanged)
    def fileChoices(self) -> dict[str, Any]:
        """Options and indexes of the three file selects. Frame times option 0 is the video itself."""
        tables = self._table_paths()
        videos = self._video_paths()
        files = self._draft.files if self._draft else None
        gaze = files.gaze if files else None
        video = files.video if files else None
        frames = files.frames if files else None
        frame_options = [self.tr("From the video file")] + tables
        return {
            "gazeOptions": tables,
            "gazeIndex": tables.index(gaze) if gaze in tables else -1,
            "videoOptions": videos,
            "videoIndex": videos.index(video) if video in videos else -1,
            "framesOptions": frame_options,
            "framesIndex": (tables.index(frames) + 1) if frames in tables else 0,
            "gazeName": Path(gaze).name if gaze else "",
        }

    @Slot(str, int)
    def chooseFile(self, kind: str, index: int) -> None:
        if self._draft is None or self._flow is None or self._busy_kind:
            return
        files = self._draft.files
        gaze, video, frames = files.gaze, files.video, files.frames
        tables = self._table_paths()
        videos = self._video_paths()
        if kind == "gaze" and 0 <= index < len(tables):
            gaze = tables[index]
        elif kind == "video" and 0 <= index < len(videos):
            video = videos[index]
        elif kind == "frames" and 0 <= index <= len(tables):
            frames = None if index == 0 else tables[index - 1]
        else:
            return
        if (gaze, video, frames) == (files.gaze, files.video, files.frames):
            return
        self._abandon()
        generation = self._generation
        self._busy_kind = "reselect"
        self._changed()
        draft, folder = self._draft, Path(self._folder)

        def work() -> None:
            result, error = None, ""
            try:
                result = self._flow.reselect(draft, folder, gaze=gaze, video=video, frames=frames)
            except Exception as exc:  # noqa: BLE001 - keep the old draft
                logger.warning("Custom import: file change failed: %s", exc, exc_info=True)
                error = "failed"
            self._reselectDone.emit(generation, result, error)

        threading.Thread(target=work, name="custom-import-reselect", daemon=True).start()

    def _on_reselect_done(self, generation: int, draft: Any, error: str) -> None:
        if generation != self._generation:
            return
        self._busy_kind = ""
        if draft is None:
            self._error_text = self.tr("These files could not be read. The previous choice is kept.")
        else:
            gaze_changed = draft.files.gaze != (self._draft.files.gaze if self._draft else None)
            keep = {key: value for key, value in self._rows.items()} if not gaze_changed else None
            edited = set(self._edited)
            self._set_draft(draft)
            if keep is not None:
                self._rows, self._edited = keep, edited
            self._error_text = ""
        self._changed()

    # ------------------------------------------------------------------ mapping

    def _field_label(self, target: str) -> str:
        return {
            "timestamp": self.tr("Time"),
            "gaze": self.tr("Gaze point"),
            "validity": self.tr("Valid sample"),
            "left_pupil": self.tr("Left pupil"),
            "right_pupil": self.tr("Right pupil"),
        }[target]

    def _unit_label(self, unit: str) -> str:
        return {
            "s": self.tr("Seconds"),
            "ms": self.tr("Milliseconds"),
            "us": self.tr("Microseconds"),
            "ns": self.tr("Nanoseconds"),
        }.get(unit, unit)

    def _space_label(self, space: str) -> str:
        return {
            "px": self.tr("Pixels"),
            "normalized_top_left": self.tr("0–1, origin top-left"),
            "normalized_bottom_left": self.tr("0–1, origin bottom-left"),
        }.get(space, space)

    def _not_mapped(self, target: str) -> str:
        if target == "validity":
            return self.tr("Not mapped (a gaze point means valid)")
        return self.tr("Not mapped")

    def _source_options(self, target: str, row: dict[str, Any]) -> list[str]:
        sources = [str(item) for item in row["options"].get("sources", [])]
        if target in ("validity", "left_pupil", "right_pupil"):
            return [self._not_mapped(target)] + sources
        return sources

    def _validity_values(self, row: dict[str, Any]) -> list[str]:
        values = [str(item) for item in row["params"].get("valid_values") or []]
        return values or ["1"]

    def _conversion(self, target: str, row: dict[str, Any]) -> tuple[list[str], int]:
        params = row["params"]
        if target == "timestamp":
            options = [self._unit_label(unit) for unit in UNITS]
            unit = params.get("unit")
            return options, UNITS.index(unit) if unit in UNITS else -1
        if target == "gaze":
            options = [self._space_label(space) for space in SPACES]
            space = params.get("space")
            return options, SPACES.index(space) if space in SPACES else -1
        if target == "validity":
            if not row["sources"]:
                return [self.tr("Gaze point present")], 0
            values = ", ".join(self._validity_values(row))
            minimum = params.get("min_value", THRESHOLD_DEFAULT)
            options = [
                self.tr("Valid when = %1").replace("%1", values),
                self.tr("Valid when ≥ %1").replace("%1", f"{float(minimum):g}"),
            ]
            return options, 1 if params.get("kind") == "threshold" else 0
        return [self.tr("Millimetres")], 0

    def _sample_text(self, target: str, row: dict[str, Any]) -> str:
        summary = self._summaries().get(self._draft.files.gaze) if self._draft and self._draft.files.gaze else None
        samples = getattr(summary, "samples", {}) or {}
        sources = row["sources"]
        if not sources:
            return "–"
        if target == "gaze" and len(sources) == 2:
            xs, ys = samples.get(sources[0], ()), samples.get(sources[1], ())
            if xs and ys:
                return f"{xs[0]}, {ys[0]}"
            return "–"
        values = samples.get(sources[0], ())
        if target == "validity":
            return ", ".join(values) or "–"
        return values[0] if values else "–"

    def _confidence(self, target: str, row: dict[str, Any]) -> tuple[str, str]:
        if target in self._edited:
            return self.tr("Edited"), "neutral"
        level = row["confidence"]
        if level == "high":
            return self.tr("High"), "success"
        if level == "medium":
            return self.tr("Medium"), "info"
        return self.tr("Check"), "warning"

    @Property("QVariantList", notify=stateChanged)
    def mappingRows(self) -> list[dict[str, Any]]:
        if self._draft is None:
            return []
        out: list[dict[str, Any]] = []
        for target in TARGETS:
            row = self._rows.get(target)
            if row is None:
                continue
            options = self._source_options(target, row)
            offset = 1 if target in ("validity", "left_pupil", "right_pupil") else 0
            sources = row["sources"]
            names = [str(item) for item in row["options"].get("sources", [])]

            def index_of(name: str | None) -> int:
                if name is None:
                    return 0 if offset else -1
                return names.index(name) + offset if name in names else -1

            conversion_options, conversion_index = self._conversion(target, row)
            confidence_text, tone = self._confidence(target, row)
            out.append(
                {
                    "target": target,
                    "label": self._field_label(target),
                    "twoSources": target == "gaze",
                    "sourceOptions": options,
                    "sourceIndex": index_of(sources[0] if sources else None),
                    "sourceIndexY": index_of(sources[1] if len(sources) > 1 else None) if target == "gaze" else -1,
                    "conversionOptions": conversion_options,
                    "conversionIndex": conversion_index,
                    "sample": self._sample_text(target, row),
                    "confidenceText": confidence_text,
                    "confidenceTone": tone,
                    "needsCheck": target not in self._edited and row["confidence"] == "low",
                }
            )
        return out

    @Property(str, notify=stateChanged)
    def mappingSource(self) -> str:
        if self._draft is None:
            return ""
        if self._draft.model_used:
            return self.tr("Suggested by the program and the local model. Only listed columns and conversions can be chosen.")
        return self.tr("Suggested by the program. Only listed columns and conversions can be chosen.")

    @Property(str, notify=stateChanged)
    def mappingNote(self) -> str:
        if self._draft is None:
            return ""
        left = self._rows.get("left_pupil", {}).get("sources")
        right = self._rows.get("right_pupil", {}).get("sources")
        if not left and not right:
            name = Path(self._draft.files.gaze).name if self._draft.files.gaze else ""
            return self.tr(
                "No pupil size column was found in %1. Leave it unmapped, or pick a column if your export has one."
            ).replace("%1", name)
        return ""

    @Slot(str, int, int)
    def chooseSource(self, target: str, slot: int, index: int) -> None:
        row = self._rows.get(target)
        if row is None or self._busy_kind:
            return
        names = [str(item) for item in row["options"].get("sources", [])]
        offset = 1 if target in ("validity", "left_pupil", "right_pupil") else 0
        name = None if (offset and index == 0) else (names[index - offset] if 0 <= index - offset < len(names) else "")
        if name == "":
            return
        sources = list(row["sources"])
        if target == "gaze":
            while len(sources) < 2:
                sources.append("")
            sources[1 if slot == 1 else 0] = name or ""
            row["sources"] = sources
        else:
            row["sources"] = [] if name is None else [name]
        if target == "validity":
            if not row["sources"]:
                row["params"] = {"kind": "point_present"}
            elif row["params"].get("kind") not in ("flag", "threshold"):
                row["params"] = {"kind": "flag", "valid_values": ["1"]}
        if target.endswith("pupil"):
            row["params"] = {"unit": "mm"} if row["sources"] else {}
        self._edited.add(target)
        self._trial = None
        self._error_text = ""
        self._changed()

    @Slot(str, int)
    def chooseConversion(self, target: str, index: int) -> None:
        row = self._rows.get(target)
        if row is None or self._busy_kind or index < 0:
            return
        params = dict(row["params"])
        if target == "timestamp" and index < len(UNITS):
            params["unit"] = UNITS[index]
        elif target == "gaze" and index < len(SPACES):
            params["space"] = SPACES[index]
        elif target == "validity" and row["sources"]:
            if index == 0:
                params = {"kind": "flag", "valid_values": self._validity_values(row)}
            else:
                params = {"kind": "threshold", "min_value": params.get("min_value", THRESHOLD_DEFAULT)}
        else:
            return
        row["params"] = params
        self._edited.add(target)
        self._trial = None
        self._error_text = ""
        self._changed()

    def _edits(self) -> dict[str, dict[str, Any]]:
        return {target: {"sources": list(row["sources"]), "params": dict(row["params"])} for target, row in self._rows.items()}

    # ------------------------------------------------------------------ check

    def _issue_text(self, issue: Any) -> str:
        code = str(getattr(issue, "code", "") or "")
        field = getattr(issue, "field", None)
        if code == "mapping_incomplete" and field:
            return self.tr("Choose a column and a conversion for %1.").replace("%1", self._field_label(field) if field in TARGETS else field)
        texts = {
            "gaze_file_missing": self.tr("Choose the gaze file."),
            "gaze_reader_missing": self.tr("The gaze file could not be read. Choose another file."),
            "video_missing": self.tr("Choose the scene video."),
            "frame_time_missing": self.tr("No time column was found in the frame times file. Choose another file or use the video file."),
            "frame_time_unit_unknown": self.tr("The time unit of the frame times file is unclear. Choose another file or use the video file."),
            "rule_invalid": self.tr("The mapping is not complete. Check every row."),
            "media_probe_failed": self.tr("The scene video could not be opened."),
            "trial_io_error": self.tr("The sample could not be read for the check."),
            "file_missing": self.tr("A chosen file is missing from the sample folder."),
            "file_ambiguous": self.tr("More than one file matches a chosen file name."),
            "file_unreadable": self.tr("A chosen file could not be read."),
            "frame_times_unreadable": self.tr("The frame times could not be read."),
            "frame_times_not_sorted": self.tr("The frame times are not in order."),
            "no_gaze_samples": self.tr("No gaze samples could be read with this mapping."),
        }
        return texts.get(code, self.tr("The check failed (%1).").replace("%1", code or "error"))

    @Slot()
    def runCheck(self) -> None:
        if self._draft is None or self._flow is None or self._busy_kind:
            return
        result = self._flow.build_rule(
            self._draft,
            edits=self._edits(),
            display_name=self._device_name.strip() or self.tr("Custom device"),
            vendor_name=self._vendor_name(),
            model_name=" ".join(self._model_name.split()),
            adapter_id=self._editing_id or None,
        )
        if result.rule is None:
            self._error_text = " ".join(dict.fromkeys(self._issue_text(issue) for issue in result.issues))
            self._changed()
            return
        self._abandon()
        generation = self._generation
        cancel = self._cancel
        rule = result.rule
        self._step = "check"
        self._busy_kind = "check"
        self._error_text = ""
        self._trial = None
        self._spot_frames = []
        self._changed()
        folder = Path(self._folder)
        video = Path(self._folder) / self._draft.files.video if self._draft.files.video else None

        def work() -> None:
            trial, frames, error = None, [], ""
            try:
                trial = self._flow.trial(rule, folder)
                if trial.report is not None and video is not None and not cancel.is_set():
                    frames = self._grab_frames(generation, trial, str(video), cancel)
            except Exception as exc:  # noqa: BLE001 - shown as a check failure
                logger.warning("Custom import: check failed: %s", exc, exc_info=True)
                error = "failed"
            self._checkDone.emit(generation, rule, trial, frames, error)

        threading.Thread(target=work, name="custom-import-check", daemon=True).start()

    def _grab_frames(self, generation: int, trial: Any, video: str, cancel: threading.Event) -> list[dict[str, Any]]:
        points = list(trial.report.sample_points)
        if not points:
            return []
        width, height = int(trial.scene_width or 0), int(trial.scene_height or 0)
        first_ms = points[0][0]
        out: list[dict[str, Any]] = []
        spot_dir = (self._work_dir / "spot_check") if self._work_dir else None
        if spot_dir is not None:
            spot_dir.mkdir(parents=True, exist_ok=True)
        for index, (ms, frame_index, x_px, y_px) in enumerate(points):
            if cancel.is_set():
                break
            url = ""
            if self._frame_grabber is not None and spot_dir is not None and frame_index is not None:
                frame = self._frame_grabber(video, width, height, int(frame_index))
                if frame is not None:
                    image = QImage(
                        frame.bgra_bytes, frame.width_px, frame.height_px, frame.bytes_per_line, QImage.Format.Format_ARGB32
                    ).scaledToWidth(SPOT_WIDTH)
                    target = spot_dir / f"spot_{generation}_{index}.jpg"
                    if image.save(str(target), "JPG", 85):
                        url = QUrl.fromLocalFile(str(target)).toString()
            has_point = x_px is not None and y_px is not None and width > 0 and height > 0
            out.append(
                {
                    "url": url,
                    "label": _clock_text((ms - first_ms) / 1000.0),
                    "hasPoint": has_point,
                    "x": (float(x_px) / width) if has_point else 0.0,
                    "y": (float(y_px) / height) if has_point else 0.0,
                    "frame": -1 if frame_index is None else int(frame_index),
                }
            )
        return out

    def _on_check_done(self, generation: int, rule: Any, trial: Any, frames: Any, error: str) -> None:
        if generation != self._generation:
            return
        self._busy_kind = ""
        if trial is None:
            self._step = "mapping"
            self._error_text = self.tr("The check could not run. See the log for details.")
            self._changed()
            return
        self._trial = trial
        self._trial_rule = rule
        self._spot_frames = list(frames or [])
        self._changed()

    def _all_issues(self) -> list[Any]:
        """Flow-level issues of the trial result plus the Core trial report's own issues."""
        if self._trial is None:
            return []
        issues = list(self._trial.issues)
        if self._trial.report is not None:
            issues.extend(self._trial.report.issues)
        return issues

    def _rate(self) -> float | None:
        """Samples per second from the checked span. The report's own rate is rounded to
        0.001 Hz, which reads 0 for a wrong time unit, so it is only the fallback."""
        report = self._trial.report if self._trial is not None else None
        if report is None:
            return None
        span = report.time_span_s
        count = int(report.rows_valid or report.rows_read or 0)
        if span and span > 0 and count > 1:
            return (count - 1) / span
        return report.sample_rate_hz

    def _report_issues(self) -> dict[str, Any]:
        return {str(issue.code): issue for issue in self._all_issues()}

    @Property(bool, notify=stateChanged)
    def checkBlocking(self) -> bool:
        return self._trial is not None and bool(self._trial.blocking)

    @Property("QVariantList", notify=stateChanged)
    def checkKpis(self) -> list[dict[str, Any]]:
        if self._trial is None or self._trial.report is None:
            return []
        report = self._trial.report
        issues = self._report_issues()

        def tone(danger: tuple[str, ...], warning: tuple[str, ...] = ()) -> str:
            if any(code in issues for code in danger):
                return "danger"
            if any(code in issues for code in warning):
                return "warning"
            return "neutral"

        return [
            {"label": self.tr("Samples checked"), "value": f"{report.rows_read:,}", "tone": tone(("no_rows",))},
            {"label": self.tr("Sample rate"), "value": _rate_text(self._rate()), "tone": tone(("sample_rate_out_of_range", "too_few_samples"))},
            {"label": self.tr("Valid"), "value": _pct(report.valid_ratio), "tone": tone(("no_valid_samples",), ("low_valid_ratio",))},
            {"label": self.tr("Inside the picture"), "value": _pct(report.in_bounds_ratio), "tone": tone(("gaze_out_of_bounds",), ("gaze_partly_out_of_bounds",))},
            {"label": self.tr("Matches video time"), "value": _pct(report.overlap_ratio), "tone": tone(("frame_overlap_low", "no_frames"))},
        ]

    def _unit_hint(self, rate: float | None) -> str:
        unit = self._rows.get("timestamp", {}).get("params", {}).get("unit")
        if rate is None or rate <= 0 or unit not in UNIT_MS:
            return ""
        for other in UNITS:
            if other == unit:
                continue
            scaled = rate * UNIT_MS[unit] / UNIT_MS[other]
            if RATE_MIN_HZ <= scaled <= RATE_MAX_HZ:
                return self.tr("The time unit is probably wrong. With %1 the rate would be %2: choose it for Time in the mapping step.").replace(
                    "%1", self._unit_label(other)
                ).replace("%2", _rate_text(scaled))
        return ""

    @Property("QVariantList", notify=stateChanged)
    def checkItems(self) -> list[dict[str, Any]]:
        """Rows of the checks list: tone ("ok" | "warning" | "danger"), title, detail."""
        if self._trial is None:
            return []
        items: list[dict[str, Any]] = []
        for issue in self._trial.issues:
            if not hasattr(issue, "severity"):
                items.append({"tone": "danger", "title": self._issue_text(issue), "detail": ""})
        report = self._trial.report
        if report is None:
            return items
        issues = self._report_issues()
        rate = self._rate()
        unit = self._rows.get("timestamp", {}).get("params", {}).get("unit", "")
        if "sample_rate_out_of_range" in issues:
            items.append({
                "tone": "danger",
                "title": self.tr("Sample rate is outside 30–2000 Hz"),
                "detail": self._unit_hint(rate) or self.tr("Check the Time column and its unit."),
            })
        elif "too_few_samples" in issues:
            items.append({"tone": "danger", "title": self.tr("Too few samples to measure the sample rate"), "detail": ""})
        else:
            items.append({
                "tone": "ok",
                "title": self.tr("Sample rate is plausible"),
                "detail": self.tr("%1 from time stamps in %2").replace("%1", _rate_text(rate)).replace("%2", self._unit_label(unit).lower()),
            })
        if "no_frames" in issues:
            items.append({"tone": "danger", "title": self.tr("No frame times were found"), "detail": self.tr("Choose another frame times file, or use the video file.")})
        elif "frame_overlap_low" in issues:
            items.append({
                "tone": "danger",
                "title": self.tr("Gaze time does not overlap the video"),
                "detail": self.tr("Usually caused by the same wrong time unit, or by frame times on another clock."),
            })
        else:
            items.append({
                "tone": "ok",
                "title": self.tr("Gaze and video share one clock"),
                "detail": self.tr("%1 of checked samples fall inside the video").replace("%1", _pct(report.overlap_ratio)),
            })
        if "no_rows" in issues:
            items.append({"tone": "danger", "title": self.tr("No rows could be read"), "detail": ""})
        if "no_valid_samples" in issues:
            items.append({"tone": "danger", "title": self.tr("No sample is valid"), "detail": self.tr("Check the Valid sample row.")})
        elif "low_valid_ratio" in issues:
            items.append({"tone": "warning", "title": self.tr("Fewer than half of the samples are valid"), "detail": self.tr("Check the Valid sample row.")})
        if "gaze_out_of_bounds" in issues:
            items.append({"tone": "danger", "title": self.tr("Most gaze points fall outside the picture"), "detail": self.tr("Check the Gaze point conversion.")})
        elif "gaze_partly_out_of_bounds" in issues:
            items.append({"tone": "warning", "title": self.tr("Some gaze points fall outside the picture"), "detail": self.tr("Compare the spot-check frames with what the person looked at.")})
        else:
            items.append({"tone": "ok", "title": self.tr("Gaze points fall inside the picture"), "detail": ""})
        pupil_missing = [issue for issue in self._all_issues() if getattr(issue, "code", "") == "pupil_mostly_missing"]
        if pupil_missing:
            items.append({"tone": "warning", "title": self.tr("Pupil size is missing in most samples"), "detail": ""})
        left = self._rows.get("left_pupil", {}).get("sources")
        right = self._rows.get("right_pupil", {}).get("sources")
        if not left and not right:
            items.append({"tone": "warning", "title": self.tr("Pupil size not mapped"), "detail": self.tr("Pupil statistics will be empty for this device.")})
        return items

    @Property("QVariantList", notify=stateChanged)
    def spotFrames(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._spot_frames]

    @Property(str, notify=stateChanged)
    def deviceName(self) -> str:
        return self._device_name

    @Slot(str)
    def setDeviceName(self, text: str) -> None:
        if text != self._device_name:
            self._device_name = text
            self._changed()

    @Slot()
    def save(self) -> None:
        if self._flow is None or self._trial is None or self._trial.blocking or self._trial_rule is None:
            return
        name = " ".join(self._device_name.split())
        if not name:
            return
        result = self._flow.build_rule(
            self._draft,
            edits=self._edits(),
            display_name=name,
            vendor_name=self._vendor_name(),
            model_name=" ".join(self._model_name.split()),
            adapter_id=self._trial_rule.adapter_id,
        )
        if result.rule is None:
            self._error_text = " ".join(dict.fromkeys(self._issue_text(issue) for issue in result.issues))
            self._changed()
            return
        try:
            adapter_id = self._flow.save(result.rule)
        except Exception as exc:  # noqa: BLE001 - shown in the dialog
            logger.warning("Custom import: save failed: %s", exc, exc_info=True)
            self._error_text = self.tr("The device could not be saved.")
            self._changed()
            return
        self.refresh_devices()
        self.deviceSaved.emit(adapter_id, name)
        self._abandon()
        self._reset_state()
        self._changed()
        self.closeRequested.emit()


__all__ = ["CustomImportViewModel"]
