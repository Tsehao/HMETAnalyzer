"""Reference-led review dialog for the two-stage batch import workflow."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.project import (
    BatchSourceCheckView,
    CreateProjectDraft,
    RecordingSourceCheckView,
)
from hmet_analyzer.app.widgets.asset_icons import asset_label

# Adapter-id to device display name for the review strip.  Mirrors the
# overview page's device combo items ("Sol Glasses" / "AIS Glasses (AIS
# Class 4)"); kept module-level so the dialog has no GUI-internal imports
# and tests can assert the mapping directly.
DEVICE_DISPLAY_NAMES: dict[str, str] = {
    "sol_glasses": "Sol Glasses",
    "ais_class4": "AIS Glasses (AIS Class 4)",
}
_UNKNOWN_DEVICE_LABEL = "未知设备"


class _BatchPreviewTable(QTableWidget):
    """Keep the preview columns balanced as the dialog changes size."""

    _MIN_COLUMN_WIDTHS = (136, 220, 165, 210, 170)

    def __init__(self) -> None:
        super().__init__(0, 5)
        header = self.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setMinimumSectionSize(136)
        for index, width in enumerate(self._MIN_COLUMN_WIDTHS):
            header.resizeSection(index, width)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._resize_columns_to_viewport()

    def _resize_columns_to_viewport(self) -> None:
        viewport_width = self.viewport().width()
        if viewport_width <= 0:
            return

        status, group, required, optional, notes = self._MIN_COLUMN_WIDTHS
        extra = max(0, viewport_width - sum(self._MIN_COLUMN_WIDTHS))
        notes_extra = min(110, round(extra * 0.18))
        flexible_extra = extra - notes_extra
        group_extra = round(flexible_extra * 0.36)
        required_extra = round(flexible_extra * 0.32)
        optional_extra = flexible_extra - group_extra - required_extra
        widths = (
            status,
            group + group_extra,
            required + required_extra,
            optional + optional_extra,
            notes + notes_extra,
        )
        for index, width in enumerate(widths):
            if self.columnWidth(index) != width:
                self.setColumnWidth(index, width)


def _translate_finished_message(message: str) -> str:
    """Translate fixed status lines while preserving dynamic details verbatim."""
    translated_lines: list[str] = []
    for line in message.split("\n"):
        if line == "Import incomplete — no recordings were created.":
            line = "导入未完成，未创建任何录制。"
        elif line == "Failed groups:":
            line = "导入失败的数据组："
        elif line == "Groups blocked by re-inspection:":
            line = "复查后无法导入的数据组："
        elif line == "Re-inspection blocked:":
            line = "复查未通过："
        else:
            completed = re.fullmatch(r"Completed: (\d+) imported, (\d+) skipped\.", line)
            failed = re.fullmatch(r"(\d+) failed\.", line)
            blocked = re.fullmatch(r"(\d+) blocked by re-inspection\.", line)
            empty_project = re.fullmatch(r"Project '(.*)' was created but is empty\.", line)
            changed_source = re.fullmatch(
                r"• (.+): source data changed after confirmation", line
            )
            if completed:
                line = f"已完成：已导入 {completed.group(1)} 个，已跳过 {completed.group(2)} 个。"
            elif failed:
                line = f"{failed.group(1)} 个数据组导入失败。"
            elif blocked:
                line = f"{blocked.group(1)} 个数据组复查未通过。"
            elif empty_project:
                line = f"项目“{empty_project.group(1)}”已创建，但没有录制数据。"
            elif changed_source:
                line = f"• {changed_source.group(1)}：确认后源数据发生变化"
            elif line.startswith("Import failed:"):
                detail = line[len("Import failed:"):].lstrip()
                if detail == "Project already exists at the selected analysis path":
                    detail = "所选分析路径中已存在该项目"
                line = f"导入失败：{detail}"
            elif line.endswith(" (can retry)"):
                line = f"{line[:-len(' (can retry)')]}（可重试）"
        translated_lines.append(line)
    return "\n".join(translated_lines)


class BatchPreviewDialog(QDialog):
    """Show the read-only source inventory before any V01 import is started."""

    import_confirmed = Signal()

    def __init__(
        self,
        draft: CreateProjectDraft,
        preview: BatchSourceCheckView,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.draft = draft
        self.preview = preview
        self.setObjectName("batchPreviewDialog")
        self.setWindowTitle("导入检查")
        self.setModal(True)
        self.setMinimumSize(940, 660)
        self.resize(1205, 810)
        self._import_started = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(34, 30, 34, 26)
        root.setSpacing(18)

        root.addLayout(self._header())
        root.addWidget(self._summary_strip())
        root.addLayout(self._metric_cards())

        self.table = self._build_table()
        # The table owns its scrolling.  Previously its height was fixed to
        # the first three rows, so a larger batch extended past the layout and
        # was painted underneath the callout and action buttons.
        self.table.setMinimumHeight(0)
        self.table.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        root.addWidget(self.table, 1)
        root.setStretch(root.indexOf(self.table), 1)

        self.info_callout = QLabel()
        self.info_callout.setObjectName("batchPreviewInfoCallout")
        self.info_callout.setWordWrap(True)
        self.info_callout.setMinimumHeight(52)
        self.info_callout.setMaximumHeight(58)
        self._refresh_callout()
        root.addWidget(self.info_callout)

        self.progress_label = QLabel()
        self.progress_label.setObjectName("batchPreviewProgressLabel")
        self.progress_label.hide()
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("batchPreviewProgressBar")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.hide()
        root.addWidget(self.progress_label)
        root.addWidget(self.progress_bar)

        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("batchPreviewCancelButton")
        self.cancel_button.setFixedSize(154, 48)
        self.confirm_button = QPushButton("确认")
        self.confirm_button.setObjectName("batchPreviewConfirmButton")
        self.confirm_button.setFixedSize(154, 48)
        self.confirm_button.setEnabled(self.preview.eligible_count > 0)
        self.cancel_button.clicked.connect(self.reject)
        self.confirm_button.clicked.connect(self._confirm)
        actions.addWidget(self.cancel_button)
        actions.addSpacing(12)
        actions.addWidget(self.confirm_button)
        root.addLayout(actions)

    def _header(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(20)
        layout.addWidget(asset_label(
            "CP_E3.png", 80, object_name="batchPreviewHeroIcon",
            accessible_name="导入检查",
        ))
        copy = QVBoxLayout()
        copy.setSpacing(4)
        title = QLabel("导入检查")
        title.setObjectName("batchPreviewTitle")
        subtitle = QLabel(
            "请检查发现的数据组及其状态，确认后开始导入。"
        )
        subtitle.setObjectName("batchPreviewSubtitle")
        subtitle.setWordWrap(True)
        copy.addWidget(title)
        copy.addWidget(subtitle)
        layout.addLayout(copy, 1)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("batchPreviewCloseButton")
        self.close_button.setAccessibleName("关闭导入检查")
        self.close_button.setToolTip("关闭")
        self.close_button.setFixedSize(36, 36)
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        return layout

    def _summary_strip(self) -> QFrame:
        strip = QFrame()
        strip.setObjectName("batchPreviewSummaryStrip")
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(20)
        layout.addWidget(self._summary_item("项目名称", self.draft.name, "CP_E9.png"), 2)
        layout.addWidget(self._summary_divider())
        folder = self._short_path(self.preview.parent_dir)
        layout.addWidget(self._summary_item("文件夹", folder, "CP_E9.png"), 3)
        layout.addWidget(self._summary_divider())
        adapter_id = (self.draft.adapter_id or "").strip()
        device_label = DEVICE_DISPLAY_NAMES.get(adapter_id.casefold()) or _UNKNOWN_DEVICE_LABEL
        device_item = self._summary_item("设备类型", device_label, None)
        device_item.setToolTip(f"设备适配器：{adapter_id or '未知'}")
        self._device_summary_item = device_item
        layout.addWidget(device_item, 2)
        return strip

    @staticmethod
    def _summary_divider() -> QFrame:
        divider = QFrame()
        divider.setObjectName("batchPreviewSummaryDivider")
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedWidth(1)
        return divider

    @staticmethod
    def _short_path(path: Path) -> str:
        parts = path.resolve().parts
        if len(parts) <= 3:
            return str(path)
        return "…/" + "/".join(parts[-3:])

    def _summary_item(self, label: str, value: str, icon_name: str | None) -> QWidget:
        item = QWidget()
        layout = QHBoxLayout(item)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        if icon_name:
            layout.addWidget(asset_label(
                icon_name, 34, object_name="batchPreviewSummaryIcon",
                accessible_name=label,
            ))
        copy = QVBoxLayout()
        copy.setSpacing(3)
        name = QLabel(label)
        name.setObjectName("batchPreviewSummaryLabel")
        detail = QLabel(value)
        detail.setObjectName("batchPreviewSummaryValue")
        detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copy.addWidget(name)
        copy.addWidget(detail)
        layout.addLayout(copy, 1)
        return item

    def _metric_cards(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setSpacing(14)
        layout.addWidget(self._metric_card(str(len(self.preview.groups)), "发现的数据组"))
        layout.addWidget(self._metric_card(str(self.preview.eligible_count), "符合导入条件"))
        layout.addStretch()
        return layout

    @staticmethod
    def _metric_card(value: str, label: str) -> QFrame:
        card = QFrame()
        card.setObjectName("batchPreviewMetricCard")
        card.setFixedSize(194, 76)
        layout = QHBoxLayout(card)
        layout.setContentsMargins(18, 12, 18, 12)
        value_label = QLabel(value)
        value_label.setObjectName("batchPreviewMetricValue")
        text_label = QLabel(label)
        text_label.setObjectName("batchPreviewMetricLabel")
        layout.addWidget(value_label)
        layout.addWidget(text_label)
        return card

    def _build_table(self) -> QTableWidget:
        table = _BatchPreviewTable()
        table.setObjectName("batchPreviewTable")
        table.setHorizontalHeaderLabels(
            ["状态", "数据组", "必需文件", "可选文件", "说明"]
        )
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.verticalHeader().hide()
        table.setShowGrid(True)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        for group in self.preview.groups:
            self._add_group_row(table, group)
        table.setCurrentCell(-1, -1)
        return table

    def _add_group_row(self, table: QTableWidget, group: RecordingSourceCheckView) -> None:
        row = table.rowCount()
        table.insertRow(row)
        table.setRowHeight(row, 146)
        table.setCellWidget(row, 0, self._status_badge(group))
        group_item = QTableWidgetItem(group.group_name)
        group_item.setToolTip(group.group_name)
        table.setItem(row, 1, group_item)
        table.setCellWidget(row, 2, self._file_list(
            group.required_found, group.required_missing, required=True,
        ))
        table.setCellWidget(row, 3, self._file_list(
            group.optional_found, group.optional_missing, required=False,
        ))
        table.setCellWidget(row, 4, self._notes(group))

    @staticmethod
    def _status_badge(group: RecordingSourceCheckView) -> QWidget:
        holder = QWidget()
        holder.setObjectName("batchPreviewStatusHolder")
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(18, 0, 8, 0)
        if not group.import_eligible:
            text, object_name = "受阻", "batchPreviewStatusBlocked"
        elif group.status == "warning":
            text, object_name = "有警告", "batchPreviewStatusWarning"
        else:
            text, object_name = "可导入", "batchPreviewStatusReady"
        badge = QLabel(text)
        badge.setObjectName(object_name)
        layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        return holder

    @staticmethod
    def _file_list(found: tuple[str, ...], missing: tuple[str, ...], *, required: bool) -> QWidget:
        holder = QWidget()
        holder.setObjectName("batchPreviewFileListHolder")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        if missing and required:
            for filename in missing[:3]:
                chip = QLabel(f"⌑  {filename} 缺失")
                chip.setObjectName("batchPreviewMissingChip")
                chip.setWordWrap(True)
                layout.addWidget(chip)
            if len(missing) > 3:
                more = QLabel(f"另有 {len(missing) - 3} 个文件缺失")
                more.setObjectName("batchPreviewMoreFiles")
                more.setWordWrap(True)
                layout.addWidget(more)
        elif found:
            if required:
                available = QLabel("所需文件全部齐全")
                available.setObjectName("batchPreviewAvailableFiles")
                available.setWordWrap(True)
                layout.addWidget(available)
            else:
                for filename in found[:3]:
                    chip = QLabel(f"✓  {filename}")
                    chip.setObjectName("batchPreviewAvailableFiles")
                    chip.setWordWrap(True)
                    layout.addWidget(chip)
                if len(found) > 3:
                    more = QLabel(f"另有 {len(found) - 3} 个可选文件")
                    more.setObjectName("batchPreviewAvailableFiles")
                    more.setWordWrap(True)
                    layout.addWidget(more)
        else:
            empty = QLabel("—")
            empty.setObjectName("batchPreviewEmptyFiles")
            layout.addWidget(empty)
        layout.addStretch()
        return holder

    @staticmethod
    def _notes(group: RecordingSourceCheckView) -> QWidget:
        holder = QWidget()
        holder.setObjectName("batchPreviewNoteHolder")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(16, 10, 12, 10)
        if group.import_eligible:
            text = "确认后将导入此数据组。"
            object_name = "batchPreviewReadyNote"
        elif group.required_missing:
            text = "请补齐缺失的必需文件后再导入。"
            object_name = "batchPreviewBlockedNote"
        else:
            text = "请修正数据源后再导入此数据组。"
            object_name = "batchPreviewBlockedNote"
        note = QLabel(text)
        note.setObjectName(object_name)
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        return holder

    def _refresh_callout(self) -> None:
        blocked = len(self.preview.groups) - self.preview.eligible_count
        if self.preview.eligible_count:
            self.info_callout.setText(
                f"ⓘ  确认后将导入 {self.preview.eligible_count} 个符合条件的数据组。"
            )
        else:
            self.info_callout.setText(
                f"ⓘ  有 {blocked} 个数据组暂不可导入，请补齐必需文件后再确认。"
            )

    def _confirm(self) -> None:
        self._import_started = True
        self.confirm_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.table.setEnabled(False)
        self.progress_label.setText("正在准备项目… 0%")
        self.progress_label.show()
        self.progress_bar.show()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.import_confirmed.emit()

    def set_progress(self, group_name: str, percent: float) -> None:
        rounded_percent = round(percent)
        self.progress_label.setText(f"正在导入 {group_name} — {rounded_percent}%")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(rounded_percent)

    def set_opening_project(self) -> None:
        """Keep the import dialog responsive while its project is activated."""
        self._import_started = True
        self.confirm_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.table.setEnabled(False)
        self.progress_label.setText("正在打开导入的项目…")
        self.progress_label.show()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()

    def set_finished(self, message: str, *, success: bool) -> None:
        self.progress_label.setText(_translate_finished_message(message))
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100 if success else self.progress_bar.value())
        self.cancel_button.setText("关闭")
        self.cancel_button.setEnabled(True)
        self.close_button.setEnabled(True)
        self._import_started = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._import_started:
            event.ignore()
            return
        super().closeEvent(event)
