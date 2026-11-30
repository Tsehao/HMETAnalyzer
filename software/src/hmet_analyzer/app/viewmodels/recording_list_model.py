"""Shared recording list model for QML Records columns."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    Qt,
    Property,
    Signal,
    Slot,
)


def _field(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def recording_display_name(item: Any) -> str:
    """Return the readable recording name every page shows; the id is the last resort."""
    for key in (
        "display_name", "label", "display_label", "subject_id", "participant_id", "name",
        "recording_id", "id",
    ):
        value = _field(item, key)
        if value:
            return str(value)
    return ""


def sort_recordings(recordings: Iterable[Any] | None) -> list[Any]:
    """Return recordings in the one display order shared by every page."""
    return sorted(
        recordings or (),
        key=lambda item: str(_field(item, "recording_id") or _field(item, "id") or ""),
    )


def build_recording_rows(
    recordings: Iterable[Any],
    *,
    line_builder=None,
    status_builder=None,
) -> list[dict[str, Any]]:
    """Normalise recording objects/dicts into ``RecordList.qml`` row dicts."""
    rows: list[dict[str, Any]] = []
    for item in sort_recordings(recordings):
        rec_id = str(_field(item, "recording_id") or _field(item, "id") or "")
        name = recording_display_name(item)
        line = str(
            line_builder(item)
            if line_builder is not None
            else (_field(item, "line") or _field(item, "subtitle") or "")
        )
        status = str(
            status_builder(item)
            if status_builder is not None
            else (_field(item, "status") or "")
        )
        rows.append(
            {
                "id": rec_id,
                "name": name,
                "line": line,
                "status": status,
            }
        )
    return rows


class RecordingListModel(QAbstractListModel):
    """QAbstractListModel + QVariantList view for ``RecordList.qml``."""

    IdRole = Qt.ItemDataRole.UserRole + 1
    NameRole = Qt.ItemDataRole.UserRole + 2
    LineRole = Qt.ItemDataRole.UserRole + 3
    StatusRole = Qt.ItemDataRole.UserRole + 4

    itemsChanged = Signal()
    currentIndexChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self._current_index = -1

    def roleNames(self) -> dict[int, bytes]:  # noqa: N802
        return {
            self.IdRole: b"id",
            self.NameRole: b"name",
            self.LineRole: b"line",
            self.StatusRole: b"status",
        }

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == self.IdRole:
            return row["id"]
        if role in (self.NameRole, Qt.ItemDataRole.DisplayRole):
            return row["name"]
        if role == self.LineRole:
            return row["line"]
        if role == self.StatusRole:
            return row["status"]
        return None

    @Property("QVariantList", notify=itemsChanged)
    def rows(self) -> list[dict[str, Any]]:
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "line": row["line"],
                "status": row["status"],
            }
            for row in self._rows
        ]

    @Property(int, notify=currentIndexChanged)
    def currentIndex(self) -> int:
        return self._current_index

    def set_items(self, rows: list[dict[str, Any]], selected_id: str | None = None) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()
        self.itemsChanged.emit()
        if selected_id is not None:
            self.select_by_id(selected_id)
        elif self._current_index >= len(self._rows):
            self.set_current_index(0 if self._rows else -1)

    def select_by_id(self, recording_id: str | None) -> int:
        target = str(recording_id or "")
        for idx, row in enumerate(self._rows):
            if row["id"] == target:
                self.set_current_index(idx)
                return idx
        return -1

    @Slot(int)
    def set_current_index(self, index: int) -> None:
        if not self._rows:
            new_idx = -1
        elif 0 <= index < len(self._rows):
            new_idx = index
        else:
            new_idx = -1
        if new_idx != self._current_index:
            self._current_index = new_idx
            self.currentIndexChanged.emit()

    def recording_id_at(self, index: int) -> str:
        if 0 <= index < len(self._rows):
            return self._rows[index]["id"]
        return ""
