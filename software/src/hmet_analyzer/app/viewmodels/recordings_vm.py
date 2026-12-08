"""View-model for the QML Recordings page (Q5.11, T3 FormPage + Drawer)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import QT_TRANSLATE_NOOP, Property, QCoreApplication, QObject, Signal, Slot

from hmet_analyzer.app.qml.table_model import SimpleTableModel
from hmet_analyzer.app.viewmodels._base import PageViewModel
from hmet_analyzer.app.viewmodels.recording_list_model import (
    recording_display_name,
    sort_recordings,
)


def _val(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


_CONTEXT = "RecordingsViewModel"
# Table headers: source strings, translated when the table reads them (see SimpleTableModel).
_HEADERS = [
    QT_TRANSLATE_NOOP("RecordingsViewModel", "RECORDING"),
    QT_TRANSLATE_NOOP("RecordingsViewModel", "STATUS"),
    QT_TRANSLATE_NOOP("RecordingsViewModel", "ADAPTER"),
    QT_TRANSLATE_NOOP("RecordingsViewModel", "CREATED (UTC)"),
    QT_TRANSLATE_NOOP("RecordingsViewModel", "GAZE ROWS"),
    QT_TRANSLATE_NOOP("RecordingsViewModel", "SCENE FRAMES"),
]
# Recording catalogue states; an unknown state is shown as stored.
_STATUS_LABELS = {
    "imported": QT_TRANSLATE_NOOP("RecordingsViewModel", "Imported"),
    "ready": QT_TRANSLATE_NOOP("RecordingsViewModel", "Ready"),
    "failed": QT_TRANSLATE_NOOP("RecordingsViewModel", "Failed"),
    "incomplete": QT_TRANSLATE_NOOP("RecordingsViewModel", "Incomplete"),
    "missing": QT_TRANSLATE_NOOP("RecordingsViewModel", "Missing"),
}


def _tr(text: str) -> str:
    return QCoreApplication.translate(_CONTEXT, text)


def _with_display_text(item: dict[str, Any]) -> dict[str, Any]:
    """Fill the translated display fields of one row from its raw values."""
    status = item["status_raw"]
    item["status"] = _tr(_STATUS_LABELS[status.casefold()]) if status.casefold() in _STATUS_LABELS else status
    item["gaze_rows"] = QCoreApplication.translate("RecordingsViewModel", "{count} rows").format(count=f"{item['gaze_rows_total']:,}")
    frames = item["scene_frames_total"]
    item["scene_frames"] = (
        QCoreApplication.translate("RecordingsViewModel", "{count} frames").format(count=f"{int(frames):,}") if frames is not None else "—"
    )
    return item


def _format_size(size_bytes: int) -> str:
    value = float(max(size_bytes, 0))
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.2f} GB"


class RecordingsViewModel(PageViewModel):
    """Pure Python + QtCore view-model preserving ``RecordingsPage``'s contract."""

    recording_selected = Signal(str)
    recording_delete_requested = Signal(str)
    recording_rename_requested = Signal(str, str)
    recording_edit_requested = Signal(str, str)
    recording_restore_requested = Signal(str, str)

    recordingsChanged = Signal()
    selectionChanged = Signal()
    filterChanged = Signal()
    trashChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._recordings: list[dict[str, Any]] = []
        self._filtered: list[dict[str, Any]] = []
        self._filter_text = ""
        self._selected_row = -1
        self._drawer_open = False
        self._trash_items: list[dict[str, Any]] = []
        self._trash_open = False
        self._trash_error = ""
        self._restoring_trash_id = ""
        self._table_model = SimpleTableModel(_HEADERS, [], self, translation_context=_CONTEXT)

    # ------------------------------------------------------------------
    # Public methods matching RecordingsPage
    # ------------------------------------------------------------------
    def set_recordings(self, recordings: Iterable[Any]) -> None:
        items: list[dict[str, Any]] = []
        for r in sort_recordings(recordings):
            rec_id = str(_val(r, "recording_id") or "")
            items.append(
                _with_display_text(
                    {
                        "recording_id": rec_id,
                        "name": recording_display_name(r),
                        "status_raw": str(_val(r, "status") or "—"),
                        "adapter_id": str(_val(r, "adapter_id") or "—"),
                        "created_at_utc": str(_val(r, "created_at_utc") or "—"),
                        "gaze_rows_total": int(_val(r, "gaze_rows_total") or 0),
                        "scene_frames_total": _val(r, "scene_frames_total", None),
                    }
                )
            )
        self._recordings = items
        self._apply_filter()

    def set_project_trash(self, recordings: Iterable[Any]) -> None:
        self._trash_items = [
            {
                "trashId": str(_val(r, "trash_id") or ""),
                "recordingId": str(_val(r, "recording_id") or ""),
                "name": str(_val(r, "participant_id") or _val(r, "recording_id") or ""),
                "trashedAt": str(_val(r, "trashed_at_utc") or "—")[:19].replace("T", " "),
                "size": _format_size(int(_val(r, "size_bytes") or 0)),
                "canRestore": bool(_val(r, "can_restore", True)),
                "reason": str(_val(r, "blocked_reason") or ""),
            }
            for r in recordings or ()
        ]
        self._trash_error = ""
        self.trashChanged.emit()

    def set_trash_error(self, message: str | None) -> None:
        self._trash_error = str(message or "")
        self.trashChanged.emit()

    def set_trash_restoring(self, trash_id: str | None) -> None:
        self._restoring_trash_id = str(trash_id or "")
        self.trashChanged.emit()

    def retranslate(self) -> None:
        """Rebuild translated row text and headers after a language switch."""
        self._recordings = [_with_display_text(item) for item in self._recordings]
        self._table_model.refresh_headers()
        self._apply_filter()

    def _apply_filter(self) -> None:
        q = self._filter_text.strip().lower()
        if q:
            self._filtered = [
                r
                for r in self._recordings
                if q in r["name"].lower()
                or q in r["recording_id"].lower()
                or q in r["adapter_id"].lower()
                or q in r["status"].lower()
                or q in r["status_raw"].lower()
            ]
        else:
            self._filtered = list(self._recordings)

        rows = [
            [
                r["name"],
                r["status"],
                r["adapter_id"],
                r["created_at_utc"],
                r["gaze_rows"],
                r["scene_frames"],
            ]
            for r in self._filtered
        ]
        self._table_model.setRows(rows)
        if self._selected_row >= len(self._filtered):
            self._selected_row = -1
            self._drawer_open = False
            self.selectionChanged.emit()
        self.recordingsChanged.emit()

    # ------------------------------------------------------------------
    # QML properties
    # ------------------------------------------------------------------
    @Property(QObject, notify=recordingsChanged)
    def tableModel(self) -> SimpleTableModel:
        return self._table_model

    @Property(int, notify=recordingsChanged)
    def totalCount(self) -> int:
        return len(self._recordings)

    @Property(int, notify=recordingsChanged)
    def filteredCount(self) -> int:
        return len(self._filtered)

    @Property(str, notify=filterChanged)
    def filterText(self) -> str:
        return self._filter_text

    @filterText.setter
    def filterText(self, value: str) -> None:
        if self._filter_text != value:
            self._filter_text = value
            self.filterChanged.emit()
            self._apply_filter()

    @Property(int, notify=selectionChanged)
    def selectedRow(self) -> int:
        return self._selected_row

    @Property(bool, notify=selectionChanged)
    def drawerOpen(self) -> bool:
        return self._drawer_open

    @Property("QVariantMap", notify=selectionChanged)
    def selectedRecording(self) -> dict[str, Any]:
        if 0 <= self._selected_row < len(self._filtered):
            return dict(self._filtered[self._selected_row])
        return {}

    @Property("QVariantList", notify=trashChanged)
    def trashItems(self) -> list[dict[str, Any]]:
        return self._trash_items

    @Property(int, notify=trashChanged)
    def trashCount(self) -> int:
        return len(self._trash_items)

    @Property(bool, notify=trashChanged)
    def trashOpen(self) -> bool:
        return self._trash_open

    @Property(str, notify=trashChanged)
    def trashError(self) -> str:
        return self._trash_error

    @Property(str, notify=trashChanged)
    def restoringTrashId(self) -> str:
        return self._restoring_trash_id

    # ------------------------------------------------------------------
    # Slots called from QML
    # ------------------------------------------------------------------
    @Slot()
    def openTrash(self) -> None:
        self.closeDrawer()
        self._trash_open = True
        self.trashChanged.emit()

    @Slot()
    def closeTrash(self) -> None:
        if self._trash_open:
            self._trash_open = False
            self.trashChanged.emit()

    @Slot(int)
    def restoreTrashItem(self, index: int) -> None:
        if self._restoring_trash_id or not 0 <= index < len(self._trash_items):
            return
        item = self._trash_items[index]
        if item["canRestore"]:
            self.recording_restore_requested.emit(item["trashId"], item["recordingId"])

    @Slot(int)
    def selectRow(self, row: int) -> None:
        if 0 <= row < len(self._filtered):
            self.closeTrash()
            self._selected_row = row
            self._drawer_open = True
            self.selectionChanged.emit()
            rec_id = self._filtered[row]["recording_id"]
            if rec_id:
                self.recording_selected.emit(rec_id)

    @Slot()
    def closeDrawer(self) -> None:
        if self._drawer_open:
            self._drawer_open = False
            self.selectionChanged.emit()

    @Slot(str)
    def renameSelected(self, new_name: str) -> None:
        rec = self.selectedRecording
        rec_id = rec.get("recording_id", "")
        cleaned = new_name.strip()
        if rec_id and cleaned:
            self.recording_rename_requested.emit(rec_id, cleaned)

    @Slot(str)
    def editSelectedNote(self, note: str) -> None:
        rec = self.selectedRecording
        rec_id = rec.get("recording_id", "")
        if rec_id:
            self.recording_edit_requested.emit(rec_id, note.strip())

    @Slot()
    def deleteSelected(self) -> None:
        rec = self.selectedRecording
        rec_id = rec.get("recording_id", "")
        if rec_id:
            self.recording_delete_requested.emit(rec_id)
