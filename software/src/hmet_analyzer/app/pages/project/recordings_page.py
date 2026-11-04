"""Recordings Sub-Page."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.project import RecordingDetailView


class RecordingsPage(QWidget):
    """Sub-page displaying imported recordings table and detail drawer."""

    recording_selected = Signal(str)  # recording_id
    recording_delete_requested = Signal(str)
    recording_rename_requested = Signal(str, str)
    recording_edit_requested = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._recordings: list[RecordingDetailView] = []
        self.setup_ui()

    def setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("Imported Recordings")
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #111111;")
        layout.addWidget(title)

        # Recordings Table
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "Recording name", "Status", "Adapter", "Created (UTC)", "Gaze Rows", "Scene Frames"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setStyleSheet(
            "QTableWidget { background-color: #FFFFFF; gridline-color: #F0F0EE; border-radius: 6px; color: #111111; }"
            "QHeaderView::section { background-color: #F0F0EE; color: #111111; font-weight: bold; padding: 8px; border: none; }"
        )
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table)

        # Detail Panel Box
        self.detail_box = QFrame()
        self.detail_box.setMinimumHeight(200)
        self.detail_box.setStyleSheet("background-color: #FFFFFF; border-radius: 8px; padding: 16px;")
        det_layout = QVBoxLayout(self.detail_box)

        self.detail_title = QLabel("Select a recording to view details")
        self.detail_title.setStyleSheet("font-weight: bold; color: #666666;")
        det_layout.addWidget(self.detail_title)

        self.detail_info = QLabel("")
        self.detail_info.setWordWrap(True)
        det_layout.addWidget(self.detail_info)

        layout.addWidget(self.detail_box)

    def set_recordings(self, recordings: list[RecordingDetailView]) -> None:
        self._recordings = list(recordings)
        self.table.setRowCount(len(recordings))
        for row, r in enumerate(recordings):
            display_name = self._display_name(r)
            name_item = QTableWidgetItem(display_name)
            # Keep the generated recording ID available for selection and
            # context-menu actions while showing the source-folder label.
            name_item.setData(Qt.ItemDataRole.UserRole, r.recording_id)
            name_item.setToolTip(f"{display_name}\nID: {r.recording_id}")
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(r.status))
            self.table.setItem(row, 2, QTableWidgetItem(r.adapter_id))
            self.table.setItem(row, 3, QTableWidgetItem(r.created_at_utc))
            self.table.setItem(row, 4, QTableWidgetItem(f"{r.gaze_rows_total:,} rows"))
            frames_str = f"{r.scene_frames_total:,} frames" if r.scene_frames_total is not None else "N/A"
            self.table.setItem(row, 5, QTableWidgetItem(frames_str))

    def _on_selection_changed(self) -> None:
        selected_rows = self.table.selectedItems()
        if selected_rows:
            row = selected_rows[0].row()
            recording = self._recordings[row]
            rec_id = recording.recording_id
            self.detail_title.setText(f"Recording Details: {self._display_name(recording)}")
            frames = (
                f"{recording.scene_frames_total:,} frames"
                if recording.scene_frames_total is not None
                else "unavailable"
            )
            self.detail_info.setText(
                f"Package status: {recording.status}\n"
                f"Recording ID: {rec_id}\n"
                f"Adapter: {recording.adapter_id}\n"
                f"Created: {recording.created_at_utc} (UTC)\n"
                f"Gaze samples: {recording.gaze_rows_total:,} rows\n"
                f"Scene frames: {frames}"
            )
            self.recording_selected.emit(rec_id)

    def _show_context_menu(self, pos) -> None:
        item = self.table.itemAt(pos)
        if item is None:
            return
        row = item.row()
        rec_item = self.table.item(row, 0)
        if rec_item is None:
            return
        rec_id = str(rec_item.data(Qt.ItemDataRole.UserRole) or "")
        if not rec_id and 0 <= row < len(self._recordings):
            rec_id = self._recordings[row].recording_id
        if not rec_id:
            return

        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: rgba(255, 255, 255, 64);
                border-radius: 8px;
                padding: 4px;
            }
            QMenu::item {
                padding: 8px 24px;
                margin: 4px 0px;
                border-radius: 4px;
            }
            QMenu::item:selected {
                background-color: rgba(0, 0, 0, 32);
            }
            QMenu::separator {
                height: 1px;
                background-color: rgba(0, 0, 0, 32);
                margin: 2px 10px;
            }
        """)

        rename_action = QAction("重命名", self)
        edit_action = QAction("编辑", self)
        delete_action = QAction("删除", self)

        rename_action.triggered.connect(lambda: self._prompt_rename(rec_id))
        edit_action.triggered.connect(lambda: self._prompt_edit(rec_id))
        delete_action.triggered.connect(lambda: self._confirm_delete(rec_id))

        menu.addAction(rename_action)
        menu.addAction(edit_action)
        menu.addSeparator()
        menu.addAction(delete_action)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _prompt_rename(self, rec_id: str) -> None:
        new_label, ok = QInputDialog.getText(
            self,
            "重命名记录",
            "输入新的记录名称:",
            text=self._display_name_for_id(rec_id),
        )
        if ok and new_label.strip():
            self.recording_rename_requested.emit(rec_id, new_label.strip())

    def _prompt_edit(self, rec_id: str) -> None:
        new_label, ok = QInputDialog.getText(
            self,
            "编辑记录",
            "修改记录名称/信息:",
            text=self._display_name_for_id(rec_id),
        )
        if ok and new_label.strip():
            self.recording_edit_requested.emit(rec_id, new_label.strip())

    def _confirm_delete(self, rec_id: str) -> None:
        display_name = self._display_name_for_id(rec_id)
        confirm = QMessageBox.question(
            self,
            "删除记录",
            f"确定要删除记录 '{display_name}' 吗？\n删除后该记录数据将被移除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm == QMessageBox.StandardButton.Yes:
            self.recording_delete_requested.emit(rec_id)

    def _display_name_for_id(self, rec_id: str) -> str:
        recording = next(
            (item for item in self._recordings if item.recording_id == rec_id),
            None,
        )
        return self._display_name(recording) if recording is not None else rec_id

    @staticmethod
    def _display_name(recording: RecordingDetailView) -> str:
        """Prefer the imported source-folder label over the internal UUID."""
        return str(recording.participant_id or "").strip() or recording.recording_id
