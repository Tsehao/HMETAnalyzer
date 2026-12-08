"""Simple QAbstractTableModel for QML tables (``components/Table.qml``).

Cells expose one role, ``display``, holding ``str(value)`` so QML can show
numbers exactly as the Python side formatted them. Sorting uses the numeric
value when a cell is a number or parses as one, and falls back to text.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QByteArray, QCoreApplication, QModelIndex, QObject, Qt, Slot


class SimpleTableModel(QAbstractTableModel):
    """Table model backed by a header list and a list of row lists."""

    _ROLE_DISPLAY = int(Qt.ItemDataRole.DisplayRole)

    def __init__(
        self,
        headers: list[str],
        rows: list[list[Any]],
        parent: QObject | None = None,
        translation_context: str = "",
    ) -> None:
        super().__init__(parent)
        self._headers: list[str] = [str(h) for h in headers]
        # With a context, headers are source strings (marked with QT_TRANSLATE_NOOP in that
        # context) and are translated each time they are read, so they follow the language.
        self._translation_context = str(translation_context or "")
        self._rows: list[list[Any]] = [list(r) for r in rows]
        self._sort_column = -1
        self._sort_order = Qt.SortOrder.AscendingOrder

    # --- model API -------------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._headers)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        if role in (self._ROLE_DISPLAY, Qt.ItemDataRole.DisplayRole):
            row = self._rows[index.row()]
            value = row[index.column()] if index.column() < len(row) else ""
            return "" if value is None else str(value)
        return None

    def headerData(self, section: int, orientation: Qt.Orientation,  # noqa: N802
                   role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            if not 0 <= section < len(self._headers):
                return None
            header = self._headers[section]
            if self._translation_context:
                return QCoreApplication.translate(self._translation_context, header)
            return header
        return str(section + 1)

    def refresh_headers(self) -> None:
        """Tell views to re-read the headers, e.g. after a language switch."""
        if self._headers:
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self._headers) - 1)

    def roleNames(self) -> dict[int, QByteArray]:  # noqa: N802
        return {self._ROLE_DISPLAY: QByteArray(b"display")}

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        if not 0 <= column < len(self._headers):
            return
        self.layoutAboutToBeChanged.emit()
        self._sort_column = column
        self._sort_order = order
        self._rows.sort(key=lambda r: _sort_key(r[column] if column < len(r) else ""),
                        reverse=order == Qt.SortOrder.DescendingOrder)
        self.layoutChanged.emit()

    # --- convenience -----------------------------------------------------
    @Slot(list)
    def setRows(self, rows: list[list[Any]]) -> None:  # noqa: N802
        """Replace all rows (keeps the current sort applied)."""
        self.beginResetModel()
        self._rows = [list(r) for r in rows]
        if 0 <= self._sort_column < len(self._headers):
            self._rows.sort(key=lambda r: _sort_key(r[self._sort_column] if self._sort_column < len(r) else ""),
                            reverse=self._sort_order == Qt.SortOrder.DescendingOrder)
        self.endResetModel()

    def row_values(self, row: int) -> list[Any]:
        return list(self._rows[row])


def _sort_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (0, float(value))
    text = "" if value is None else str(value).strip()
    try:
        return (0, float(text.replace(",", "")))
    except ValueError:
        return (1, text.lower())
