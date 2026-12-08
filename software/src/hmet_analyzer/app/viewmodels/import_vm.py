"""View-model for the QML Data Import page (Q5.12, T3 FormPage + Steps + DropArea + Checklist)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.application.dto.common import ProgressView, TaskState


class ImportViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``DataImportPage``'s contract."""

    inspect_requested = Signal(object, str)  # (Path, adapter_id)
    import_requested = Signal(object, str)   # (Path, adapter_id)
    cancel_requested = Signal(str)
    retry_requested = Signal()

    sourceChanged = Signal()
    inspectionChanged = Signal()
    taskChanged = Signal()
    adaptersChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._adapters = [
            {"text": "Sol Glasses (Sol_Glasses)", "value": "sol_glasses"},
            {"text": "AIS Glasses (AIS Class 4)", "value": "ais_class4"},
            {"text": "MindLink (AdHawk)", "value": "mindlink"},
            {"text": self.tr("Auto-detect"), "value": "auto"},
        ]
        self._builtin_adapter_count = len(self._adapters)
        self._adapter_id = "sol_glasses"
        self._detected_adapter_id: str | None = None
        self._source_path = ""
        self._inspected_path: Path | None = None
        self._can_import = False
        self._inspect_running = False
        self._import_running = False
        self._can_retry = False
        self._active_task_id: str | None = None
        self._active_step = 0
        self._inspection_status = self.tr("No source data inspected yet.")
        self._inspection_tone = "neutral"  # neutral | ok | err
        self._checklist_items: list[dict[str, str]] = [
            {
                "text": self.tr("Select raw recording folder"),
                "detail": self.tr("Waiting for folder selection"),
                "state": "pending",
            },
            {
                "text": self.tr("Validate device schema & required files"),
                "detail": self.tr("Run Inspect Source Data to verify"),
                "state": "pending",
            },
        ]
        self._task_status = self.tr("Idle")
        self._progress_value = 0.0

    # ------------------------------------------------------------------
    # Public methods matching DataImportPage
    # ------------------------------------------------------------------
    def set_inspection_results(self, view: Any) -> None:
        cleaned = self._source_path.strip()
        self._inspected_path = Path(cleaned) if cleaned else None
        matched = bool(getattr(view, "matched", False))
        issues = list(getattr(view, "blocking_issues", ()) or ())
        if not matched or issues:
            self._detected_adapter_id = None
            self._can_import = False
            self._active_step = 1
            self._inspection_tone = "err"
            self._inspection_status = (
                self.tr("Inspection Failed — {issues} blocking issue(s)").format(issues=len(issues))
            )
            self._checklist_items = [
                {
                    "text": self.tr("Source folder located"),
                    "detail": cleaned or "—",
                    "state": "passed",
                },
                *[
                    {
                        "text": f"[{getattr(iss, 'code', 'ERR')}]",
                        "detail": str(getattr(iss, "message", "")),
                        "state": "failed",
                    }
                    for iss in issues
                ],
            ]
        else:
            adapter = str(getattr(view, "adapter_id", self._adapter_id))
            self._detected_adapter_id = adapter
            conf = float(getattr(view, "confidence", 1.0) or 0.0)
            self._can_import = True
            self._active_step = 1
            self._inspection_tone = "ok"
            self._inspection_status = (
                self.tr("Inspection Matched (Adapter: {adapter}, Confidence: {conf:.0%})").format(adapter=adapter, conf=conf)
            )
            self._checklist_items = [
                {
                    "text": self.tr("Source folder located"),
                    "detail": cleaned or "—",
                    "state": "passed",
                },
                {
                    "text": self.tr("Device schema & required files validated"),
                    "detail": self.tr("Adapter {adapter} · {conf:.0%} confidence").format(adapter=adapter, conf=conf),
                    "state": "passed",
                },
            ]
        self.dismissGuard()
        self.inspectionChanged.emit()

    def set_task_state(self, task_id: str, state: TaskState) -> None:
        state_val = state.value if isinstance(state, TaskState) else str(state)
        if task_id.startswith("inspect_"):
            self._inspect_running = state is TaskState.RUNNING
            self._inspection_status = self.tr("Inspection task: {state_val}").format(state_val=state_val)
            self.inspectionChanged.emit()
            return
        if not task_id.startswith("import_"):
            return
        self._active_task_id = (
            task_id if state in {TaskState.RUNNING, TaskState.CANCELLING} else None
        )
        self._import_running = state is TaskState.RUNNING
        self._can_retry = state in {TaskState.FAILED, TaskState.CANCELLED}
        self._task_status = self.tr("Import task: {state_val}").format(state_val=state_val)
        if state is TaskState.RUNNING:
            self._active_step = 2
        self.taskChanged.emit()
        self.inspectionChanged.emit()

    def set_progress(self, view: ProgressView) -> None:
        pct = float(getattr(view, "percent", 0.0) or 0.0)
        stage = str(getattr(view, "stage", "") or "")
        msg = str(getattr(view, "message", "") or "")
        self._task_status = self.tr("Import task: {stage} — {msg} — {pct:.0f}%").format(stage=stage, msg=msg, pct=pct)
        self._progress_value = max(0.0, min(1.0, pct / 100.0))
        self.taskChanged.emit()

    def set_error(self, error: Any) -> None:
        if hasattr(error, "title") and hasattr(error, "message"):
            self._task_status = f"{error.title}: {error.message}"
        else:
            self._task_status = str(error or self.tr("Import error"))
        self.taskChanged.emit()
        super().set_error(self._task_status)

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    def set_custom_devices(self, names: dict[str, str]) -> None:
        """Saved custom devices (adapter id -> display name), listed after the built-in ones."""
        custom = [
            {"text": name, "value": adapter_id}
            for adapter_id, name in sorted(names.items(), key=lambda item: item[1].casefold())
        ]
        self._adapters = self._adapters[: self._builtin_adapter_count] + custom
        if self._adapter_id not in {item["value"] for item in self._adapters}:
            self._adapter_id = "sol_glasses"
            self.sourceChanged.emit()
        self.adaptersChanged.emit()
        self.sourceChanged.emit()

    @Property("QVariantList", notify=adaptersChanged)
    def adapters(self) -> list[dict[str, str]]:
        return self._adapters

    @Property(int, notify=sourceChanged)
    def adapterIndex(self) -> int:
        for idx, item in enumerate(self._adapters):
            if item.get("value") == self._adapter_id:
                return idx
        return 0

    @Property(str, notify=sourceChanged)
    def adapterId(self) -> str:
        return self._adapter_id

    @adapterId.setter
    def adapterId(self, value: str) -> None:
        if self._adapter_id != value:
            self._adapter_id = value
            self._detected_adapter_id = None
            if self._inspected_path is not None:
                self._inspected_path = None
                self._can_import = False
                self._inspection_tone = "neutral"
                self._inspection_status = self.tr("Adapter changed — inspect again before importing.")
                self.inspectionChanged.emit()
            self.sourceChanged.emit()

    @Property(str, notify=sourceChanged)
    def sourcePath(self) -> str:
        return self._source_path

    @sourcePath.setter
    def sourcePath(self, value: str) -> None:
        if self._source_path != value:
            self._source_path = value
            self._invalidate_inspection()
            # A folder change resolves a pending hint (choose a folder / inspect first).
            self.dismissGuard()
            self.sourceChanged.emit()
            self.inspectionChanged.emit()

    def _invalidate_inspection(self) -> None:
        current = Path(self._source_path.strip()) if self._source_path.strip() else None
        if self._inspected_path is not None and current != self._inspected_path:
            self._inspected_path = None
            self._can_import = False
            self._inspection_tone = "neutral"
            self._inspection_status = self.tr("Source changed — inspect again before importing.")
            self.inspectionChanged.emit()

    @Property(int, notify=inspectionChanged)
    def activeStep(self) -> int:
        return self._active_step

    @Property(bool, notify=inspectionChanged)
    def canImport(self) -> bool:
        # A checklist that has not passed is fixable: the button stays clickable and shows the guard.
        return not self._import_running

    @Property(bool, notify=inspectionChanged)
    def importBlocked(self) -> bool:
        return bool(self._import_block_reason())

    @Property(bool, notify=inspectionChanged)
    def canInspect(self) -> bool:
        # A missing source folder is fixable: the button stays clickable and shows the guard.
        return not self._inspect_running

    @Property(bool, notify=inspectionChanged)
    def inspectBlocked(self) -> bool:
        return bool(self._inspect_block_reason())

    @Property(bool, notify=inspectionChanged)
    def inspectRunning(self) -> bool:
        return self._inspect_running

    @Property(bool, notify=taskChanged)
    def importRunning(self) -> bool:
        return self._import_running

    @Property(bool, notify=taskChanged)
    def canRetry(self) -> bool:
        return self._can_retry

    @Property(str, notify=inspectionChanged)
    def inspectionStatus(self) -> str:
        return self._inspection_status

    @Property(str, notify=inspectionChanged)
    def inspectionTone(self) -> str:
        return self._inspection_tone

    @Property("QVariantList", notify=inspectionChanged)
    def checklistItems(self) -> list[dict[str, str]]:
        return self._checklist_items

    @Property(str, notify=taskChanged)
    def taskStatus(self) -> str:
        return self._task_status

    @Property(float, notify=taskChanged)
    def progressValue(self) -> float:
        return self._progress_value

    # ------------------------------------------------------------------
    # Workflow guard hints (see PageViewModel._show_guard)
    # ------------------------------------------------------------------
    def _inspect_block_reason(self) -> str:
        """Guard key when inspecting needs a source folder first, else ""."""
        if self._inspect_running or self._source_path.strip():
            return ""
        return "choose_source"

    def _import_block_reason(self) -> str:
        """Guard key when the import needs a passed inspection first, else ""."""
        if self._import_running or self._can_import:
            return ""
        return "import_checklist_failed" if self._inspected_path is not None else "import_inspect_first"

    def _guard_text(self, key: str) -> tuple[str, str]:
        if key == "choose_source":
            return (
                self.tr("Choose a source folder first"),
                self.tr(
                    "Use Browse… or drop the raw export folder onto the box. Inspect Source Data "
                    "then checks it without writing to the project."
                ),
            )
        if key == "import_inspect_first":
            return (
                self.tr("Inspect the source data first"),
                self.tr(
                    "Start Import unlocks after the validation checklist passes. Choose a source "
                    "folder, then click Inspect Source Data."
                ),
            )
        if key == "import_checklist_failed":
            failed = sum(1 for item in self._checklist_items if item.get("state") == "failed")
            if failed:
                return (
                    self.tr("Fix the failed checklist items"),
                    self.tr(
                        "Validation found {count} blocking issue(s), so import stays locked. Fix them "
                        "in the source folder, then click Inspect Source Data again."
                    ).format(count=failed),
                )
            return (
                self.tr("The source folder did not match a device"),
                self.tr(
                    "No supported device was recognised in this folder, so import stays locked. Check "
                    "the device adapter and the folder, then click Inspect Source Data again."
                ),
            )
        return super()._guard_text(key)

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot()
    def browseDirectory(self) -> None:
        dir_path = QFileDialog.getExistingDirectory(
            None, self.tr("Select Raw Recording Directory"), self._source_path or ""
        )
        if dir_path:
            self.sourcePath = dir_path

    @Slot(str)
    def acceptDroppedUrl(self, url_text: str) -> None:
        url = QUrl(url_text)
        local = url.toLocalFile() if url.isLocalFile() else url_text
        if local:
            self.sourcePath = str(Path(local))

    @Slot()
    def inspectSource(self) -> None:
        if reason := self._inspect_block_reason():
            self._show_guard(reason)
            return
        cleaned = self._source_path.strip()
        if cleaned:
            self.inspect_requested.emit(Path(cleaned), self._adapter_id)

    @Slot()
    def startImport(self) -> None:
        if reason := self._import_block_reason():
            self._show_guard(reason)
            return
        cleaned = self._source_path.strip()
        if cleaned and self._can_import:
            target_adapter = (
                self._detected_adapter_id
                if self._adapter_id == "auto" and self._detected_adapter_id
                else self._adapter_id
            )
            self.import_requested.emit(Path(cleaned), target_adapter)

    @Slot()
    def cancelImport(self) -> None:
        if self._active_task_id is not None:
            self.cancel_requested.emit(self._active_task_id)

    @Slot()
    def retryImport(self) -> None:
        self.retry_requested.emit()
