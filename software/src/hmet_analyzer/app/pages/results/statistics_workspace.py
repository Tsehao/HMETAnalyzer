"""Final Results-stage Statistics Analysis workspace."""

from __future__ import annotations

import json
from html import escape as html_escape
from pathlib import Path
from dataclasses import replace
from uuid import uuid4

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QHBoxLayout,
    QLayout,
    QLayoutItem,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyledItemDelegate,
    QStyle,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.safe_combo_box import SafeComboBox
from hmet_analyzer.app.widgets.recording_list import RecordingAnalysisSourceSelector
from hmet_analyzer.app.widgets.statistics_factor_mapping import FactorMappingEditor
from hmet_analyzer.app.widgets.statistics_figure_canvas import StatisticsFigureCanvas
from hmet_analyzer.app.widgets.statistics_metric_catalog import MetricCatalogWidget
from hmet_analyzer.app.widgets.statistics_provenance_panel import StatisticsProvenancePanel
from hmet_analyzer.app.widgets.statistics_source_table import StatisticsSourceTableModel
from hmet_analyzer.app.widgets.statistics_validation_findings import ValidationFindingsWidget
from hmet_analyzer.infrastructure.logging.logger import log_event
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_SECONDARY,
    ANALYSIS_LIGHT_SHADOW_GUTTER,
    ANALYSIS_LIGHT_TEXT,
    AnalysisLightGridContent,
    is_analysis_light_widget,
    install_analysis_light_card_shadow,
    paint_analysis_empty_hatch,
    register_analysis_light_grid_host,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.tokens import STATUS_OK
from hmet_analyzer.app.pages.analysis.aoi_page import AoiRunComboBox, _RUN_CHOICE_COLOR_ROLE
from hmet_analyzer.app.pages.results.page9_semantics import (
    AnalysisSpecV1,
    AnalysisDatasetSpecV2,
    FactorAssignment,
    FactorInference,
    MeasureDefinition,
    PAGE9_DEFAULT_EXPORT_LAYOUT,
    PAGE9_EXPORT_LAYOUT_CHOICES,
    PAGE9_METRIC_AVAILABLE,
    PAGE9_METRIC_CONDITION_ONLY,
    build_analysis_dataset_spec,
    build_analysis_spec,
    build_measure_registry,
    classify_page9_metric,
    infer_factor_structure,
    page9_layout_description,
    page9_layout_display_name,
    page9_metric_dependency_hint,
    page9_metric_hidden_from_picker,
)
from hmet_analyzer.app.pages.results.page9_presentation import (
    PREFLIGHT_STATUS_LABELS,
    Page9PreflightViewModel,
    build_page9_preflight_view_model,
)
from hmet_analyzer.application.dto.statistics import (
    AnalysisDatasetExportRequestView,
    AnalysisDatasetPreviewRequestView,
    GroupCompatibilityView,
)
from hmet_analyzer.app.analysis_source_display import (
    analysis_source_display_name,
    analysis_source_tooltip,
)
from headgaze_v01.application.statistics_condition_catalog import (
    build_condition_catalog_preview,
)
from headgaze_v01.application.statistics_projection import (
    build_recording_wide_projection,
)
from headgaze_v01.application.statistics_models import (
    AnalysisScope,
    RECIPE_SCHEMA_VERSION,
    FactorDefinition,
    FactorLevel,
    LabelFactorBinding,
    StatisticsDatasetRecipe,
    StatisticsDatasetExportOptions,
)


def _page9_metric_picker_state(metric, *, aoi_split: bool) -> tuple[str, str]:
    """Combine registry availability with the row-grain policy for one metric."""

    metric_id = str(getattr(metric, "metric_id", "") or "")
    state, reason = classify_page9_metric(metric_id, aoi_split=aoi_split)
    if state == PAGE9_METRIC_AVAILABLE and not bool(getattr(metric, "availability", True)):
        return "unavailable", str(
            getattr(metric, "unavailable_reason", None) or "当前来源未声明所需能力"
        )
    return state, reason


_PAGE9_METRIC_STATE_TAGS = {
    PAGE9_METRIC_CONDITION_ONLY: "整体值",
    "unavailable": "不可用",
}


def _page9_tagged_label(base_label: str, state: str) -> str:
    tag = _PAGE9_METRIC_STATE_TAGS.get(state)
    return f"{base_label}  · {tag}" if tag else base_label


def _page9_metric_picker_label(metric, state: str) -> str:
    name = getattr(metric, "display_name", None) or getattr(metric, "metric_id", "")
    return _page9_tagged_label(f"{name}  ({getattr(metric, 'unit', '')})", state)


def _page9_metric_picker_tooltip(metric, state: str, reason: str) -> str:
    """Plain tooltip for available metrics; reason plus muted hint otherwise."""

    metric_id = str(getattr(metric, "metric_id", "") or "")
    if state == PAGE9_METRIC_AVAILABLE:
        body = html_escape(str(getattr(metric, "definition", "") or "")).replace("\n", "<br>")
    else:
        body = html_escape(reason or "指标不可用")
    hint = page9_metric_dependency_hint(metric_id)
    if hint:
        body += (
            "<br><span style=\"color:#64748B;font-size:11px;\">"
            f"{html_escape(hint)}</span>"
        )
    return body


class _Page9MetricSelectionDialog(QDialog):
    """Categorised, transactional metric picker used by the Page9 dashboard."""

    def __init__(
        self,
        metrics,
        selected_ids=(),
        parent: QWidget | None = None,
        *,
        aoi_split: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page9MetricSelectionDialog")
        if parent is not None and is_analysis_light_widget(parent):
            self.setProperty("analysisLightTheme", True)
        self.setWindowTitle("选择指标")
        self.setModal(True)
        self.resize(760, 540)
        self.setMinimumSize(680, 440)
        self._checkboxes: dict[str, QCheckBox] = {}
        self._category_widgets: dict[str, QWidget] = {}

        self.setAutoFillBackground(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addWidget(QLabel("按类别选择一个或多个要写入分析数据集的指标。", objectName="page9DialogHint"))

        body = QHBoxLayout()
        body.setSpacing(12)
        self.category_list = QListWidget(objectName="page9MetricCategoryList")
        self.category_list.setFixedWidth(142)
        self.category_list.setFrameShape(QFrame.Shape.NoFrame)
        self.category_list.setSpacing(3)
        self.category_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body.addWidget(self.category_list)

        self.content_scroll = QScrollArea(objectName="page9MetricCategoryScroll")
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget(objectName="page9MetricCategoryContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(2, 2, 8, 2)
        content_layout.setSpacing(10)

        selected_set = set(selected_ids)
        grouped: dict[str, list[object]] = {}
        for metric in tuple(metrics):
            if page9_metric_hidden_from_picker(str(getattr(metric, "metric_id", ""))):
                continue
            grouped.setdefault(str(getattr(metric, "category", "其他") or "其他"), []).append(metric)
        for category, category_metrics in grouped.items():
            section = QFrame(objectName="page9MetricCategorySection")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(10, 8, 10, 8)
            section_layout.setSpacing(5)
            section_layout.addWidget(QLabel(category, objectName="page9MetricCategoryTitle"))
            metric_grid = QGridLayout()
            metric_grid.setHorizontalSpacing(18)
            metric_grid.setVerticalSpacing(4)
            for index, metric in enumerate(category_metrics):
                metric_id = str(getattr(metric, "metric_id", ""))
                state, reason = _page9_metric_picker_state(metric, aoi_split=aoi_split)
                label = _page9_metric_picker_label(metric, state)
                checkbox = QCheckBox(label, objectName="page9MetricDialogCheck")
                checkbox.setProperty("metricId", metric_id)
                checkbox.setProperty("metricState", state)
                checkbox.setEnabled(state == PAGE9_METRIC_AVAILABLE)
                checkbox.setToolTip(_page9_metric_picker_tooltip(metric, state, reason))
                checkbox.setChecked(metric_id in selected_set and state == PAGE9_METRIC_AVAILABLE)
                metric_grid.addWidget(checkbox, index // 2, index % 2)
                self._checkboxes[metric_id] = checkbox
            section_layout.addLayout(metric_grid)
            content_layout.addWidget(section)
            self._category_widgets[category] = section
            self.category_list.addItem(QListWidgetItem(category))
        content_layout.addStretch(1)
        self.content_scroll.setWidget(content)
        body.addWidget(self.content_scroll, 1)
        root.addLayout(body, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            objectName="page9MetricDialogButtons",
        )
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if save_button is not None:
            save_button.setText("保存")
            save_button.setObjectName("page9MetricDialogSave")
        if cancel_button is not None:
            cancel_button.setText("取消")
            cancel_button.setObjectName("page9MetricDialogCancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.category_list.currentRowChanged.connect(self._scroll_to_category)
        if self.category_list.count():
            self.category_list.setCurrentRow(0)

    def _scroll_to_category(self, row: int) -> None:
        if row < 0:
            return
        item = self.category_list.item(row)
        if item is not None:
            section = self._category_widgets.get(item.text())
            if section is not None:
                self.content_scroll.ensureWidgetVisible(section, 0, 8)

    def selected_metric_ids(self) -> tuple[str, ...]:
        return tuple(
            metric_id
            for metric_id, checkbox in self._checkboxes.items()
            if checkbox.isChecked() and checkbox.isEnabled()
        )


class _Page9CustomMetricSetDialog(QDialog):
    """Categorized dialog for creating, naming, and saving a custom metric set."""

    def __init__(
        self,
        metrics,
        selected_ids=(),
        default_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("page9CustomMetricSetDialog")
        if parent is not None and is_analysis_light_widget(parent):
            self.setProperty("analysisLightTheme", True)
        self.setWindowTitle("自定义指标集")
        self.setModal(True)
        self.resize(760, 540)
        self.setMinimumSize(680, 460)
        self._checkboxes: dict[str, QCheckBox] = {}
        self._category_widgets: dict[str, QWidget] = {}

        self.setAutoFillBackground(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        root.addWidget(
            QLabel("选择要包含在自定义指标集中的指标：", objectName="page9DialogHint")
        )

        body = QHBoxLayout()
        body.setSpacing(12)
        self.category_list = QListWidget(objectName="page9MetricCategoryList")
        self.category_list.setFixedWidth(142)
        self.category_list.setFrameShape(QFrame.Shape.NoFrame)
        self.category_list.setSpacing(3)
        self.category_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body.addWidget(self.category_list)

        self.content_scroll = QScrollArea(objectName="page9MetricCategoryScroll")
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget(objectName="page9MetricCategoryContent")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(2, 2, 8, 2)
        content_layout.setSpacing(10)

        selected_set = set(selected_ids)
        grouped: dict[str, list[object]] = {}
        for metric in tuple(metrics):
            grouped.setdefault(str(getattr(metric, "category", "其他") or "其他"), []).append(metric)
        for category, category_metrics in grouped.items():
            section = QFrame(objectName="page9MetricCategorySection")
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(10, 8, 10, 8)
            section_layout.setSpacing(5)
            section_layout.addWidget(QLabel(category, objectName="page9MetricCategoryTitle"))
            metric_grid = QGridLayout()
            metric_grid.setHorizontalSpacing(18)
            metric_grid.setVerticalSpacing(4)
            for index, metric in enumerate(category_metrics):
                metric_id = str(getattr(metric, "metric_id", ""))
                label = f"{getattr(metric, 'display_name', metric_id)}  ({getattr(metric, 'unit', '')})"
                checkbox = QCheckBox(label, objectName="page9MetricDialogCheck")
                checkbox.setProperty("metricId", metric_id)
                available = bool(getattr(metric, "availability", True))
                checkbox.setEnabled(available)
                checkbox.setToolTip(
                    str(getattr(metric, "definition", ""))
                    if available
                    else str(getattr(metric, "unavailable_reason", None) or "指标不可用")
                )
                checkbox.setChecked(metric_id in selected_set and available)
                metric_grid.addWidget(checkbox, index // 2, index % 2)
                self._checkboxes[metric_id] = checkbox
            section_layout.addLayout(metric_grid)
            content_layout.addWidget(section)
            self._category_widgets[category] = section
            self.category_list.addItem(QListWidgetItem(category))
        content_layout.addStretch(1)
        self.content_scroll.setWidget(content)
        body.addWidget(self.content_scroll, 1)
        root.addLayout(body, 1)

        footer_layout = QVBoxLayout()
        footer_layout.setSpacing(8)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_label = QLabel("指标集名称：", objectName="page9DialogFieldLabel")
        self.name_edit = QLineEdit(default_name, objectName="page9CustomSetNameEdit")
        self.name_edit.setPlaceholderText("请输入自定义指标集名称")
        self.name_edit.returnPressed.connect(self._on_confirm)
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        footer_layout.addLayout(name_row)

        self.error_label = QLabel(objectName="page9DialogError")
        self.error_label.setStyleSheet("color: #EF4444; font-size: 12px;")
        self.error_label.setVisible(False)
        footer_layout.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)
        self.confirm_button = QPushButton("确认", objectName="page9MetricDialogConfirm")
        self.cancel_button = QPushButton("取消", objectName="page9MetricDialogCancel")
        self.confirm_button.clicked.connect(self._on_confirm)
        self.cancel_button.clicked.connect(self.reject)
        btn_row.addWidget(self.confirm_button)
        btn_row.addWidget(self.cancel_button)
        footer_layout.addLayout(btn_row)

        root.addLayout(footer_layout)

        self.category_list.currentRowChanged.connect(self._scroll_to_category)
        if self.category_list.count():
            self.category_list.setCurrentRow(0)

    def _on_confirm(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            self.error_label.setText("请输入自定义指标集名称")
            self.error_label.setVisible(True)
            self.name_edit.setFocus()
            return
        if not self.selected_metric_ids():
            self.error_label.setText("请至少选择一项指标")
            self.error_label.setVisible(True)
            return
        self.error_label.setVisible(False)
        self.accept()

    def _scroll_to_category(self, row: int) -> None:
        if row < 0:
            return
        item = self.category_list.item(row)
        if item is not None:
            section = self._category_widgets.get(item.text())
            if section is not None:
                self.content_scroll.ensureWidgetVisible(section, 0, 8)

    def custom_set_name(self) -> str:
        return self.name_edit.text().strip()

    def selected_metric_ids(self) -> tuple[str, ...]:
        return tuple(
            metric_id
            for metric_id, checkbox in self._checkboxes.items()
            if checkbox.isChecked() and checkbox.isEnabled()
        )


class _Page9PresetSelectorDelegate(QStyledItemDelegate):
    """Render Page9 Preset combobox rows with light background and custom-set delete buttons."""

    delete_requested = Signal(int)  # row index

    ROW_HEIGHT = 34

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo
        self._hovered_btn_row: int | None = None

    def _is_custom_set(self, index: QModelIndex) -> bool:
        if not index.isValid():
            return False
        data = str(index.data(Qt.ItemDataRole.UserRole) or "")
        return data.startswith("custom_set:")

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        base = super().sizeHint(option, index)
        return QSize(max(260, int(base.width()) + 56), self.ROW_HEIGHT)

    def _row_rect(self, option_rect: QRect) -> QRect:
        try:
            view = self._combo.view() if self._combo else None
            viewport = view.viewport() if view else None
            if viewport and viewport.width() > 0:
                return QRect(0, option_rect.y(), viewport.width(), option_rect.height()).adjusted(4, 1, -4, -1)
        except RuntimeError:
            pass
        return option_rect.adjusted(4, 1, -4, -1)

    def _delete_button_rect(self, option_rect: QRect) -> QRect:
        row = self._row_rect(option_rect)
        btn_w = 48
        btn_h = 24
        btn_x = row.right() - btn_w - 6
        btn_y = row.top() + (row.height() - btn_h) // 2
        return QRect(btn_x, btn_y, btn_w, btn_h)

    def _delete_button_hit_rect(self, option_rect: QRect) -> QRect:
        return self._delete_button_rect(option_rect).adjusted(-2, -2, 2, 2)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        row = self._row_rect(option.rect)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        try:
            current = index.row() == self._combo.currentIndex()
        except RuntimeError:
            current = False
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # Force a light background on every item row to prevent dark OS theme from leaking
        painter.setPen(Qt.PenStyle.NoPen)
        if enabled and current:
            painter.setBrush(QColor("#EEF4FF"))
        elif enabled and hovered:
            painter.setBrush(QColor(ANALYSIS_LIGHT_SECONDARY))
        else:
            painter.setBrush(QColor(ANALYSIS_LIGHT_CARD))
        painter.drawRoundedRect(row, 6, 6)

        # Dot or icon
        dot_color_str = str(index.data(_RUN_CHOICE_COLOR_ROLE) or "")
        text_left = row.left() + 12
        if dot_color_str:
            dot_color = QColor(dot_color_str)
            if not dot_color.isValid():
                dot_color = QColor(ANALYSIS_LIGHT_MUTED)
            if not enabled:
                dot_color.setAlpha(120)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(dot_color)
            dot_rect = QRectF(row.left() + 10, row.center().y() - 4, 8, 8)
            painter.drawEllipse(dot_rect)
            text_left = row.left() + 26
        else:
            icon = index.data(Qt.ItemDataRole.DecorationRole)
            if icon is not None and not icon.isNull():
                icon_rect = QRectF(row.left() + 10, row.center().y() - 6, 12, 12)
                icon.paint(painter, icon_rect.toRect())
                text_left = icon_rect.right() + 8

        is_custom = self._is_custom_set(index)
        right_pad = -68 if is_custom else -30
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        text_rect = row.adjusted(int(text_left - row.left()), 0, right_pad, 0)
        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        label = QFontMetrics(font).elidedText(
            label,
            Qt.TextElideMode.ElideRight,
            max(0, text_rect.width()),
        )
        painter.setPen(
            QColor(
                ANALYSIS_LIGHT_ACCENT
                if current and enabled
                else ANALYSIS_LIGHT_TEXT
                if enabled
                else ANALYSIS_LIGHT_MUTED
            )
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )

        if not is_custom and current and enabled:
            painter.setPen(QColor(ANALYSIS_LIGHT_ACCENT))
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )

        if is_custom and enabled:
            btn_rect = self._delete_button_rect(option.rect)
            is_btn_hovered = (self._hovered_btn_row == index.row())
            if is_btn_hovered:
                painter.setPen(QPen(QColor("#DC2626"), 1))
                painter.setBrush(QColor("#EF4444"))
                painter.drawRoundedRect(btn_rect, 4, 4)
                btn_font = painter.font()
                btn_font.setPixelSize(11)
                btn_font.setBold(True)
                painter.setFont(btn_font)
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(btn_rect, Qt.AlignmentFlag.AlignCenter, "删除")
            else:
                painter.setPen(QPen(QColor("#FECACA"), 1))
                painter.setBrush(QColor("#FEF2F2"))
                painter.drawRoundedRect(btn_rect, 4, 4)
                btn_font = painter.font()
                btn_font.setPixelSize(11)
                btn_font.setBold(False)
                painter.setFont(btn_font)
                painter.setPen(QColor("#DC2626"))
                painter.drawText(btn_rect, Qt.AlignmentFlag.AlignCenter, "删除")

        painter.restore()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        try:
            combo = self._combo
            if combo is None:
                return super().eventFilter(obj, event)
            view = combo.view()
            viewport = view.viewport() if view else None
        except RuntimeError:
            return super().eventFilter(obj, event)

        if obj == viewport and view is not None:
            if event.type() == QEvent.Type.MouseMove:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                index = view.indexAt(pos)
                is_on_btn = False
                hovered_row = None
                if index.isValid() and (index.flags() & Qt.ItemFlag.ItemIsEnabled) and self._is_custom_set(index):
                    vrect = view.visualRect(index)
                    if self._delete_button_hit_rect(vrect).contains(pos):
                        is_on_btn = True
                        hovered_row = index.row()
                if self._hovered_btn_row != hovered_row:
                    self._hovered_btn_row = hovered_row
                    viewport.update()
                if is_on_btn:
                    viewport.setCursor(Qt.CursorShape.PointingHandCursor)
                    QToolTip.hideText()
                else:
                    viewport.setCursor(Qt.CursorShape.ArrowCursor)

            elif event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                    index = view.indexAt(pos)
                    if index.isValid() and (index.flags() & Qt.ItemFlag.ItemIsEnabled) and self._is_custom_set(index):
                        vrect = view.visualRect(index)
                        if self._delete_button_hit_rect(vrect).contains(pos):
                            self.delete_requested.emit(index.row())
                            return True

            elif event.type() == QEvent.Type.Leave:
                if self._hovered_btn_row is not None:
                    self._hovered_btn_row = None
                    viewport.update()
                viewport.setCursor(Qt.CursorShape.ArrowCursor)

        return super().eventFilter(obj, event)

    def editorEvent(self, event, model, option, index):  # noqa: N802
        if not (index.flags() & Qt.ItemFlag.ItemIsEnabled) or not self._is_custom_set(index):
            return super().editorEvent(event, model, option, index)

        try:
            view = self._combo.view() if self._combo else None
        except RuntimeError:
            view = None

        rect = option.rect if (option is not None and hasattr(option, "rect")) else (
            view.visualRect(index) if view else QRect()
        )
        hit_rect = self._delete_button_hit_rect(rect)
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()

        if event.type() == QEvent.Type.MouseMove:
            is_hovered = hit_rect.contains(pos)
            new_hover = index.row() if is_hovered else None
            if self._hovered_btn_row != new_hover:
                self._hovered_btn_row = new_hover
                if view and view.viewport():
                    view.viewport().update()
            if is_hovered:
                return True

        elif event.type() == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton and hit_rect.contains(pos):
                return True

        elif event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton and hit_rect.contains(pos):
                self.delete_requested.emit(index.row())
                return True

        return super().editorEvent(event, model, option, index)


def _configure_page9_preset_selector(
    combo: QComboBox,
    *,
    owner: QWidget | None = None,
) -> _Page9PresetSelectorDelegate:
    """Configure Page9 preset combo with light-themed popup and delete button support."""
    combo.setFixedHeight(36)
    combo.setProperty("reviewSelector", True)
    delegate = _Page9PresetSelectorDelegate(combo)
    combo.setItemDelegate(delegate)
    combo.setMaxVisibleItems(10)
    popup_view = combo.view()
    popup_view.setFrameShape(QFrame.Shape.NoFrame)
    popup_view.setSpacing(2)
    popup_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    popup_view.setAutoScroll(False)
    popup_view.setMouseTracking(True)
    popup_view.setObjectName("page9PresetPopupView")
    light_theme = is_analysis_light_widget(owner or combo)
    if light_theme:
        popup_view.setProperty("analysisLightTheme", True)
        popup_view.viewport().setObjectName("page9PresetPopupViewport")
    if popup_view.viewport():
        popup_view.viewport().setMouseTracking(True)
        popup_view.viewport().installEventFilter(delegate)
        if light_theme:
            popup_view.viewport().setProperty("analysisLightTheme", True)
        popup_view.viewport().setAutoFillBackground(False)
    popup_window = popup_view.window()
    if popup_window is not None:
        popup_window.setProperty("reviewSelector", True)
        popup_window.setObjectName("page9PresetPopup")
        if light_theme:
            popup_window.setProperty("analysisLightTheme", True)
        popup_window.setAutoFillBackground(False)
    for widget in (combo, popup_window):
        if widget is None:
            continue
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    return delegate


class _Page9EmptyStateIcon(QWidget):
    """Small outline-only empty-state mark used by the reference dashboard."""

    def __init__(self, kind: str = "metrics", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page9EmptyStateIcon")
        self.setFixedSize(42, 32)
        self._kind = kind

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(ANALYSIS_LIGHT_BORDER), 1.4)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._kind == "preview":
            tray = QRectF(7, 6, 28, 20)
            painter.drawRoundedRect(tray, 3, 3)
            painter.drawLine(7, 17, 16, 17)
            painter.drawArc(QRectF(14, 13, 14, 9), 180 * 16, 180 * 16)
            painter.drawLine(28, 17, 35, 17)
            return
        # Three pale bars/dots echo the metric empty-state glyph without
        # introducing a new icon dependency or a heavy decorative element.
        for x, height in ((11, 10), (21, 17), (31, 12)):
            painter.drawLine(x, 25, x, 25 - height)
            painter.drawEllipse(QRectF(x - 2, 25 - height - 4, 4, 4))


class _Page9InclusionDelegate(QStyledItemDelegate):
    """Paint the inclusion checkbox like the light reference table.

    QTableWidget's native item indicator inherits the application's blue
    accent. Page9 keeps the existing check-state/editor contract but paints
    only this first column with the compact outlined indicator in the
    reference screenshot.
    """

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        if index.column() != 0:
            super().paint(painter, option, index)
            return

        state = index.data(Qt.ItemDataRole.CheckStateRole)
        checked = state == Qt.CheckState.Checked or state == Qt.CheckState.Checked.value
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.save()
        if not enabled:
            # Disabled recordings must remain visibly disabled even if a
            # platform view reports a stale selection state for the row.
            painter.fillRect(option.rect, QColor("#F6F3EC"))
            text_color = QColor(ANALYSIS_LIGHT_MUTED)
        elif option.state & QStyle.StateFlag.State_Selected:
            # Do not inherit the platform highlight (which is often a dense
            # cobalt block on Windows).  Page9 uses the Golden Page selection
            # token consistently for checked and selected recordings.
            painter.fillRect(option.rect, QColor("#EEF4FF"))
            text_color = QColor(ANALYSIS_LIGHT_ACCENT)
        else:
            painter.fillRect(option.rect, QColor(ANALYSIS_LIGHT_CARD))
            text_color = option.palette.text().color()
        painter.setPen(text_color)
        painter.drawText(
            option.rect.adjusted(55, 0, 0, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()

        size = 14
        x = option.rect.left() + 6
        y = option.rect.center().y() - size // 2
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        indicator_color = ANALYSIS_LIGHT_BORDER if enabled else "#E8E2D7"
        painter.setPen(QPen(QColor(indicator_color), 1.2))
        painter.setBrush(QColor(ANALYSIS_LIGHT_CARD if enabled else "#F6F3EC"))
        painter.drawRoundedRect(x, y, size, size, 2, 2)
        if checked and enabled:
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_ACCENT), 1.7, Qt.PenStyle.SolidLine))
            painter.drawLine(x + 3, y + 7, x + 6, y + 10)
            painter.drawLine(x + 6, y + 10, x + 11, y + 4)
        painter.restore()


class _Page9OptionCheckBox(QCheckBox):
    """Lightweight outlined checkbox used by the Page9 export options."""

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        size = 14
        x = 0
        y = max(0, (self.height() - size) // 2)
        painter.setPen(QPen(QColor(ANALYSIS_LIGHT_MUTED), 1.2))
        painter.setBrush(QColor(ANALYSIS_LIGHT_CARD))
        painter.drawRoundedRect(x, y, size, size, 2, 2)
        if self.isChecked():
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_ACCENT), 1.7, Qt.PenStyle.SolidLine))
            painter.drawLine(x + 3, y + 7, x + 6, y + 10)
            painter.drawLine(x + 6, y + 10, x + 11, y + 4)
        painter.setPen(self.palette().text().color())
        painter.drawText(
            QRectF(21, 0, max(0, self.width() - 21), self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


def _page9_chart_axis_layout(widget: QWidget, maximum: float) -> tuple[
    int, int, int, int, QFontMetrics, tuple[str, ...]
]:
    """Measure the Page9 plot gutters from the labels the chart actually paints."""
    tick_font = widget.font()
    tick_font.setPixelSize(12)
    metrics = QFontMetrics(tick_font)
    tick_labels = tuple(f"{maximum * tick / 4:.2f}" for tick in range(5))
    widest_tick = max((metrics.horizontalAdvance(label) for label in tick_labels), default=0)
    width = max(1, widget.width())
    height = max(1, widget.height())
    right = max(1, width - 12)
    left = max(42, widest_tick + 12)
    if left >= right:
        left = max(0, right - 1)
    top = max(26, metrics.height() + 10)
    bottom = max(top + 1, height - metrics.height() - 24)
    if bottom >= height:
        bottom = max(top + 1, height - 1)
    return left, right, top, bottom, metrics, tick_labels


def _page9_chart_tooltip(values: tuple[tuple[str, float, str], ...]) -> str:
    """Keep full category identifiers available when a compact axis elides them."""
    return "\n".join(f"{label}: {value:.2f}" for label, value, _color in values)


def _page9_elide_category(metrics: QFontMetrics, label: str, width: float) -> str:
    """Fit a single category label to its measured chart slot."""
    return metrics.elidedText(
        label,
        Qt.TextElideMode.ElideRight,
        max(1, int(width)),
    )


class _Page9BarChart(QWidget):
    """Compact deterministic descriptive chart for the Page9 dashboard."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page9BarChart")
        self.setMinimumHeight(210)
        self._values: tuple[tuple[str, float, str], ...] = ()

    def set_values(self, values: tuple[tuple[str, float, str], ...]) -> None:
        self._values = tuple(values)
        self.setToolTip(_page9_chart_tooltip(self._values))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(ANALYSIS_LIGHT_CARD))
        if not self._values:
            paint_analysis_empty_hatch(painter, self.rect())
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无真实统计结果")
            return
        max_value = max((value for _label, value, _color in self._values), default=1.0)
        max_value = max(1.0, max_value)
        left, right, top, bottom, metrics, tick_labels = _page9_chart_axis_layout(
            self, max_value
        )
        tick_font = painter.font()
        tick_font.setPixelSize(12)
        painter.setFont(tick_font)
        painter.setPen(QPen(QColor(ANALYSIS_LIGHT_BORDER), 1))
        for tick, tick_label in enumerate(tick_labels):
            y = bottom - (bottom - top) * tick / 4
            painter.drawLine(left, int(y), right, int(y))
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            painter.drawText(
                QRectF(0, y - metrics.height() / 2, max(0, left - 8), metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                tick_label,
            )
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_BORDER), 1))
        group_width = (right - left) / max(1, len(self._values))
        for index, (label, value, color) in enumerate(self._values):
            x = left + group_width * index + group_width * 0.30
            height = (bottom - top) * value / max_value
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRectF(x, bottom - height, group_width * 0.40, height), 6, 6)
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            label_width = max(1, group_width * 0.88)
            label_rect = QRectF(
                x - group_width * 0.24,
                bottom + 6,
                label_width,
                metrics.height() + 2,
            )
            visible_label = _page9_elide_category(metrics, label, label_rect.width())
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                visible_label,
            )


class _Page9DistributionChart(QWidget):
    """Small box-and-points chart matching the Penpot distribution card."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page9DistributionChart")
        self.setMinimumHeight(210)
        self._values: tuple[tuple[str, float, str], ...] = ()
        self._samples: dict[str, tuple[float, ...]] = {}

    def set_values(self, values: tuple[tuple[str, float, str], ...]) -> None:
        self._values = tuple(values)
        self.setToolTip(_page9_chart_tooltip(self._values))
        self.update()

    def set_samples(self, samples: tuple[tuple[str, tuple[float, ...]], ...]) -> None:
        self._samples = {label: tuple(values) for label, values in samples}
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(ANALYSIS_LIGHT_CARD))
        if not self._values:
            paint_analysis_empty_hatch(painter, self.rect())
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无真实分布数据")
            return
        max_value = max(
            (sample for values in self._samples.values() for sample in values),
            default=max((value for _label, value, _color in self._values), default=1.0),
        )
        max_value = max(1.0, max_value)
        left, right, top, bottom, metrics, tick_labels = _page9_chart_axis_layout(
            self, max_value
        )
        tick_font = painter.font()
        tick_font.setPixelSize(12)
        painter.setFont(tick_font)
        painter.setPen(QPen(QColor(ANALYSIS_LIGHT_BORDER), 1))
        for tick, tick_label in enumerate(tick_labels):
            y = bottom - (bottom - top) * tick / 4
            painter.drawLine(left, int(y), right, int(y))
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            painter.drawText(
                QRectF(0, y - metrics.height() / 2, max(0, left - 8), metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                tick_label,
            )
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_BORDER), 1))
        group_width = (right - left) / max(1, len(self._values))
        for index, (label, value, color) in enumerate(self._values):
            x = left + group_width * (index + 0.5)
            samples = tuple(sorted(self._samples.get(label, ())))
            if samples:
                q1 = samples[(len(samples) - 1) // 4]
                median = samples[(len(samples) - 1) // 2]
                q3 = samples[min(len(samples) - 1, (3 * len(samples)) // 4)]
                low, high = samples[0], samples[-1]
            else:
                # A result bundle may contain only descriptive summaries. In
                # that case show the real mean marker and make the missing
                # distribution detail explicit instead of drawing sample dots.
                q1 = median = q3 = low = high = value
            def y_for(item: float) -> float:
                return bottom - (bottom - top) * item / max_value

            box_half_width = min(28.0, max(2.0, group_width * 0.32))
            cap_half_width = min(14.0, max(1.0, group_width * 0.16))
            painter.setPen(QPen(QColor(color), 2))
            painter.setBrush(QColor(color).lighter(175))
            painter.drawRoundedRect(
                QRectF(
                    x - box_half_width,
                    y_for(q3),
                    box_half_width * 2,
                    max(4, y_for(q1) - y_for(q3)),
                ),
                6,
                6,
            )
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_MUTED), 2))
            painter.drawLine(int(x), int(y_for(low)), int(x), int(y_for(high)))
            painter.drawLine(int(x - cap_half_width), int(y_for(low)), int(x + cap_half_width), int(y_for(low)))
            painter.drawLine(int(x - cap_half_width), int(y_for(high)), int(x + cap_half_width), int(y_for(high)))
            painter.setPen(QPen(QColor(ANALYSIS_LIGHT_TEXT), 2))
            painter.drawLine(int(x - box_half_width), int(y_for(median)), int(x + box_half_width), int(y_for(median)))
            painter.setPen(QColor(ANALYSIS_LIGHT_MUTED))
            label_rect = QRectF(
                x - group_width * 0.45,
                bottom + 6,
                max(1, group_width * 0.90),
                metrics.height() + 2,
            )
            visible_label = _page9_elide_category(metrics, label, label_rect.width())
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                visible_label,
            )


class _CompatStackedWidget(QStackedWidget):
    """Provide the old Results shell's zero-argument ``widget()`` helper."""

    def widget(self, index: int | None = None):  # noqa: N802
        if index is None:
            return self.currentWidget()
        return super().widget(index)


class _Page9ElidedLabel(QLabel):
    """Single-line Page9 label that keeps its complete value in a tooltip."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        object_name: str = "",
    ) -> None:
        super().__init__(parent)
        if object_name:
            self.setObjectName(object_name)
        self._full_text = ""
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._update_elided_text()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided_text()

    def _update_elided_text(self) -> None:
        width = max(0, self.contentsRect().width())
        visible = (
            self._full_text
            if width <= 0
            else QFontMetrics(self.font()).elidedText(
                self._full_text,
                Qt.TextElideMode.ElideRight,
                width,
            )
        )
        QLabel.setText(self, visible)


class _Page9FooterStatusLabel(_Page9ElidedLabel):
    """Keep the complete footer status available while eliding its display."""

    def setText(self, text: str) -> None:  # noqa: N802
        self.set_full_text(text)


class _Page9FlowLayout(QLayout):
    """Small wrapping layout for Page9's read-only condition chips."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:  # noqa: N802
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientations:  # noqa: N802
        # Qt virtual method (QLayoutItem), called by the framework.
        return Qt.Orientations()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        margins = self.contentsMargins()
        return self._do_layout(
            QRect(
                margins.left(),
                margins.top(),
                max(0, width - margins.left() - margins.right()),
                0,
            ),
            test_only=True,
        ) + margins.top() + margins.bottom()

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        margins = self.contentsMargins()
        self._do_layout(
            rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom()),
            test_only=False,
        )

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        margins = self.contentsMargins()
        width = max((item.minimumSize().width() for item in self._items), default=0)
        height = max((item.minimumSize().height() for item in self._items), default=0)
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        if not self._items:
            return 0
        x = rect.x()
        y = rect.y()
        line_height = 0
        right = rect.x() + rect.width()
        space_x = max(0, self.spacing())
        space_y = max(0, self.spacing())
        for item in self._items:
            hint = item.sizeHint()
            item_width = min(max(0, hint.width()), max(0, rect.width()))
            if item_width == 0 and rect.width() > 0:
                item_width = rect.width()
            item_height = (
                max(0, item.heightForWidth(item_width))
                if item.hasHeightForWidth()
                else max(0, hint.height())
            )
            next_x = x + item_width + space_x
            if x > rect.x() and next_x - space_x > right:
                x = rect.x()
                y += line_height + space_y
                line_height = 0
                next_x = x + item_width + space_x
            if not test_only:
                item.setGeometry(QRect(x, y, item_width, item_height))
            x = next_x
            line_height = max(line_height, item_height)
        return y + line_height - rect.y()


class _Page9DiagnosticsList(QListWidget):
    """Word-wrapped preflight diagnostics sized to their visible content."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self.setUniformItemSizes(False)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._last_layout_width = -1

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        width = self.viewport().width()
        if width != self._last_layout_width:
            self._last_layout_width = width
            QTimer.singleShot(0, self.update_content_height)

    def update_content_height(self) -> None:
        self.doItemsLayout()
        total_height = sum(
            max(1, self.sizeHintForRow(row))
            for row in range(self.count())
        )
        margins = self.contentsMargins()
        self.setFixedHeight(
            total_height
            + 2 * self.frameWidth()
            + margins.top()
            + margins.bottom()
        )


class _Page9StepStack(QStackedWidget):
    """Size the shared step area to the active Page9 page only."""

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()

    def hasHeightForWidth(self):  # noqa: N802
        page = self.currentWidget()
        if page is not None and page.objectName() == "page9Step2Page":
            return False
        return bool(page is not None and page.hasHeightForWidth())

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        page = self.currentWidget()
        if page is None:
            return super().heightForWidth(width)
        if page.objectName() == "page9Step2Page":
            return page.minimumSizeHint().height()
        if page.hasHeightForWidth():
            return page.heightForWidth(width)
        return page.sizeHint().height()


class _Page9StepButton(QPushButton):
    """Checkable Page9 step cell: numbered node, label, connector and status line.

    Visual states (no background block for hover/checked):
    - completed: solid accent node with a check mark, solid accent connector
      on the left, underline on hover to signal it is clickable;
    - current: solid accent node with a light ring, bold label;
    - pending: outlined gray node, gray label, dashed light-gray connectors.
    """

    _ACCENT = "#2563EB"
    _RING = "#BFDBFE"
    _UPCOMING_LINE = "#CBD5E1"
    _PENDING_TEXT = "#94A3B8"
    _MUTED_TEXT = "#64748B"
    _TEXT = "#1E293B"
    _NODE_DIAMETER = 22.0
    _NODE_CENTER_Y = 16.0
    _STATUS_TOP = 31.0

    def __init__(
        self,
        text: str,
        *,
        number: int,
        label: str,
        step_index: int,
        step_count: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._number = int(number)
        self._label = str(label)
        self._step_index = int(step_index)
        self._step_count = int(step_count)
        self._status_text = ""
        self.setObjectName("page9StepButton")
        self.setCheckable(True)
        self.setMinimumWidth(0)
        self.setMinimumHeight(48)
        self.setMaximumHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setProperty("stepState", "pending")
        self._keyboard_focus_visible = False
        font = self.font()
        font.setPixelSize(16)
        self.setFont(font)

    def set_status_text(self, text: str) -> None:
        """Muted one-line status under the label, e.g. '已纳入 1/9 条记录'."""

        text = str(text or "")
        if text != self._status_text:
            self._status_text = text
            self.update()

    def status_text(self) -> str:
        return self._status_text

    def _paint_connector(self, painter: QPainter, start: QPointF, end: QPointF, *, done: bool) -> None:
        if done:
            pen = QPen(QColor(self._ACCENT), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
        else:
            pen = QPen(QColor(self._UPCOMING_LINE), 1.0, Qt.PenStyle.DashLine, Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.drawLine(start, end)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        state = str(self.property("stepState") or "pending")
        reached = state in {"completed", "current"}
        completed = state == "completed"
        current = state == "current"
        accent = QColor(self._ACCENT)

        node_d = self._NODE_DIAMETER
        node_cy = self._NODE_CENTER_Y
        label_font = QFont(self.font())
        label_font.setPixelSize(16)
        label_font.setBold(current)
        label_metrics = QFontMetrics(label_font)
        group_gap = 8.0
        label_max_width = max(0, int(rect.width() - node_d - 2.0 * group_gap))
        display_label = label_metrics.elidedText(
            self._label, Qt.TextElideMode.ElideRight, label_max_width
        )
        label_width = float(label_metrics.horizontalAdvance(display_label))
        group_width = node_d + group_gap + label_width
        group_left = (rect.width() - group_width) / 2.0
        node_rect = QRectF(rect.left() + group_left, node_cy - node_d / 2.0, node_d, node_d)
        label_rect = QRectF(node_rect.right() + group_gap, node_cy - node_d / 2.0, label_width, node_d)

        # The connector before a step is "done" once that step is reached; the
        # connector after it is "done" only when the step itself is completed.
        if self._step_index > 0:
            self._paint_connector(
                painter,
                QPointF(rect.left(), node_cy),
                QPointF(node_rect.left(), node_cy),
                done=reached,
            )
        connector_start = label_rect.right() + group_gap
        if self._step_index < self._step_count - 1 and connector_start < rect.right():
            self._paint_connector(
                painter,
                QPointF(connector_start, node_cy),
                QPointF(rect.right(), node_cy),
                done=completed,
            )

        # Node: completed = solid with check, current = solid with light ring,
        # pending = white with gray outline.
        number_font = QFont(label_font)
        number_font.setPixelSize(12)
        number_font.setBold(True)
        if completed:
            painter.setPen(QPen(accent, 1.0))
            painter.setBrush(accent)
            painter.drawEllipse(node_rect)
            # Draw the check as two strokes so it does not depend on a symbol font.
            check_pen = QPen(QColor("#FFFFFF"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(check_pen)
            cx = node_rect.center().x()
            cy = node_rect.center().y()
            painter.drawLine(QPointF(cx - 4.0, cy + 0.5), QPointF(cx - 1.2, cy + 3.3))
            painter.drawLine(QPointF(cx - 1.2, cy + 3.3), QPointF(cx + 4.0, cy - 3.0))
        elif current:
            painter.setPen(QPen(QColor(self._RING), 3.0))
            painter.setBrush(accent)
            painter.drawEllipse(node_rect.adjusted(1.5, 1.5, -1.5, -1.5))
            painter.setFont(number_font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(node_rect, Qt.AlignmentFlag.AlignCenter, str(self._number))
        else:
            painter.setPen(QPen(QColor(self._UPCOMING_LINE), 1.5))
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(node_rect.adjusted(0.75, 0.75, -0.75, -0.75))
            painter.setFont(number_font)
            painter.setPen(QColor(self._PENDING_TEXT))
            painter.drawText(node_rect, Qt.AlignmentFlag.AlignCenter, str(self._number))

        if self.hasFocus() and self._keyboard_focus_visible:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(accent, 1.25))
            painter.drawRoundedRect(
                QRectF(node_rect.left() - 4.0, node_cy - 13.0, group_width + 8.0, 26.0),
                6.0,
                6.0,
            )

        painter.setFont(label_font)
        painter.setPen(QColor(self._PENDING_TEXT if state == "pending" else self._TEXT))
        painter.drawText(
            label_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            display_label,
        )
        # Completed steps are clickable: show an underline only while hovered.
        if completed and self.underMouse():
            painter.setPen(QPen(accent, 1.5))
            painter.drawLine(
                QPointF(label_rect.left(), node_cy + 11.0),
                QPointF(label_rect.right(), node_cy + 11.0),
            )

        status_font = QFont(self.font())
        status_font.setPixelSize(12)
        status_font.setBold(False)
        painter.setFont(status_font)
        painter.setPen(QColor(self._PENDING_TEXT if state == "pending" else self._MUTED_TEXT))
        status_width = max(0.0, rect.width() - 8.0)
        status_rect = QRectF(
            rect.left() + group_left + group_width / 2.0 - status_width / 2.0,
            self._STATUS_TOP,
            status_width,
            16.0,
        )
        status_metrics = QFontMetrics(status_font)
        painter.drawText(
            status_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            status_metrics.elidedText(self._status_text, Qt.TextElideMode.ElideRight, int(status_width)),
        )

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().leaveEvent(event)
        self.update()

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().focusInEvent(event)
        if event.reason() in {
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        }:
            self._keyboard_focus_visible = True
        elif event.reason() == Qt.FocusReason.MouseFocusReason:
            self._keyboard_focus_visible = False
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().focusOutEvent(event)
        self._keyboard_focus_visible = False
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._keyboard_focus_visible = False
        self.update()
        super().mousePressEvent(event)


class _Page9MetricOptionCheckBox(QCheckBox):
    """Page9 metric option that elides its label within the library column."""

    def __init__(self, full_text: str, parent: QWidget | None = None) -> None:
        super().__init__(full_text, parent)
        self._page9_full_text = str(full_text or "")
        self.setAccessibleName(self._page9_full_text)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._page9_update_elided_text()

    def set_page9_full_text(self, text: str) -> None:
        """Replace the label (e.g. after a grain change adds a state tag)."""

        self._page9_full_text = str(text or "")
        self.setAccessibleName(self._page9_full_text)
        self._page9_update_elided_text()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._page9_update_elided_text()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._page9_update_elided_text()

    def _page9_update_elided_text(self) -> None:
        text_width = max(0, self.contentsRect().width() - 34)
        visible = QFontMetrics(self.font()).elidedText(
            self._page9_full_text,
            Qt.TextElideMode.ElideRight,
            text_width,
        )
        QCheckBox.setText(self, visible)


class _Page9SelectedMeasureCard(QFrame):
    """Compact selected-measure tile with a hover-only remove action."""

    remove_requested = Signal(str)

    def __init__(self, metric_id: str, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.metric_id = str(metric_id)
        self.setObjectName("page9SelectedMeasureCard")
        self.setFixedHeight(38)
        self.setProperty("measureHovered", False)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 3, 6, 3)
        layout.setSpacing(5)
        self.name_label = QLabel(name, objectName="page9SelectedMeasureName")
        self.name_label.setWordWrap(True)
        self.name_label.setMaximumHeight(26)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.name_label.installEventFilter(self)
        layout.addWidget(self.name_label, 1)

        self.remove_slot = QWidget(objectName="page9SelectedMeasureRemoveSlot")
        self.remove_slot.setFixedSize(20, 20)
        self.remove_slot.installEventFilter(self)
        remove_layout = QVBoxLayout(self.remove_slot)
        remove_layout.setContentsMargins(0, 0, 0, 0)
        remove_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.remove_button = QToolButton(
            text="×",
            objectName="page9SelectedMeasureRemoveButton",
        )
        self.remove_button.setFixedSize(18, 18)
        self.remove_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.remove_button.setAccessibleName(f"从指标备选中移除：{name}")
        self.remove_button.setToolTip(f"移除指标：{name}")
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.metric_id))
        self.remove_button.installEventFilter(self)
        remove_layout.addWidget(self.remove_button)
        layout.addWidget(self.remove_slot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.remove_button.show()

    def _set_hovered(self, hovered: bool) -> None:
        hovered = bool(hovered)
        if bool(self.property("measureHovered")) == hovered:
            return
        self.setProperty("measureHovered", hovered)
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _sync_hover_with_cursor(self) -> None:
        local_position = self.mapFromGlobal(QCursor.pos())
        self._set_hovered(self.rect().contains(local_position))

    def enterEvent(self, event) -> None:
        self._set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._sync_hover_with_cursor()
        super().leaveEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Enter:
            self._set_hovered(True)
        elif event.type() == QEvent.Type.Leave:
            self._sync_hover_with_cursor()
        return super().eventFilter(watched, event)


class StatisticsWorkspace(QWidget):
    """Recipe-first workspace with reachable readiness states for all tabs."""

    participant_selected = Signal(str)
    recipe_save_requested = Signal(object)
    recipe_validate_requested = Signal(object)
    dataset_create_requested = Signal(object, str)
    dataset_preview_requested = Signal(object)
    dataset_export_requested = Signal(object)
    individual_compute_requested = Signal(object)
    group_compute_requested = Signal(object)
    export_requested = Signal(object)
    analysis_source_changed = Signal(str, str)
    recording_sources_retry_requested = Signal()
    epoch_navigation_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statisticsWorkspace")
        self.setAutoFillBackground(False)
        register_analysis_light_page(self)
        self._saved = False
        self._recipe_sha256 = ""
        self._validation_sha256 = ""
        self._validation_error_count = 0
        self._current_recipe = None
        self._project_id = ""
        self._project_name = None
        self._validation = None
        self._dataset = None
        self._dataset_summary = None
        self._dataset_readiness = None
        self._dataset_preview = None
        self._page9_rtgct_specs: tuple[dict[str, Any], ...] = ()
        self._page9_preview_step_pending = False
        self._dataset_export_receipts = ()
        self._result_bundle = None
        self._group_compatibility = None
        self._page9_sources = ()
        self._page9_pending_recordings = ()
        self._page9_sources_loaded = False
        self._page9_sources_loading = False
        self._page9_metrics = ()
        self._page9_selected_metric_order: list[str] = []
        self._page9_presets = ()
        self._custom_metric_sets_by_project: dict[str, list[dict[str, Any]]] = {}
        self._preset_combo_updating = False
        self._last_selected_preset_data: str | None = None
        self._statistics_controller = None
        self._page9_filter_ready_only = False
        self._page9_scope_collapsed = False
        self._source_row_selectors: dict[str, RecordingAnalysisSourceSelector] = {}
        self._page9_metric_checkboxes: dict[str, QCheckBox] = {}
        self._page9_metric_category_by_id: dict[str, str] = {}
        self._page9_metric_category_headers: dict[str, QLabel] = {}
        self._page9_measure_registry: dict[str, MeasureDefinition] = {}
        self._page9_factor_rows: list[tuple[QLabel, QLabel]] = []
        self._page9_metric_dialog: _Page9MetricSelectionDialog | None = None
        self._page9_epoch_factor_source_ready = False
        self._page9_epoch_factor_definitions: tuple[FactorDefinition, ...] = ()
        self._page9_epoch_label_bindings: tuple[LabelFactorBinding, ...] = ()
        self._page9_epoch_label_display_names: dict[str, str] = {}
        self._page9_factor_level_display_names: dict[tuple[str, str], str] = {}
        self._page9_aoi_display_names: dict[str, str] = {}
        self._page9_factor_assignment_names: dict[tuple[str, str], str] = {}
        self._page9_factor_assignments_by_recording: dict[str, tuple[FactorAssignment, ...]] = {}
        self._page9_factor_inferences: tuple[FactorInference, ...] = ()
        self._page9_analysis_spec: AnalysisSpecV1 | None = None
        self._page9_dataset_spec: AnalysisDatasetSpecV2 | None = None
        self._page9_builder_group_touched = False
        self._page9_builder_unit_touched = False
        self._page9_preview_requested = False
        self._page9_preview_pipeline_stage = ""
        self._page9_transient_progress_message = ""
        # Identity of the recipe the running pipeline asked the controller to
        # save; a different (late or auto-restored) recipe must not continue it.
        self._page9_pipeline_recipe_sha256 = ""
        self._page9_pipeline_locked_widgets = None
        self._page9_scope_metric_values: dict[str, QLabel] = {}
        self._page9_summary_card_values: dict[str, dict[str, QLabel]] = {}
        self._page9_preflight_rows: dict[str, tuple[QLabel, QLabel, QLabel, QPushButton]] = {}
        self._page9_preflight_view_model: Page9PreflightViewModel | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.nav = self._navigation()
        root.addWidget(self.nav)
        self.stack = _CompatStackedWidget()
        self.recipe_page = self._recipe_page()
        self.individual_page = self._individual_page()
        self.group_page = self._group_page()
        self.export_page = self._export_page()
        self._pages = (self.recipe_page, self.individual_page, self.group_page, self.export_page)
        for page in self._pages:
            self.stack.addWidget(page)
        root.addWidget(self.stack, 1)
        # Keep the existing recipe/result controls and signal contract alive,
        # but make the Page9 dashboard the visible Results presentation.
        self.nav.hide()
        self.stack.hide()
        self.page9_surface = self._build_page9_surface()
        root.addWidget(self.page9_surface, 1)
        self._refresh_page9_factor_summary()
        self._update_page9_metric_count()
        self._update_create_enabled()
        self._refresh_page9_readiness_summary()

    _PAGE9_STEPS = (
        ("1", "记录与数据源"),
        ("2", "条件与指标"),
        ("3", "数据预览与导出"),
    )

    _PAGE9_METRIC_LABELS = {
        "fixation_count": "注视次数",
        "fixation_duration_mean_ms": "平均注视时长",
        "fixation_duration_median_ms": "注视时长中位数",
        "fixation_duration_sd_ms": "注视时长标准差",
        "first_fixation_latency_ms": "首次注视潜伏期",
        "saccade_count": "眼跳次数",
        "saccade_duration_mean_ms": "平均眼跳时长",
        "saccade_amplitude_mean_deg": "平均眼跳幅度",
        "saccade_peak_velocity_mean_deg_s": "平均眼跳峰值速度",
        "blink_count": "眨眼次数",
        "blink_rate_hz": "眨眼频率",
        "aoi_dwell_time_ms": "AOI 停留时长",
        "aoi_dwell_proportion": "AOI 停留比例",
        "aoi_entry_count": "AOI 进入次数",
        "aoi_transition_probability": "AOI 转移概率",
        "aoi_transition_count": "AOI 转移次数",
        "scanpath_length_px": "视线路径长度",
        "gaze_dispersion_px": "注视离散度",
        "pupil_mean_mm": "平均瞳孔直径",
        "pupil_sd_mm": "瞳孔直径变异",
        "pupil_change_mean_mm": "平均瞳孔变化",
    }
    _PAGE9_METRIC_CATEGORIES = {
        "fixation": "注视",
        "saccade": "眼跳",
        "blink": "眨眼",
        "aoi engagement": "AOI 参与",
        "transitions": "AOI 转移",
        "gaze geometry": "注视几何",
        "pupil": "瞳孔",
    }
    _PAGE9_METRIC_UNITS = {
        "events": "次",
        "samples": "个样本",
        "entries": "次",
        "transitions": "次",
        "degrees": "度",
        "deg/s": "度/秒",
        "px": "像素",
        "ratio": "比例",
    }

    def _build_page9_surface(self) -> QWidget:
        surface = QWidget(objectName="page9StatisticsSurface")
        surface.setProperty("analysisLightTheme", True)
        surface.setAutoFillBackground(False)
        self.page9_statistics_surface = surface
        outer = QVBoxLayout(surface)
        outer.setContentsMargins(16, 12, 16, 16)
        outer.setSpacing(12)

        header = QVBoxLayout()
        header.setSpacing(4)
        title = QLabel("分析数据集", objectName="page9Title")
        title.setContentsMargins(3, 0, 0, 0)
        header.addWidget(title)
        subtitle = QLabel(
            "检查生成的数据，并选择 CSV 导出方式。本应用不执行推断统计。",
            objectName="page9Subtitle",
        )
        subtitle.setWordWrap(True)
        subtitle.setContentsMargins(3, 0, 0, 0)
        header.addWidget(subtitle)
        outer.addLayout(header)

        page_gutter = ANALYSIS_LIGHT_SHADOW_GUTTER // 2
        self._page9_workspace_gutter = page_gutter
        self.page9_step_bar_host = QWidget(objectName="page9StepBarHost")
        self.page9_step_bar_host.setAutoFillBackground(False)
        step_bar_host_layout = QHBoxLayout(self.page9_step_bar_host)
        step_bar_host_layout.setContentsMargins(page_gutter, 0, page_gutter, 0)
        step_bar_host_layout.setSpacing(0)
        self.page9_step_bar = self._build_page9_step_bar()
        step_bar_host_layout.addWidget(self.page9_step_bar)
        outer.addWidget(self.page9_step_bar_host)

        scroll = QScrollArea(objectName="page9ContentScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        step_stack = _Page9StepStack(objectName="page9StepStack")
        step_pages = (
            self._build_page9_step1_page(),
            self._build_page9_step2_page(),
            self._build_page9_step3_page(),
        )
        for page in step_pages:
            step_stack.addWidget(page)
        # The stack used to be the scroll area's direct content. Keep its
        # expanding vertical policy now that the grid host wraps it, so short
        # workflow steps still fit the viewport and leave the footer pinned.
        step_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.page9_step_stack = step_stack
        content = AnalysisLightGridContent()
        content.setObjectName("page9GridContent")
        content.setAutoFillBackground(False)
        content.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(step_stack)
        # The active step's size policy decides whether the host fills the
        # viewport or follows a taller page's preferred height.
        content_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        register_analysis_light_grid_host(self, content, scroll)
        scroll.setWidget(content)
        self.page9_grid_content = content
        self.page9_content_scroll = scroll
        scroll.viewport().installEventFilter(self)
        scroll.verticalScrollBar().rangeChanged.connect(
            lambda _minimum, _maximum: self._schedule_page9_workflow_surface_inset_sync()
        )
        outer.addWidget(scroll, 1)

        self.page9_action_bar_host = QWidget(objectName="page9ActionBarHost")
        self.page9_action_bar_host.setAutoFillBackground(False)
        action_bar_host_layout = QHBoxLayout(self.page9_action_bar_host)
        action_bar_host_layout.setContentsMargins(page_gutter, 0, page_gutter, 0)
        action_bar_host_layout.setSpacing(0)
        action_bar_host_layout.addWidget(self._build_page9_footer())
        outer.addWidget(self.page9_action_bar_host, 0)
        self._apply_page9_step(0)
        self._schedule_page9_workflow_surface_inset_sync()
        return surface

    def _schedule_page9_workflow_surface_inset_sync(self) -> None:
        """Coalesce viewport geometry changes into one layout update."""

        if getattr(self, "_page9_workflow_inset_sync_pending", False):
            return
        self._page9_workflow_inset_sync_pending = True
        QTimer.singleShot(0, self._sync_page9_workflow_surface_insets)

    def _sync_page9_workflow_surface_insets(self) -> None:
        """Keep workflow cards aligned to the scroll viewport when its bar appears."""

        self._page9_workflow_inset_sync_pending = False
        scroll = getattr(self, "page9_content_scroll", None)
        if scroll is None:
            return
        gutter = int(getattr(self, "_page9_workspace_gutter", 12))
        scrollbar_inset = max(0, scroll.width() - scroll.viewport().width())
        right_margin = gutter + scrollbar_inset
        for host in (
            getattr(self, "page9_step_bar_host", None),
            getattr(self, "page9_action_bar_host", None),
        ):
            if host is None or host.layout() is None:
                continue
            layout = host.layout()
            left, top, current_right, bottom = layout.getContentsMargins()
            if left != gutter or current_right != right_margin:
                layout.setContentsMargins(gutter, top, right_margin, bottom)
                layout.activate()

    def eventFilter(self, watched, event) -> bool:
        scroll = getattr(self, "page9_content_scroll", None)
        if (
            scroll is not None
            and watched is scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._schedule_page9_workflow_surface_inset_sync()
        generate_button = getattr(self, "page9_generate_preview_button", None)
        if (
            generate_button is not None
            and watched is generate_button
            and event.type() in {QEvent.Type.EnabledChange, QEvent.Type.ToolTipChange}
        ):
            self._sync_page9_preview_empty_action()
        return super().eventFilter(watched, event)

    def _sync_page9_preview_empty_action(self) -> None:
        """Mirror the toolbar generate-preview button's enabled state and tooltip."""

        action = getattr(self, "page9_preview_empty_action", None)
        generate_button = getattr(self, "page9_generate_preview_button", None)
        if action is None or generate_button is None:
            return
        action.setEnabled(generate_button.isEnabled())
        action.setToolTip(generate_button.toolTip())

    def _page9_preview_empty_action_clicked(self) -> None:
        """Run the same handler as the generate-preview button, only when it is enabled."""

        if self.page9_generate_preview_button.isEnabled():
            self._page9_generate_preview_requested()

    def _build_page9_step_bar(self) -> QWidget:
        """Three numbered step cells with summary details kept accessible."""

        bar = QWidget(objectName="page9StepBar")
        bar.setFixedHeight(52)
        layout = QVBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        steps_row = QHBoxLayout()
        steps_row.setContentsMargins(0, 0, 0, 0)
        steps_row.setSpacing(0)
        self.page9_step_buttons: list[QPushButton] = []
        for index, (number, label) in enumerate(self._PAGE9_STEPS):
            button = _Page9StepButton(
                f"{number}  {label}",
                number=number,
                label=label,
                step_index=index,
                step_count=len(self._PAGE9_STEPS),
            )
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"前往第 {number} 步：{label}")
            button.clicked.connect(lambda _checked=False, step=index: self._apply_page9_step(step))
            steps_row.addWidget(button, 1)
            self.page9_step_buttons.append(button)
        layout.addLayout(steps_row)
        summary_row = QWidget(objectName="page9StepSummaryRow")
        summary_layout = QHBoxLayout(summary_row)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_layout.setSpacing(8)
        self.page9_step_progress = QLabel("", objectName="page9StepProgress")
        self.page9_step_progress.setMinimumWidth(0)
        summary_layout.addWidget(self.page9_step_progress, 0)
        summary_layout.addStretch(1)
        self.page9_workflow_summary = _Page9ElidedLabel(
            "—", object_name="page9WorkflowSummary"
        )
        self.page9_workflow_summary.setMinimumWidth(0)
        self.page9_workflow_summary.setSizePolicy(
            QSizePolicy.Policy.MinimumExpanding,
            QSizePolicy.Policy.Fixed,
        )
        summary_layout.addWidget(self.page9_workflow_summary, 1)
        self.page9_step_summary_row = summary_row
        summary_row.hide()
        layout.addWidget(summary_row)
        return bar

    def _build_page9_step1_page(self) -> QWidget:
        page = QWidget(objectName="page9Step1Page")
        layout = QVBoxLayout(page)
        gutter = ANALYSIS_LIGHT_SHADOW_GUTTER // 2
        layout.setContentsMargins(gutter, gutter, gutter, gutter)
        layout.setSpacing(ANALYSIS_LIGHT_SHADOW_GUTTER // 2)
        self.page9_inclusion_card = self._build_page9_inclusion_card()
        layout.addWidget(self.page9_inclusion_card, 1)
        return page

    def _build_page9_review_strip(
        self, object_name: str, *, edit_step: int
    ) -> tuple[QFrame, _Page9ElidedLabel]:
        strip = QFrame(objectName=object_name)
        layout = QHBoxLayout(strip)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(8)
        layout.addWidget(QLabel("上一步回顾", objectName="page9ReviewCaption"), 0)
        summary = _Page9ElidedLabel(
            "0 条记录 · 0 个条件 · 0 个指标 · 按记录汇总",
            object_name=f"{object_name}Summary",
        )
        summary.setMinimumWidth(0)
        layout.addWidget(summary, 1)
        edit = QPushButton("编辑 ›", objectName="page9TextLink")
        edit.setCursor(Qt.CursorShape.PointingHandCursor)
        edit.clicked.connect(lambda: self._apply_page9_step(edit_step))
        layout.addWidget(edit, 0)
        return strip, summary

    def _build_page9_step2_page(self) -> QWidget:
        page = QWidget(objectName="page9Step2Page")
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(page)
        gutter = ANALYSIS_LIGHT_SHADOW_GUTTER // 2
        # Keep the recipe builder fitted to its pinned footer at the project
        # minimum size; the shared page surface already provides a vertical
        # breathing edge, while this step reserves the shadow gutter laterally.
        layout.setContentsMargins(gutter, 0, gutter, 0)
        layout.setSpacing(8)

        # The output builder performs an initial refresh while it is created;
        # keep its existing diagnostic target available until the preflight
        # card below adopts it into the visible layout.
        self.page9_builder_warning_label = QLabel(objectName="page9BuilderWarning")
        self.page9_builder_warning_label.setWordWrap(True)
        self.page9_builder_warning_label.setVisible(False)
        self.page9_factors_card = self._build_page9_factors_card()
        self.page9_variables_card = self._build_page9_variables_card()
        self.page9_model_card = self._build_page9_model_card()
        self.page9_aoi_source_card = self._build_page9_aoi_source_card()
        self.page9_factors_card.hide()
        self.page9_aoi_source_card.hide()
        self.page9_preflight_card = self._build_page9_preflight_card()

        self.page9_scope_review_strip = QFrame(objectName="page9ScopeReviewStrip")
        review_layout = QHBoxLayout(self.page9_scope_review_strip)
        review_layout.setContentsMargins(12, 6, 12, 6)
        review_layout.setSpacing(8)
        review_layout.addWidget(QLabel("数据来源", objectName="page9ReviewCaption"), 0)
        review_layout.addWidget(self.page9_scope_summary_label, 1)
        self.page9_scope_edit_button = QPushButton("编辑 ›", objectName="page9TextLink")
        self.page9_scope_edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_scope_edit_button.clicked.connect(lambda: self._apply_page9_step(0))
        review_layout.addWidget(self.page9_scope_edit_button, 0)
        layout.addWidget(self.page9_scope_review_strip, 0)

        configuration_grid = QWidget(objectName="page9ConfigurationGrid")
        configuration_layout = QHBoxLayout(configuration_grid)
        configuration_layout.setContentsMargins(0, 0, 0, 0)
        configuration_layout.setSpacing(12)
        self.page9_variables_card.setMinimumWidth(250)
        self.page9_variables_card.setMaximumWidth(310)
        self.page9_variables_card.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding,
        )
        configuration_layout.addWidget(self.page9_variables_card, 1)

        structure_column = QWidget(objectName="page9DatasetStructureColumn")
        structure_column.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        structure_layout = QVBoxLayout(structure_column)
        structure_layout.setContentsMargins(gutter, 0, gutter, 0)
        structure_layout.setSpacing(8)
        structure_layout.addWidget(self.page9_model_card, 1)
        structure_scroll = QScrollArea(objectName="page9StructureScroll")
        structure_scroll.setWidgetResizable(True)
        structure_scroll.setFrameShape(QFrame.Shape.NoFrame)
        structure_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        structure_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        structure_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        structure_scroll.setWidget(structure_column)
        configuration_layout.addWidget(structure_scroll, 3)
        self.page9_preflight_card.setMinimumWidth(250)
        self.page9_preflight_card.setMaximumWidth(300)
        self.page9_preflight_card.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding,
        )
        configuration_layout.addWidget(self.page9_preflight_card, 0)
        configuration_layout.setStretch(0, 1)
        configuration_layout.setStretch(1, 3)
        configuration_layout.setStretch(2, 1)
        configuration_grid.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.page9_configuration_grid = configuration_grid
        self.page9_dataset_structure_column = structure_column
        self.page9_dataset_structure_scroll = structure_scroll

        self.page9_recipe_advanced_toggle = QToolButton(
            objectName="page9AdvancedRecipeToggle"
        )
        self.page9_recipe_advanced_toggle.setText("高级设置")
        self.page9_recipe_advanced_toggle.setToolTip("编辑数据集模板与 recipe")
        self.page9_recipe_advanced_toggle.setMinimumWidth(0)
        self.page9_recipe_advanced_toggle.setSizePolicy(
            QSizePolicy.Policy.Minimum,
            QSizePolicy.Policy.Fixed,
        )
        self.page9_recipe_advanced_toggle.setCheckable(True)
        self.page9_recipe_advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.page9_recipe_advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.page9_recipe_advanced_toggle.toggled.connect(
            self._page9_toggle_advanced_recipe
        )
        self.page9_preset_panel = QWidget(objectName="page9AdvancedRecipePanel")
        preset_panel_layout = QVBoxLayout(self.page9_preset_panel)
        preset_panel_layout.setContentsMargins(0, 0, 0, 0)
        preset_status_card = QFrame(objectName="page9PresetStatusCard")
        preset_status_layout = QHBoxLayout(preset_status_card)
        preset_status_layout.setContentsMargins(12, 0, 12, 0)
        preset_status_layout.setSpacing(8)
        preset_status_layout.addWidget(QLabel("ⓘ", objectName="page9PresetInfoIcon"))
        self.page9_preset_status = QLabel("预设只填充数据集草稿，不会自动保存或运行统计", objectName="page9Muted")
        self.page9_preset_status.setWordWrap(True)
        self.page9_preset_status.setMinimumWidth(0)
        self.page9_preset_status.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        preset_status_layout.addWidget(self.page9_preset_status, 1)
        preset_panel_layout.addWidget(preset_status_card, 0)
        self.page9_preset_panel.setVisible(False)

        self.page9_model_heading_layout.addWidget(self.page9_recipe_advanced_toggle, 0)
        self.page9_model_card.layout().addWidget(self.page9_preset_panel, 0)
        layout.addWidget(configuration_grid, 1)
        return page

    def _page9_toggle_advanced_recipe(self, expanded: bool) -> None:
        self.page9_preset_panel.setVisible(bool(expanded))
        self.page9_recipe_advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def _build_page9_aoi_source_card(self) -> QFrame:
        card = QFrame(objectName="page9AoiSourceCard")
        self.page9_aoi_source_summary = QLabel("", objectName="page9AoiSourceSummary")
        self.page9_aoi_source_summary.setVisible(False)
        return card

    def _build_page9_preflight_card(self) -> QFrame:
        card = QFrame(objectName="page9PreflightCard")
        install_analysis_light_card_shadow(card)
        card.setMinimumWidth(232)
        card.setMaximumWidth(292)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        heading.setSpacing(6)
        heading.addWidget(QLabel("生成前检查", objectName="page9SectionTitle"), 1)
        self.page9_preflight_overview = QLabel("等待配置", objectName="page9PreflightOverview")
        self.page9_preflight_overview.hide()
        heading.addWidget(self.page9_preflight_overview, 0)
        layout.addLayout(heading)

        self.page9_preflight_summary = _Page9ElidedLabel(
            "—", object_name="page9PreflightSummaryLine"
        )
        layout.addWidget(self.page9_preflight_summary, 0)
        # Shown only when a row-grain change removed metrics from the selection.
        self.page9_metric_policy_notice = QLabel("", objectName="page9PreflightNotice")
        self.page9_metric_policy_notice.setWordWrap(True)
        self.page9_metric_policy_notice.setStyleSheet(
            f"color: {ANALYSIS_LIGHT_MUTED}; font-size: 11px;"
        )
        self.page9_metric_policy_notice.setVisible(False)
        layout.addWidget(self.page9_metric_policy_notice, 0)
        self.page9_preflight_ready_toggle = QPushButton(
            "0 项已通过 · 展开", objectName="page9PreflightReadyToggle"
        )
        self.page9_preflight_ready_toggle.setCheckable(True)
        self.page9_preflight_ready_toggle.setChecked(False)
        self.page9_preflight_ready_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_preflight_ready_toggle.toggled.connect(self._page9_toggle_ready_checks)
        self.page9_preflight_ready_toggle.setVisible(False)

        self.page9_preflight_items_host = QWidget(objectName="page9PreflightItemsHost")
        items_layout = QVBoxLayout(self.page9_preflight_items_host)
        items_layout.setContentsMargins(0, 0, 0, 0)
        items_layout.setSpacing(3)
        self.page9_preflight_items_layout = items_layout
        self.page9_preflight_items_scroll = QScrollArea(objectName="page9PreflightItemsScroll")
        self.page9_preflight_items_scroll.setWidgetResizable(True)
        self.page9_preflight_items_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page9_preflight_items_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.page9_preflight_items_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.page9_preflight_items_scroll.setWidget(self.page9_preflight_items_host)
        layout.addWidget(self.page9_preflight_items_scroll, 1)

        checks = ("coverage", "design", "aoi", "validation")
        for check_id in checks:
            row = QFrame(objectName="page9PreflightItem")
            row.setProperty("preflightStatus", "info")
            row_layout = QVBoxLayout(row)
            row_layout.setContentsMargins(4, 6, 4, 6)
            row_layout.setSpacing(2)
            title_layout = QHBoxLayout()
            title_layout.setContentsMargins(0, 0, 0, 0)
            title_layout.setSpacing(5)
            status = QLabel("信息", objectName="page9PreflightStatus")
            status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            label = QLabel("—", objectName="page9PreflightLabel")
            label.setMinimumWidth(0)
            summary = _Page9ElidedLabel("—", object_name="page9PreflightSummary")
            summary.setMinimumWidth(0)
            summary.setWordWrap(False)
            action = QPushButton(objectName="page9PreflightAction")
            action.setCursor(Qt.CursorShape.PointingHandCursor)
            action.setVisible(False)
            action.clicked.connect(
                lambda _checked=False, check=check_id: self._page9_preflight_action(check)
            )
            title_layout.addWidget(label, 1)
            title_layout.addWidget(status, 0)
            title_layout.addWidget(action, 0)
            row_layout.addLayout(title_layout)
            row_layout.addWidget(summary, 0)
            self.page9_preflight_items_layout.addWidget(row)
            self._page9_preflight_rows[check_id] = (label, status, summary, action)
        self.page9_preflight_items_layout.addWidget(
            self.page9_preflight_ready_toggle, 0, Qt.AlignmentFlag.AlignLeft
        )
        self.page9_preflight_diagnostics = _Page9DiagnosticsList()
        self.page9_preflight_diagnostics.setObjectName("page9PreflightDiagnostics")
        self.page9_preflight_diagnostics.setAccessibleName("来源检查完整诊断")
        self.page9_preflight_diagnostics.setVisible(False)
        self.page9_preflight_items_layout.addWidget(self.page9_preflight_diagnostics)
        self.page9_preflight_items_stretch = self.page9_preflight_items_layout.addStretch(1)

        if not hasattr(self, "page9_builder_warning_label"):
            self.page9_builder_warning_label = QLabel(objectName="page9BuilderWarning")
            self.page9_builder_warning_label.setWordWrap(True)
            self.page9_builder_warning_label.setVisible(False)
        layout.addWidget(self.page9_builder_warning_label)

        self.page9_preflight_diagnostics_toggle = QPushButton(
            "诊断 ›", objectName="page9PreflightDiagnosticsLink"
        )
        self.page9_preflight_diagnostics_toggle.setParent(card)
        self.page9_preflight_diagnostics_toggle.setCheckable(True)
        self.page9_preflight_diagnostics_toggle.hide()
        self.page9_preflight_diagnostics_toggle.toggled.connect(
            self._page9_toggle_preflight_diagnostics
        )
        return card

    def _page9_toggle_ready_checks(self, expanded: bool) -> None:
        for check_id, row_data in self._page9_preflight_rows.items():
            row = row_data[0].parentWidget()
            if row is not None and row.property("preflightStatus") == "ready":
                row.setVisible(bool(expanded))
        if self._page9_preflight_view_model is not None:
            ready_count = sum(
                check.status == "ready"
                for check in self._page9_preflight_view_model.checks
                if check.check_id not in {"measures", "output"}
            )
            self.page9_preflight_ready_toggle.setText(
                f"{ready_count} 项已通过 · " + ("收起" if expanded else "展开")
            )

    def _page9_toggle_preflight_diagnostics(self, expanded: bool) -> None:
        self.page9_preflight_diagnostics.setVisible(bool(expanded))
        self.page9_preflight_diagnostics_toggle.setText(
            "收起诊断 ‹" if expanded else "诊断 ›"
        )
        validation_row = self._page9_preflight_rows.get("validation")
        if validation_row is not None:
            validation_row[3].setText("收起 ›" if expanded else "诊断 ›")

    def _page9_preflight_action(self, check_id: str) -> None:
        if check_id == "coverage":
            self.page9_scope_details_button.setChecked(True)
            self.page9_preflight_diagnostics_toggle.setChecked(True)
            self.page9_condition_chips_host.setFocus(Qt.FocusReason.OtherFocusReason)
        elif check_id == "validation":
            self.page9_preflight_diagnostics_toggle.setChecked(
                not self.page9_preflight_diagnostics_toggle.isChecked()
            )

    def _refresh_page9_factor_chips(self) -> None:
        while self.page9_condition_chips_layout.count():
            item = self.page9_condition_chips_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        def add_group_row(
            group_name: str,
            labels: tuple[str, ...],
            *,
            muted: bool = False,
        ) -> None:
            row = QWidget(objectName="page9ConditionGroupRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            group_label = QLabel(group_name, objectName="page9ConditionGroupLabel")
            group_label.setFixedWidth(40)
            group_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            row_layout.addWidget(group_label, 0, Qt.AlignmentFlag.AlignTop)
            flow_host = QWidget(objectName="page9ConditionFlowHost")
            flow_host.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )
            flow = _Page9FlowLayout(flow_host, spacing=8)
            for text in labels:
                if muted:
                    item = QLabel(text, objectName="page9Muted")
                    item.setWordWrap(True)
                else:
                    item = QLabel(text, objectName="page9ConditionChip")
                    item.setWordWrap(True)
                    item.setToolTip(text)
                item.setMinimumWidth(0)
                flow.addWidget(item)
            row_layout.addWidget(flow_host, 1)
            self.page9_condition_chips_layout.addWidget(row, 0)

        model = self.source_table.model()
        all_sources = tuple(model.sources())
        selected_sources = tuple(model.selected_sources())
        if selected_sources:
            recording_names = tuple(
                str(
                    getattr(source, "display_label", "")
                    or getattr(source, "participant_id", "")
                    or getattr(source, "recording_id", "")
                    or "Unavailable"
                ).strip()
                for source in selected_sources
            )
            recording_names = tuple(name or "Unavailable" for name in recording_names)
            recording_flow_row = QWidget(objectName="page9ConditionRecordingRow")
            recording_flow_layout = QHBoxLayout(recording_flow_row)
            recording_flow_layout.setContentsMargins(0, 0, 0, 0)
            recording_flow_layout.setSpacing(8)
            recording_group_label = QLabel("记录", objectName="page9ConditionGroupLabel")
            recording_group_label.setFixedWidth(40)
            recording_group_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            recording_flow_layout.addWidget(recording_group_label, 0, Qt.AlignmentFlag.AlignTop)
            recording_flow_host = QWidget(objectName="page9ConditionFlowHost")
            recording_flow_host.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Preferred,
            )
            recording_flow = _Page9FlowLayout(recording_flow_host, spacing=8)
            for source, name in zip(selected_sources, recording_names):
                chip = QLabel(name, objectName="page9ConditionChip")
                chip.setWordWrap(True)
                chip.setMinimumWidth(0)
                chip.setToolTip(
                    f"{name}\nRecording ID：{getattr(source, 'recording_id', '') or 'Unavailable'}"
                )
                recording_flow.addWidget(chip)
            included_total = f"已纳入 {len(selected_sources)}/{len(all_sources)}" if all_sources else "Unavailable"
            included_label = QLabel(included_total, objectName="page9ConditionMeta")
            included_label.setWordWrap(True)
            included_label.setToolTip(included_total)
            recording_flow.addWidget(included_label)
            recording_flow_layout.addWidget(recording_flow_host, 1)
            self.page9_condition_chips_layout.addWidget(recording_flow_row, 0)
        else:
            add_group_row("记录", ("Unavailable",), muted=True)

        factors = self._page9_visible_factor_definitions()
        if factors:
            for factor in factors:
                factor_name = str(getattr(factor, "display_name", "") or "").strip()
                factor_name = factor_name or "Unavailable"
                level_names = tuple(
                    str(getattr(level, "display_name", "") or "").strip() or "Unavailable"
                    for level in tuple(getattr(factor, "levels", ()) or ())
                    if bool(getattr(level, "active", True))
                )
                row = QWidget(objectName="page9ConditionFactorRow")
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(8)
                group_label = QLabel("因子", objectName="page9ConditionGroupLabel")
                group_label.setFixedWidth(40)
                group_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
                row_layout.addWidget(group_label, 0, Qt.AlignmentFlag.AlignTop)
                flow_host = QWidget(objectName="page9ConditionFlowHost")
                flow_host.setSizePolicy(
                    QSizePolicy.Policy.Expanding,
                    QSizePolicy.Policy.Preferred,
                )
                flow = _Page9FlowLayout(flow_host, spacing=8)
                factor_caption = QLabel(f"{factor_name}：", objectName="page9ConditionFactorName")
                factor_caption.setWordWrap(True)
                factor_caption.setMinimumWidth(0)
                factor_caption.setToolTip(factor_name)
                flow.addWidget(factor_caption)
                if level_names:
                    for level_name in level_names:
                        chip = QLabel(level_name, objectName="page9ConditionChip")
                        chip.setWordWrap(True)
                        chip.setMinimumWidth(0)
                        chip.setToolTip(level_name)
                        flow.addWidget(chip)
                else:
                    unavailable = QLabel("Unavailable", objectName="page9Muted")
                    unavailable.setWordWrap(True)
                    flow.addWidget(unavailable)
                row_layout.addWidget(flow_host, 1)
                self.page9_condition_chips_layout.addWidget(row, 0)
        else:
            add_group_row("因子", ("暂无已保存因子",), muted=True)

        aoi_names = self._page9_selected_aoi_names(selected_sources)
        aoi_grain = self._page9_row_identity() == "RECORDING_AOI_FACTOR"
        aoi_row = QWidget(objectName="page9ConditionAoiRow")
        aoi_row_layout = QHBoxLayout(aoi_row)
        aoi_row_layout.setContentsMargins(0, 0, 0, 0)
        aoi_row_layout.setSpacing(8)
        aoi_group_label = QLabel("AOI", objectName="page9ConditionGroupLabel")
        aoi_group_label.setFixedWidth(40)
        aoi_group_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        aoi_row_layout.addWidget(aoi_group_label, 0, Qt.AlignmentFlag.AlignTop)
        aoi_flow_host = QWidget(objectName="page9ConditionFlowHost")
        aoi_flow_host.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        aoi_flow = _Page9FlowLayout(aoi_flow_host, spacing=8)
        if not aoi_grain:
            not_used = QLabel("未用于行粒度", objectName="page9ConditionMeta")
            aoi_flow.addWidget(not_used)
        if aoi_names:
            for name in aoi_names:
                chip = QLabel(name, objectName="page9ConditionChip")
                chip.setWordWrap(True)
                chip.setMinimumWidth(0)
                chip.setToolTip(name)
                aoi_flow.addWidget(chip)
        else:
            aoi_missing_label = QLabel("未找到 AOI 定义", objectName="page9Muted")
            aoi_missing_label.setWordWrap(True)
            aoi_flow.addWidget(aoi_missing_label)
        aoi_row_layout.addWidget(aoi_flow_host, 1)
        self.page9_condition_chips_layout.addWidget(aoi_row, 0)

    def _page9_refresh_column_preview(self) -> None:
        if not hasattr(self, "page9_column_preview"):
            return
        columns = ["记录"]
        if self._page9_row_identity() == "RECORDING_AOI_FACTOR":
            columns.append("AOI")
        columns.extend(
            str(getattr(factor, "display_name", "因子") or "因子")
            for factor in self._page9_visible_factor_definitions()
        )
        columns.extend(
            self._metric_display_name(metric_id)
            for metric_id in self._selected_page9_metric_ids()
        )
        self.page9_column_preview.setColumnCount(len(columns))
        self.page9_column_preview.setHorizontalHeaderLabels(tuple(columns))
        self.page9_column_preview.setToolTip(
            "只展示当前配置对应的列结构；实际行数和数据状态以生成后的预览为准。"
        )

    def _refresh_page9_preflight_presentation(self) -> None:
        """Update Page9-only summaries from existing source and validation state."""

        all_sources = tuple(self.source_table.model().sources())
        selected_sources = tuple(self.source_table.model().selected_sources())
        eligible_count = sum(
            bool(self._page9_source_selection_state(source)[0]) for source in all_sources
        )
        recording_diagnostics = tuple(
            f"{getattr(source, 'display_label', '') or getattr(source, 'recording_id', '记录')}："
            f"{self._page9_source_selection_state(source)[1]}"
            for source in all_sources
            if not self._page9_source_selection_state(source)[0]
        )
        factor_count = len(self._page9_visible_factor_definitions())
        condition_count = self._page9_design_condition_count()
        measure_ids = self._selected_page9_metric_ids() or tuple(
            self.metric_catalog_widget.selected_metric_ids()
        )
        aoi_ready_count = sum(
            bool(getattr(source, "aoi_ready", True))
            and getattr(source, "aoi_mapping", None) is not None
            for source in selected_sources
        )
        validation_sha = str(
            getattr(self._validation, "validated_recipe_sha256", "") or ""
        ).strip()
        validation_current = bool(
            self._validation is not None
            and self._recipe_sha256
            and self._validation_sha256 == self._recipe_sha256
            and validation_sha == self._recipe_sha256
        )
        view_model = build_page9_preflight_view_model(
            source_loading=self._page9_sources_loading,
            recording_total=len(all_sources),
            recording_eligible=eligible_count,
            recording_selected=len(selected_sources),
            recording_diagnostics=recording_diagnostics,
            factor_count=factor_count,
            condition_count=condition_count,
            selected_measure_count=len(measure_ids),
            row_identity=self._page9_row_identity(),
            aoi_source_count=len(selected_sources),
            aoi_ready_count=aoi_ready_count,
            validation=self._validation,
            validation_current=validation_current,
        )
        self._page9_preflight_view_model = view_model
        visible_checks = tuple(
            check
            for check in view_model.checks
            if check.check_id not in {"measures", "output"}
        )
        status_rank = {
            "blocking": 0,
            "unconfigured": 0,
            "warning": 1,
            "info": 2,
            "ready": 3,
        }
        visible_checks = tuple(
            sorted(visible_checks, key=lambda check: status_rank.get(check.status, 2))
        )
        for index, check in enumerate(visible_checks):
            check_id = check.check_id
            label, status, summary, action = self._page9_preflight_rows[check_id]
            label.setText(check.label)
            status.setText(PREFLIGHT_STATUS_LABELS[check.status])
            status.setToolTip(PREFLIGHT_STATUS_LABELS[check.status])
            summary.set_full_text(check.summary)
            status.setProperty("preflightStatus", check.status)
            status.style().unpolish(status)
            status.style().polish(status)
            row = label.parentWidget()
            if row is not None:
                row.setProperty("preflightStatus", check.status)
                row.style().unpolish(row)
                row.style().polish(row)
                self.page9_preflight_items_layout.removeWidget(row)
                self.page9_preflight_items_layout.insertWidget(index, row)
                row.setVisible(
                    check.status != "ready" or self.page9_preflight_ready_toggle.isChecked()
                )
            if check_id == "coverage":
                action.setText("查看 ›")
                action.setVisible(bool(recording_diagnostics))
            elif check_id == "validation":
                action.setText(
                    "收起 ›" if self.page9_preflight_diagnostics_toggle.isChecked() else "诊断 ›"
                )
                action.setVisible(bool(view_model.diagnostics))
            else:
                action.setVisible(False)

        ready_count = sum(check.status == "ready" for check in visible_checks)
        self.page9_preflight_ready_toggle.setVisible(ready_count > 0)
        self.page9_preflight_ready_toggle.setText(
            f"{ready_count} 项已通过 · "
            + ("收起" if self.page9_preflight_ready_toggle.isChecked() else "展开")
        )

        diagnostics = view_model.diagnostics
        self.page9_preflight_diagnostics.clear()
        for diagnostic in diagnostics:
            self.page9_preflight_diagnostics.addItem(diagnostic)
        self.page9_preflight_diagnostics.update_content_height()
        self.page9_preflight_diagnostics_toggle.hide()
        if not diagnostics:
            self.page9_preflight_diagnostics_toggle.setChecked(False)
            self.page9_preflight_diagnostics.setVisible(False)
        elif self.page9_preflight_diagnostics_toggle.isChecked():
            self.page9_preflight_diagnostics.setVisible(True)

        recording_count = len(all_sources)
        source_names = tuple(
            str(
                getattr(source, "display_label", "")
                or getattr(source, "recording_id", "记录")
            ).strip()
            for source in selected_sources
        )
        source_context = "、".join(name for name in source_names if name) or "未选择来源"
        scope_summary = (
            f"Label Epoch · {source_context} · 已选择 {len(selected_sources)}/{recording_count} 条记录 · "
            f"{factor_count} 个因子 · {condition_count} 个条件"
        )
        self.page9_scope_summary_label.set_full_text(scope_summary)
        summary_parts = []
        if view_model.blocking_count > 0:
            summary_parts.append(f"{view_model.blocking_count} 项需处理")
        if view_model.warning_count > 0:
            summary_parts.append(f"{view_model.warning_count} 项提醒")
        self.page9_preflight_summary.set_full_text(
            " · ".join(summary_parts) if summary_parts else "全部检查已通过"
        )
        self._page9_refresh_column_preview()
        self._refresh_page9_factor_chips()
        self._refresh_selection_summary()
        self._refresh_page9_step_progress()
        if self.page9_step_stack.currentIndex() == 1 and not self._page9_preview_pipeline_stage:
            if view_model.blocking_count:
                footer = f"{view_model.blocking_count} 项需处理 · 当前配置尚未就绪"
            elif view_model.warning_count:
                footer = f"{view_model.warning_count} 项提醒 · 可以生成数据预览"
            elif validation_current:
                footer = "来源检查已通过 · 可以生成数据预览"
            else:
                footer = "生成预览时将验证当前配置"
            self.page9_footer_status.setText(footer)

    def _build_page9_step3_page(self) -> QWidget:
        page = QWidget(objectName="page9Step3Page")
        layout = QVBoxLayout(page)
        gutter = ANALYSIS_LIGHT_SHADOW_GUTTER // 2
        layout.setContentsMargins(gutter, gutter, gutter, gutter)
        layout.setSpacing(gutter)

        # 1. Compact Dataset Summary Strip (Section IV)
        strip = QFrame(objectName="page9PreviewReviewStrip")
        strip_layout = QVBoxLayout(strip)
        strip_layout.setContentsMargins(14, 8, 14, 8)
        strip_layout.setSpacing(5)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        caption = QLabel("数据集", objectName="page9ReviewCaption")
        top_row.addWidget(caption, 0)

        self.page9_preview_review_summary = _Page9ElidedLabel(
            "0 条记录 · 0 个条件 · 0 个指标 · 按记录汇总",
            object_name="page9PreviewReviewStripSummary",
        )
        self.page9_preview_review_summary.setMinimumWidth(0)
        top_row.addWidget(self.page9_preview_review_summary, 1)

        self.page9_dataset_info_toggle = QPushButton("查看数据集信息 ›", objectName="page9TextLink")
        self.page9_dataset_info_toggle.setCheckable(True)
        self.page9_dataset_info_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_dataset_info_toggle.setToolTip("展开或收起数据集摘要与配置详情")
        self.page9_dataset_info_toggle.toggled.connect(self._page9_toggle_dataset_info)
        top_row.addWidget(self.page9_dataset_info_toggle, 0)

        self.page9_preview_edit_btn = QPushButton("编辑配置 ›", objectName="page9TextLink")
        self.page9_preview_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_preview_edit_btn.setToolTip("返回条件与指标进行修改")
        self.page9_preview_edit_btn.clicked.connect(lambda: self._apply_page9_step(1))
        top_row.addWidget(self.page9_preview_edit_btn, 0)

        strip_layout.addLayout(top_row)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(12)

        self.page9_preview_status_indicator = QLabel("✓ 当前预览已生成", objectName="page9PreviewReadyBadge")
        self.page9_preview_status_indicator.setStyleSheet(
            f"color: {STATUS_OK}; font-size: 12px; font-weight: 600;"
        )
        status_row.addWidget(self.page9_preview_status_indicator, 0)

        self.page9_preview_na_warning = QLabel("", objectName="page9PreviewNaWarning")
        self.page9_preview_na_warning.setStyleSheet(
            "color: #D97706; font-size: 12px; font-weight: 500;"
        )
        self.page9_preview_na_warning.setVisible(False)
        status_row.addWidget(self.page9_preview_na_warning, 0)

        status_row.addStretch(1)
        strip_layout.addLayout(status_row)

        layout.addWidget(strip, 0)
        self.page9_preview_review_strip = strip

        # 2. Collapsible Dataset Details Drawer (incorporates legacy step 4 cards)
        self.page9_dataset_info_drawer = QFrame(objectName="page9DatasetInfoDrawer")
        self.page9_dataset_info_drawer.setStyleSheet(
            "QFrame#page9DatasetInfoDrawer { background: transparent; border: none; }"
        )
        drawer_layout = QVBoxLayout(self.page9_dataset_info_drawer)
        drawer_layout.setContentsMargins(0, 2, 0, 4)
        drawer_layout.setSpacing(6)
        self.page9_result_card = self._build_page9_result_card()
        drawer_layout.addWidget(self.page9_result_card)
        self.page9_dataset_info_drawer.setVisible(False)
        layout.addWidget(self.page9_dataset_info_drawer, 0)

        # 3. Preview Card (The core of the page, expanding stretch=1)
        self.page9_preview_card = self._build_page9_preview_card()
        layout.addWidget(self.page9_preview_card, 1)

        # 4. Underlying wire export card (instantiates combos, checkboxes, etc.)
        self.page9_export_card = self._build_page9_export_card()
        self.page9_export_card.setVisible(False)
        layout.addWidget(self.page9_export_card)

        # 5. Export Section (Compact visible export UI at the bottom)
        self.page9_export_section = self._build_page9_export_section()
        layout.addWidget(self.page9_export_section, 0)

        # Compatibility placeholders
        self.page9_export_review_strip, self.page9_export_review_summary = (
            self._build_page9_review_strip("page9ExportReviewStrip", edit_step=1)
        )
        self.page9_export_review_strip.setVisible(False)
        layout.addWidget(self.page9_export_review_strip)

        self.page9_descriptive_card = self._build_page9_descriptive_card()
        self.page9_descriptive_card.setVisible(False)
        layout.addWidget(self.page9_descriptive_card)

        self.page9_inferential_card = self._build_page9_inferential_card()
        self.page9_inferential_card.setVisible(False)
        layout.addWidget(self.page9_inferential_card)

        return page

    def _page9_toggle_dataset_info(self, expanded: bool) -> None:
        self.page9_dataset_info_drawer.setVisible(bool(expanded))
        self.page9_dataset_info_toggle.setText(
            "收起数据集信息 ‹" if expanded else "查看数据集信息 ›"
        )

    def _refresh_page9_step3_summary(self) -> None:
        if not hasattr(self, "page9_preview_status_indicator"):
            return
        has_preview = bool(self._dataset_preview is not None)
        has_dataset = bool(self._active_dataset_id())
        if has_preview:
            self.page9_preview_status_indicator.setText("✓ 当前预览已生成")
            self.page9_preview_status_indicator.setStyleSheet(
                f"color: {STATUS_OK}; font-size: 12px; font-weight: 600;"
            )
            self.page9_preview_status_indicator.setVisible(True)
        elif has_dataset:
            self.page9_preview_status_indicator.setText("✓ 数据集已生成")
            self.page9_preview_status_indicator.setStyleSheet(
                f"color: {STATUS_OK}; font-size: 12px; font-weight: 600;"
            )
            self.page9_preview_status_indicator.setVisible(True)
        else:
            self.page9_preview_status_indicator.setText("尚未生成预览")
            self.page9_preview_status_indicator.setStyleSheet(
                f"color: {ANALYSIS_LIGHT_MUTED}; font-size: 12px; font-weight: 500;"
            )
            self.page9_preview_status_indicator.setVisible(True)

        na_suffix = self._page9_status_summary_suffix()
        if na_suffix:
            self.page9_preview_na_warning.setText(f"⚠ {na_suffix.lstrip(' · ')}")
            self.page9_preview_na_warning.setVisible(True)
        else:
            self.page9_preview_na_warning.setVisible(False)

    def _build_page9_export_section(self) -> QFrame:
        section = QFrame(objectName="page9ExportSection")
        install_analysis_light_card_shadow(section)
        layout = QVBoxLayout(section)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(6)

        layout.addWidget(self._page9_section_title("导出 CSV"))

        style_row = QHBoxLayout()
        style_row.setContentsMargins(0, 0, 0, 0)
        style_row.setSpacing(10)
        style_caption = QLabel("导出样式", objectName="page9Muted")
        style_caption.setFixedWidth(56)
        style_row.addWidget(style_caption, 0)

        self.page9_export_style_group = QButtonGroup(self)
        self.page9_export_style_group.setExclusive(True)
        self.page9_export_style_buttons: dict[str, QPushButton] = {}
        for layout_value, layout_name, _description in PAGE9_EXPORT_LAYOUT_CHOICES:
            button = QPushButton(layout_name, objectName="page9SegmentedButton")
            button.setCheckable(True)
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(page9_layout_description(layout_value))
            button.clicked.connect(
                lambda _checked=False, value=layout_value: self._page9_export_style_btn_clicked(value)
            )
            self.page9_export_style_group.addButton(button)
            self.page9_export_style_buttons[layout_value] = button
            style_row.addWidget(button, 0)
        self.page9_export_style_wide_btn = self.page9_export_style_buttons["psychology_wide"]
        self.page9_export_style_standard_btn = self.page9_export_style_buttons["analysis_ready"]
        self.page9_export_style_hint = QLabel("", objectName="page9Muted")
        self.page9_export_style_hint.setWordWrap(True)
        style_row.addWidget(self.page9_export_style_hint, 1)

        # The two-format choice is the visible control of this section; it is
        # not parked in a hidden container.
        layout.addLayout(style_row)

        dir_row = QHBoxLayout()
        dir_row.setContentsMargins(0, 0, 0, 0)
        dir_row.setSpacing(10)
        dir_caption = QLabel("保存位置", objectName="page9Muted")
        dir_caption.setFixedWidth(56)
        dir_row.addWidget(dir_caption, 0)

        self.page9_export_dir_label = _Page9ElidedLabel(
            self._get_page9_default_export_dir() or "默认导出目录",
            object_name="page9ExportDirLabel",
        )
        self.page9_export_dir_label.setMinimumWidth(0)
        dir_row.addWidget(self.page9_export_dir_label, 1)

        self.page9_export_dir_btn = QPushButton("更改...", objectName="page9OutlineButton")
        self.page9_export_dir_btn.setFixedHeight(26)
        self.page9_export_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_export_dir_btn.setToolTip("更改导出保存目录")
        self.page9_export_dir_btn.clicked.connect(self._page9_change_export_dir_clicked)
        dir_row.addWidget(self.page9_export_dir_btn, 0)

        layout.addLayout(dir_row)

        self.page9_export_notice_label = QLabel("", objectName="page9ExportNotice")
        self.page9_export_notice_label.setWordWrap(True)
        self.page9_export_notice_label.setStyleSheet(
            f"color: {ANALYSIS_LIGHT_MUTED}; font-size: 11px;"
        )
        self.page9_export_notice_label.setVisible(False)
        layout.addWidget(self.page9_export_notice_label, 0)

        self._page9_sync_export_style_buttons()
        return section

    def _page9_export_style_btn_clicked(self, layout_value: str) -> None:
        index = self.page9_export_layout_combo.findData(layout_value)
        if index >= 0 and index != self.page9_export_layout_combo.currentIndex():
            self.page9_export_layout_combo.setCurrentIndex(index)

    def _page9_sync_export_style_buttons(self) -> None:
        if not hasattr(self, "page9_export_style_group"):
            return
        current_data = str(self.page9_export_layout_combo.currentData() or PAGE9_DEFAULT_EXPORT_LAYOUT)
        target_btn = self.page9_export_style_buttons.get(current_data)
        if target_btn is not None:
            self.page9_export_style_group.blockSignals(True)
            target_btn.setChecked(True)
            self.page9_export_style_group.blockSignals(False)
        if hasattr(self, "page9_export_style_hint"):
            self.page9_export_style_hint.setText(page9_layout_description(current_data))

    def _get_page9_default_export_dir(self) -> str:
        custom = getattr(self, "_custom_export_dir", None)
        if custom:
            return custom
        provider = getattr(self, "default_export_root_provider", None)
        preferred = str(provider() or "").strip() if provider is not None else ""
        return preferred

    def _page9_change_export_dir_clicked(self) -> None:
        preferred = self._get_page9_default_export_dir()
        chosen = QFileDialog.getExistingDirectory(
            self,
            "选择分析数据集导出目录",
            preferred or None,
        )
        if chosen:
            self._custom_export_dir = chosen
            if hasattr(self, "page9_export_dir_label"):
                self.page9_export_dir_label.set_full_text(chosen)
                self.page9_export_dir_label.setToolTip(chosen)

    def _build_page9_footer(self) -> QFrame:
        """Pinned action bar plus the current step's primary action."""

        footer = QFrame(objectName="page9ActionBar")
        footer.setFrameShape(QFrame.Shape.NoFrame)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(3, 12, 3, 12)
        footer_layout.setSpacing(12)
        self.page9_back_button = QPushButton("上一步", objectName="page9BackButton")
        self.page9_back_button.setMinimumHeight(34)
        self.page9_back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_back_button.clicked.connect(
            lambda: self._apply_page9_step(self.page9_step_stack.currentIndex() - 1)
        )
        self.page9_back_button.setVisible(False)
        footer_layout.addWidget(self.page9_back_button, 0)
        self.page9_footer_status = _Page9FooterStatusLabel(
            "选择要纳入数据集的记录",
            object_name="page9FooterStatus",
        )
        self.page9_footer_status.setWordWrap(False)
        self.page9_footer_status.setMinimumWidth(0)
        self.page9_footer_status.setAccessibleName("当前数据集工作流状态")
        footer_layout.addWidget(self.page9_footer_status, 1)
        self.page9_primary_action_button = QPushButton("下一步：条件与指标", objectName="page9PrimaryButton")
        self.page9_primary_action_button.setMinimumHeight(34)
        self.page9_primary_action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_primary_action_button.setToolTip(
            "自动保存配置、检查已选来源并生成分析数据集预览"
        )
        self.page9_primary_action_button.clicked.connect(self._page9_primary_action_requested)
        footer_layout.addWidget(self.page9_primary_action_button, 0)
        self.page9_action_bar = footer
        return footer

    def _page9_primary_action_requested(self) -> None:
        step = self.page9_step_stack.currentIndex()
        if step == 0:
            self._apply_page9_step(1)
        elif step == 1:
            self._page9_generate_preview_from_current_selection()
        else:
            self._export_requested()

    def _page9_generate_preview_from_current_selection(self) -> None:
        """Save, validate, materialize, then preview using existing UI signals."""

        if self._page9_preview_pipeline_stage:
            return
        self._page9_preview_step_pending = True
        self._set_page9_pipeline_inputs_locked(True)
        dataset_is_current = self._page9_dataset_is_current()
        if dataset_is_current:
            self._page9_preview_pipeline_stage = "previewing"
            self.page9_primary_action_button.setEnabled(False)
            self.page9_builder_readiness_label.setText("正在加载已生成的数据预览…")
            self.page9_last_run_label.setText("正在加载数据预览…")
            self._page9_set_selected_recording_status("正在载入预览")
            self._page9_generate_preview_requested()
            return

        self._page9_preview_pipeline_stage = "saving"
        self.page9_primary_action_button.setEnabled(False)
        self.page9_builder_readiness_label.setText("正在保存配置…")
        self.page9_last_run_label.setText("正在保存配置…")
        self.page9_footer_status.setText("正在保存配置")
        self._page9_set_selected_recording_status("正在保存配置")
        self._save_requested()

    def _page9_continue_preview_pipeline_after_save(self) -> None:
        if self._page9_preview_pipeline_stage != "saving":
            return
        expected_sha = self._page9_pipeline_recipe_sha256
        if expected_sha and self._recipe_sha256 and self._recipe_sha256 != expected_sha:
            # A loaded or auto-restored recipe arrived while this pipeline was
            # saving.  Continuing would validate/preview the wrong identity, so
            # keep waiting for the recipe this request actually asked for.
            return
        self._page9_preview_pipeline_stage = "validating"
        self.page9_builder_readiness_label.setText("正在检查数据来源…")
        self.page9_last_run_label.setText("正在检查来源版本…")
        self.page9_footer_status.setText("正在检查数据来源")
        self._page9_set_selected_recording_status("正在检查来源")
        self._validate_requested()

    def _page9_continue_preview_pipeline_after_validation(self) -> None:
        if self._page9_preview_pipeline_stage != "validating":
            return
        # Never gate business readiness on a widget's enabled state: the
        # pipeline above locks the whole step-2 page, so a descendant button
        # inherits that state and a *successful* validation would be reported
        # as a source failure.  The domain validation result is authoritative.
        if not self._page9_validation_is_current():
            self._page9_fail_preview_pipeline(
                self._page9_validation_failure_text(),
                detail_already_visible=bool(
                    tuple(getattr(self._validation, "findings", ()) or ())
                ),
            )
            return
        self._page9_preview_pipeline_stage = "materializing"
        self.page9_builder_readiness_label.setText("正在生成分析数据集…")
        self.page9_last_run_label.setText("正在生成分析数据集…")
        self.page9_footer_status.setText("正在生成分析数据集")
        self._page9_set_selected_recording_status("正在生成数据集")
        self._create_requested()

    # -- validation presentation and gating ------------------------------

    _PAGE9_VISIBLE_FINDING_LIMIT = 4

    def _page9_validation_is_current(self) -> bool:
        """Whether the stored validation authorizes materialization now.

        Requires a zero-error, materializable validation whose recipe hash still
        matches the current selection, so a stale response for an older recipe
        can never continue the staged pipeline.
        """
        validation = self._validation
        if validation is None:
            return False
        if int(getattr(validation, "error_count", 0) or 0) != 0:
            return False
        can_materialize = getattr(validation, "can_materialize", None)
        if can_materialize is not None and not bool(can_materialize):
            return False
        validated_sha = str(
            getattr(validation, "validated_recipe_sha256", "") or ""
        ).strip()
        if not validated_sha:
            return False
        if self._recipe_sha256 and validated_sha != self._recipe_sha256:
            return False
        return True

    def _page9_dataset_is_current(self) -> bool:
        """Check whether the currently active dataset matches UI selections exactly."""
        if not self._active_dataset_id() or not self._saved or not self._page9_validation_is_current():
            return False
        recipe = getattr(self, "_current_recipe", None)
        if recipe is None:
            return False
        current_metrics = tuple(self._selected_page9_metric_ids())
        if tuple(getattr(recipe, "feature_ids", ()) or ()) != current_metrics:
            return False
        selected_recordings = tuple(
            source.recording_id
            for source in self.source_table.model().selected_sources()
            if self._page9_source_selection_state(source)[0]
        )
        recipe_recordings = tuple(
            getattr(s, "recording_id", "")
            for s in getattr(recipe, "source_snapshots", ()) or ()
            if getattr(s, "recording_id", "")
        )
        if recipe_recordings and set(recipe_recordings) != set(selected_recordings):
            return False
        return True

    def _page9_validation_failure_text(self) -> str:
        validation = self._validation
        if validation is None:
            return "尚未完成来源检查；请先保存配置并重新检查数据来源。"
        errors = [
            finding
            for finding in tuple(getattr(validation, "findings", ()) or ())
            if str(getattr(finding, "severity", "") or "").strip().upper().endswith("ERROR")
        ]
        if errors:
            return (
                f"来源检查未通过（{len(errors)} 项错误）："
                f"{self._page9_finding_text(errors[0])}"
            )
        return "来源检查未通过；请按下方问题清单修正后重试。"

    def _page9_finding_text(self, finding) -> str:
        """One readable line: recording · code: message → fix action."""

        parts: list[str] = []
        recording_id = str(getattr(finding, "recording_id", "") or "").strip()
        if recording_id:
            parts.append(self._page9_recording_display_name(recording_id))
        code = str(getattr(finding, "code", "") or "").strip()
        if code:
            parts.append(code)
        text = " · ".join(parts)
        message = str(getattr(finding, "message", "") or "").strip()
        if message:
            text = f"{text}：{message}" if text else message
        action = str(getattr(finding, "resolution_action", "") or "").strip()
        if action:
            text = f"{text} → {action}" if text else action
        return text

    def _page9_recording_display_name(self, recording_id: str) -> str:
        """Best-effort display label; never invents a different identity."""

        normalized = str(recording_id or "").strip()
        if not normalized:
            return ""
        for source in tuple(getattr(self, "_page9_sources", ()) or ()):
            if str(getattr(source, "recording_id", "") or "").strip() != normalized:
                continue
            label = str(
                getattr(source, "display_label", "")
                or getattr(source, "participant_id", "")
                or ""
            ).strip()
            return label or normalized
        return normalized

    def _render_page9_validation_findings(self, validation) -> None:
        """Repeat actionable findings on the visible step-2 page.

        ``validation_table`` stays authoritative for focused tests and stored
        history, but it lives in the hidden compatibility stack, so the visible
        builder card must carry the errors the operator has to fix.
        """

        label = self.page9_builder_warning_label
        findings = tuple(getattr(validation, "findings", ()) or ())
        errors = [
            finding
            for finding in findings
            if str(getattr(finding, "severity", "") or "").strip().upper().endswith("ERROR")
        ]
        warnings = [
            finding
            for finding in findings
            if str(getattr(finding, "severity", "") or "").strip().upper().endswith("WARNING")
        ]
        if not findings:
            label.setText("")
            label.setVisible(False)
            return
        validated_sha = str(
            getattr(validation, "validated_recipe_sha256", "") or ""
        ).strip()
        is_stale = self._validation_sha256 == "STALE" or bool(
            self._recipe_sha256 and validated_sha != self._recipe_sha256
        )
        heading = (
            "上次来源检查（配置已变化，仅供追溯）"
            if is_stale
            else "来源检查"
        )
        lines = [f"{heading}：{len(errors)} 项错误 · {len(warnings)} 项警告"]
        shown = 0
        for finding in (*errors, *warnings):
            if shown >= self._PAGE9_VISIBLE_FINDING_LIMIT:
                break
            lines.append(self._page9_finding_text(finding))
            shown += 1
        remaining = len(errors) + len(warnings) - shown
        if remaining > 0:
            lines.append(f"其余 {remaining} 项可在完整检查详情中查看")
        label.setText("\n".join(lines))
        label.setVisible(True)

    def _page9_continue_preview_pipeline_after_materialization(self) -> None:
        if self._page9_preview_pipeline_stage != "materializing":
            return
        if not self._active_dataset_id():
            self._page9_fail_preview_pipeline("数据集未能生成；请重试")
            return
        self._page9_preview_pipeline_stage = "previewing"
        self.page9_builder_readiness_label.setText("正在加载数据预览…")
        self.page9_last_run_label.setText("正在加载数据预览…")
        self._page9_set_selected_recording_status("正在载入预览")
        self._page9_generate_preview_requested()

    def _page9_fail_preview_pipeline(
        self, message: str, *, detail_already_visible: bool = False
    ) -> None:
        self._page9_preview_pipeline_stage = ""
        self._page9_preview_step_pending = False
        self._page9_pipeline_recipe_sha256 = ""
        self._set_page9_pipeline_inputs_locked(False)
        self.page9_primary_action_button.setEnabled(True)
        self._page9_set_selected_recording_status(None)
        self.page9_builder_readiness_label.setText(message)
        self.page9_last_run_label.setText(message)
        self.page9_footer_status.setText(message)
        if not detail_already_visible:
            # The readiness label sits in the hidden legacy card; repeat the
            # failure on the visible builder card so it cannot be missed.
            self.page9_builder_warning_label.setText(message)
            self.page9_builder_warning_label.setVisible(True)

    def _set_page9_pipeline_inputs_locked(self, locked: bool) -> None:
        """Prevent source/recipe edits and workflow navigation during generation."""

        self.page9_back_button.setEnabled(not locked)
        if locked:
            if self._page9_pipeline_locked_widgets is not None:
                return
            widgets = [
                self.page9_step_stack.widget(0),
                self.page9_step_stack.widget(1),
                *self.page9_step_buttons,
            ]
            self._page9_pipeline_locked_widgets = tuple(
                (widget, widget.isEnabled()) for widget in widgets
            )
            for widget in widgets:
                widget.setEnabled(False)
            return

        if self._page9_pipeline_locked_widgets is None:
            return
        for widget, was_enabled in self._page9_pipeline_locked_widgets:
            widget.setEnabled(was_enabled)
        self._page9_pipeline_locked_widgets = None

    def _page9_set_selected_recording_status(self, message: str | None) -> None:
        """Show transient recipe/preview progress in each selected source row."""

        self._page9_transient_progress_message = str(message or "").strip()
        table = getattr(self, "page9_inclusion_table", None)
        if table is not None:
            source_by_id = {
                str(getattr(source, "recording_id", "") or ""): source
                for source in tuple(self._page9_sources or ())
            }
            table.blockSignals(True)
            try:
                for row in range(table.rowCount()):
                    recording_item = table.item(row, 0)
                    status_item = table.item(row, 2)
                    if recording_item is None or status_item is None:
                        continue
                    recording_id = str(
                        recording_item.data(Qt.ItemDataRole.UserRole)
                        or recording_item.text()
                        or ""
                    )
                    source = source_by_id.get(recording_id)
                    if source is None:
                        continue
                    selectable, _reason = self._page9_source_selection_state(source)
                    if not selectable:
                        continue
                    selected = recording_item.checkState() == Qt.CheckState.Checked
                    status_item.setText(
                        self._page9_transient_progress_message
                        if self._page9_transient_progress_message and selected
                        else "可纳入"
                    )
            finally:
                table.blockSignals(False)
        self._refresh_selection_summary()

    def _apply_page9_step(self, step: int) -> None:
        """Switch the workflow step and refresh the single primary action."""

        if self._page9_preview_pipeline_stage and step != self.page9_step_stack.currentIndex():
            return
        step = max(0, min(int(step), len(self._PAGE9_STEPS) - 1))
        self.page9_step_stack.setCurrentIndex(step)
        # The conditions/metrics step fills the viewport against its pinned
        # footer. Other steps retain their preferred height so taller content
        # remains reachable through the outer scroll area.
        self.page9_grid_content.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Ignored if step == 1 else QSizePolicy.Policy.Preferred,
        )
        workflow_step = str(step)
        workflow_state_changed = any(
            str(widget.property("workflowStep") or "") != workflow_step
            for widget in (self.page9_step_bar, self.page9_action_bar)
        )
        if workflow_state_changed:
            for scoped_widget in (self.page9_step_bar, self.page9_action_bar):
                scoped_widget.setProperty("workflowStep", workflow_step)
        footer_layout = self.page9_action_bar.layout()
        footer_margins = (3, 12, 3, 12) if step == 1 else (3, 2, 3, 0)
        footer_layout.setContentsMargins(*footer_margins)
        self.page9_step_summary_row.hide()
        for index, button in enumerate(self.page9_step_buttons):
            button.setChecked(index == step)
            number, label = self._PAGE9_STEPS[index]
            state = "completed" if index < step else "current" if index == step else "pending"
            button.setProperty("stepState", state)
            button.setText(f"{number}  {label}")
            button.update()
        self.page9_content_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if step == 1
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self._schedule_page9_workflow_surface_inset_sync()
        self.page9_back_button.setVisible(step > 0)
        self.page9_back_button.setEnabled(not bool(self._page9_preview_pipeline_stage))
        self.page9_back_button.setText(
            "‹ 返回记录与数据源" if step == 1 else "‹ 返回条件与指标" if step == 2 else "上一步"
        )
        labels = (
            "下一步：条件与指标",
            "生成数据预览",
            "导出 CSV",
        )
        self.page9_primary_action_button.setText(labels[step])
        hints = (
            "选择需要纳入数据集的记录；每条来源状态均有说明",
            "核对数据集结构与生成前检查；生成时会保存并验证配置",
            "检查生成的数据，并选择 CSV 导出方式",
        )
        footer_text = hints[step]
        if step == 2:
            na_suffix = self._page9_status_summary_suffix()
            if na_suffix:
                footer_text = f"{footer_text}{na_suffix}"
            if hasattr(self, "page9_dictionary_table"):
                self._refresh_page9_dictionary_drawer()
            self.page9_primary_action_button.setEnabled(
                bool(self._active_dataset_id()) and not bool(getattr(self, "_page9_export_in_progress", False))
            )
            self._refresh_page9_step3_summary()
        self.page9_footer_status.setText(footer_text)
        if workflow_state_changed:
            for scoped_widget in (self.page9_step_bar, self.page9_action_bar):
                for affected_widget in (
                    scoped_widget,
                    *scoped_widget.findChildren(QWidget),
                ):
                    affected_widget.style().unpolish(affected_widget)
                    affected_widget.style().polish(affected_widget)
                    affected_widget.update()
                    affected_widget.updateGeometry()
        self._refresh_selection_summary()
        self._refresh_page9_step_progress()
        self._refresh_page9_step_accessibility()
        if step == 1 and hasattr(self, "page9_preflight_card"):
            self._refresh_page9_preflight_presentation()

    def _refresh_selection_summary(self) -> None:
        """One-line workflow summary, e.g. '2 条记录 · 4 个条件 · 5 个指标'."""

        selected = 0
        try:
            selected = len(self.source_table.model().selected_sources())
        except AttributeError:
            selected = 0
        # Every active Factor-Level pair is an independent analysis condition.
        # A defined design stays visible even before any intervals are saved.
        condition_count = self._page9_design_condition_count()
        metric_count = len(self._selected_page9_metric_ids() or self.metric_catalog_widget.selected_metric_ids())
        parts = (
            f"{selected} 条记录",
            f"{condition_count} 个条件",
            f"{metric_count} 个指标",
            "按记录汇总",
        )
        summary = " · ".join(parts)
        for attr_name in ("page9_preview_review_summary", "page9_export_review_summary"):
            label = getattr(self, attr_name, None)
            if label is not None:
                label.set_full_text(summary)
        progress_message = self._page9_transient_progress_message
        if progress_message:
            selected_sources = tuple(self.source_table.model().selected_sources())
            if len(selected_sources) == 1:
                recording_label = str(
                    getattr(selected_sources[0], "display_label", "")
                    or getattr(selected_sources[0], "recording_id", "recording")
                )
            else:
                recording_label = f"{len(selected_sources)} 条记录"
            self.page9_workflow_summary.set_full_text(
                f"{recording_label} · {progress_message}"
            )
            self.page9_workflow_summary.setToolTip(
                f"数据集规格：{recording_label} · {progress_message} · {selected} 条记录 · "
                f"{condition_count} 个条件 · {metric_count} 个指标 · 按记录汇总"
            )
            self._refresh_page9_step_accessibility()
            return
        self.page9_workflow_summary.set_full_text(summary)
        self.page9_workflow_summary.setToolTip(f"数据集规格：{summary}")
        self._refresh_page9_step_accessibility()

    def _refresh_page9_step_status_lines(self) -> None:
        """Muted per-step status line shown under each step label."""

        buttons = getattr(self, "page9_step_buttons", ())
        if not buttons or not hasattr(self, "page9_step_stack"):
            return
        try:
            selected_count = len(self.source_table.model().selected_sources())
            total_count = len(getattr(self, "_page9_sources", ()) or ())
            metric_count = len(self._selected_page9_metric_ids())
            condition_count = self._page9_design_condition_count()
            has_dataset = bool(self._active_dataset_id())
        except (AttributeError, TypeError):
            return
        has_preview = getattr(self, "_dataset_preview", None) is not None
        texts = (
            f"已纳入 {selected_count}/{total_count} 条记录",
            f"{metric_count} 个指标 · {condition_count} 个条件",
            "已生成预览 · 可导出" if has_preview and has_dataset
            else "可导出" if has_dataset
            else "未生成预览",
        )
        for button, text in zip(buttons, texts):
            if hasattr(button, "set_status_text"):
                button.set_status_text(text)

    def _refresh_page9_step_progress(self) -> None:
        self._refresh_page9_step_status_lines()
        step = self.page9_step_stack.currentIndex()
        if step == 1:
            completed = int(bool(self.source_table.model().selected_sources())) + int(
                bool(self._selected_page9_metric_ids())
            )
            self.page9_step_progress.setText(f"{completed}/2 项必填已完成")
            self.page9_step_progress.setToolTip(
                "必填项：至少纳入一条可用记录，并选择至少一项指标。"
            )
        elif step == 0:
            selected_count = len(self.source_table.model().selected_sources())
            self.page9_step_progress.setText(
                f"已纳入 {selected_count} 条记录" if selected_count else "请选择记录"
            )
            self.page9_step_progress.setToolTip("仅可纳入来源符合当前统计要求的记录。")
        else:
            self.page9_step_progress.setText(
                "数据集已生成 · 可直接导出" if self._active_dataset_id() else "等待生成数据集"
            )
            self.page9_step_progress.setToolTip("")
        self._refresh_page9_step_accessibility()

    def _refresh_page9_step_accessibility(self) -> None:
        """Keep step status and summary details available to assistive tech."""

        buttons = getattr(self, "page9_step_buttons", ())
        if not buttons:
            return
        self._refresh_page9_step_status_lines()
        progress = getattr(self, "page9_step_progress", None)
        summary = getattr(self, "page9_workflow_summary", None)
        progress_text = progress.text().strip() if progress is not None else ""
        progress_detail = progress.toolTip().strip() if progress is not None else ""
        summary_detail = summary.toolTip().strip() if summary is not None else ""
        details = "。".join(
            part
            for part in (
                f"当前进度：{progress_text}" if progress_text else "",
                progress_detail,
                summary_detail,
            )
            if part
        )
        current_step = (
            self.page9_step_stack.currentIndex()
            if hasattr(self, "page9_step_stack")
            else 0
        )
        for index, button in enumerate(buttons):
            number, label = self._PAGE9_STEPS[index]
            state = "已完成" if index < current_step else "当前步骤" if index == current_step else "尚未开始"
            button.setAccessibleName(f"第 {number} 步：{label}（{state}）")
            button.setAccessibleDescription(details)
            button.setToolTip(
                f"前往第 {number} 步：{label}。{details}"
                if details
                else f"前往第 {number} 步：{label}"
            )

    def _page9_design_condition_count(self) -> int:
        """Number of active Factor-Level pairs (0 when the design is empty).

        The count is the sum of active levels across active factors, not a
        Cartesian product across factors.
        """

        catalogs = self._page9_epoch_v2_designs()
        for catalog in catalogs:
            factors = tuple(
                factor
                for factor in tuple(getattr(catalog, "factors", ()) or ())
                if bool(getattr(factor, "active", True))
            )
            if not factors:
                continue
            pair_count = 0
            for factor in factors:
                levels = tuple(
                    level
                    for level in tuple(getattr(factor, "levels", ()) or ())
                    if bool(getattr(level, "active", True))
                )
                pair_count += len(levels)
            return pair_count
        return sum(
            len(tuple(getattr(condition, "assignments", ()) or ())) == 1
            for condition in self._page9_epoch_v2_conditions()
        )

    def _page9_epoch_v2_designs(self) -> tuple:
        """Return every catalog that carries a usable design, even without sections.

        The design is a project-level identity: a recording may legitimately
        have no finalized section revision yet, and that state must stay visible
        instead of making the whole design vanish from Page9.
        """

        return tuple(
            catalog
            for source in self._page9_sources
            for catalog in (getattr(source, "epoch_v2", None),)
            if catalog is not None
            and (
                getattr(catalog, "revision_id", "")
                or getattr(catalog, "design_revision_id", "")
                or tuple(getattr(catalog, "factors", ()) or ())
            )
        )

    def _page9_epoch_v2_catalogs(self) -> tuple:
        """Return every source's persisted V2 catalog, preserving recording scope."""

        return tuple(
            catalog
            for source in self._page9_sources
            for catalog in (getattr(source, "epoch_v2", None),)
            if catalog is not None and getattr(catalog, "revision_id", "")
        )

    def _page9_epoch_v2_catalog(self):
        """Compatibility accessor for the first available V2 catalog."""

        catalogs = self._page9_epoch_v2_catalogs()
        return catalogs[0] if catalogs else None

    def _page9_v2_condition_signature(self, condition, catalog) -> tuple[tuple[str, str], ...]:
        """Return stable identity, retaining historical composite assignments.

        Display names are presentation only: two factors may contain levels
        with the same name. Keying matrix rows by names merged distinct
        conditions, so signatures retain factor and level IDs.
        """

        factors = tuple(getattr(catalog, "factors", ()) or ())
        factor_order = {
            str(getattr(factor, "factor_id", "") or ""): index
            for index, factor in enumerate(factors)
        }
        level_order = {
            (
                str(getattr(factor, "factor_id", "") or ""),
                str(getattr(level, "level_id", "") or ""),
            ): int(getattr(level, "order", 0) or 0)
            for factor in factors
            for level in tuple(getattr(factor, "levels", ()) or ())
        }
        assignments = tuple(
            (str(factor_id), str(level_id))
            for factor_id, level_id in tuple(
                getattr(condition, "assignments", ()) or ()
            )
        )
        design_revision_id = str(
            getattr(catalog, "design_revision_id", "") or ""
        )
        if not assignments:
            condition_id = str(
                getattr(condition, "condition_id", "")
                or getattr(condition, "display_name", "")
                or "未命名条件"
            )
            return (("__v2_condition__", f"{design_revision_id}::{condition_id}"),)
        ordered = tuple(
            sorted(
                assignments,
                key=lambda pair: (
                    factor_order.get(pair[0], len(factor_order)),
                    level_order.get(pair, 0),
                    pair[0],
                    pair[1],
                ),
            )
        )
        return (("__v2__", design_revision_id), *ordered)

    @staticmethod
    def _page9_v2_condition_label(condition, catalog) -> str:
        """Format one active pair; mark historical non-pair conditions for review."""

        factors = tuple(getattr(catalog, "factors", ()) or ())
        factor_by_id = {
            str(getattr(factor, "factor_id", "") or ""): factor
            for factor in factors
        }
        factor_order = {
            str(getattr(factor, "factor_id", "") or ""): index
            for index, factor in enumerate(factors)
        }
        level_order = {
            (
                str(getattr(factor, "factor_id", "") or ""),
                str(getattr(level, "level_id", "") or ""),
            ): int(getattr(level, "order", 0) or 0)
            for factor in factors
            for level in tuple(getattr(factor, "levels", ()) or ())
        }
        assignments = tuple(
            (str(factor_id), str(level_id))
            for factor_id, level_id in tuple(
                getattr(condition, "assignments", ()) or ()
            )
        )
        if len(assignments) != 1:
            original_label = str(
                getattr(condition, "display_name", "")
                or getattr(condition, "condition_id", "")
                or "未命名条件"
            )
            return f"需重选 · {original_label}"
        assignments = tuple(
            sorted(
                assignments,
                key=lambda pair: (
                    factor_order.get(pair[0], len(factor_order)),
                    level_order.get(pair, 0),
                    pair[0],
                    pair[1],
                ),
            )
        )
        labels = []
        for factor_id, level_id in assignments:
            factor = factor_by_id.get(factor_id)
            factor_name = str(
                getattr(factor, "display_name", "") or factor_id
            )
            level = next(
                (
                    item
                    for item in tuple(getattr(factor, "levels", ()) or ())
                    if str(getattr(item, "level_id", "") or "") == level_id
                ),
                None,
            )
            level_name = str(
                getattr(level, "display_name", "") or level_id
            )
            labels.append(f"{factor_name} = {level_name}")
        return "  ×  ".join(labels)

    def _page9_epoch_v2_conditions(self) -> tuple:
        unique: dict[tuple[tuple[str, str], ...], object] = {}
        for catalog in self._page9_epoch_v2_catalogs():
            for condition in tuple(getattr(catalog, "conditions", ()) or ()):
                signature = self._page9_v2_condition_signature(condition, catalog)
                unique.setdefault(signature, condition)
        return tuple(unique.values())

    def _refresh_page9_v2_catalog(self) -> None:
        """Summarize all recording-scoped V2 catalogs without hiding coverage."""

        block = getattr(self, "page9_v2_catalog_block", None)
        if block is None:
            return
        # A design is project-level identity: showing it before any recording
        # has a finalized section revision is exactly how "已定义但未标注"
        # stays visible instead of looking like "no Epoch design at all".
        catalogs = self._page9_epoch_v2_designs()
        if not catalogs:
            block.setVisible(False)
            return
        block.setVisible(True)
        finalized = sum(bool(getattr(catalog, "finalized", False)) for catalog in catalogs)
        section_count = sum(
            len(tuple(getattr(catalog, "sections", ()) or ()))
            for catalog in catalogs
        )
        condition_count = len(self._page9_epoch_v2_conditions())
        revisions = tuple(
            dict.fromkeys(
                str(getattr(catalog, "revision_id", "") or "")
                for catalog in catalogs
                if str(getattr(catalog, "revision_id", "") or "")
            )
        )
        revision_text = (
            self._page9_compact_identifier(revisions[0])
            if len(revisions) == 1
            else f"{len(revisions)} 个版本"
        )
        if not revisions:
            revision_text = "尚无已确认区间"
        state_text = (
            "已确认"
            if finalized == len(catalogs)
            else f"{finalized}/{len(catalogs)} 条 recording 已确认"
        )
        self.page9_v2_status_label.setText(
            f"Epoch V2 · {state_text} · {condition_count} 个条件 · {section_count} 段区间 · {revision_text}"
        )
        self.page9_v2_status_label.setToolTip(
            "目录会合并所有 recording 的条件与区间；具体覆盖见下方矩阵。"
        )
        self.page9_v2_factors_label.setText("因子结构见上方 Factor → Levels 目录")
        self.page9_v2_conditions_label.setText("条件覆盖见下方条件 × Recording 矩阵")

    @staticmethod
    def _page9_section_title(title: str) -> QWidget:
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(QLabel(title, objectName="page9SectionTitle"))
        layout.addStretch(1)
        return wrapper

    @staticmethod
    def _style_page9_table_header(header) -> None:
        """Keep Page9 table header styling in the scoped application QSS."""
        header.setAutoFillBackground(False)

    def _build_page9_inclusion_card(self) -> QFrame:
        card = QFrame(objectName="page9InclusionCard")
        install_analysis_light_card_shadow(card)
        # The four-step workflow gives this card the whole step area, so the
        # old fixed-height patch is replaced by a reachable minimum.
        card.setMinimumHeight(360)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(21, 12, 21, 10)
        layout.setSpacing(13)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self._page9_section_title("记录与数据源"))
        self.page9_participant_combo = QComboBox()
        self.page9_participant_combo.setObjectName("page9ParticipantCombo")
        self.page9_participant_combo.setMinimumWidth(150)
        self.page9_participant_combo.setPlaceholderText("选择被试")
        self.page9_participant_combo.currentIndexChanged.connect(self._page9_participant_changed)
        # The recording inclusion table is the single source of scope
        # selection on Page9.  Keep this legacy combo populated for old
        # callers/tests, but remove the redundant visible participant picker.
        self.page9_participant_combo.setVisible(False)
        header.addWidget(self.page9_participant_combo)
        self.page9_inclusion_count = QLabel("0 / 0 已纳入", objectName="page9AccentText")
        header.addWidget(self.page9_inclusion_count)
        self.page9_select_all_button = QPushButton("全选", objectName="page9CompactButton")
        self.page9_select_all_button.clicked.connect(self._page9_select_all)
        header.addWidget(self.page9_select_all_button)
        self.page9_filter_button = QPushButton("筛选⌄", objectName="page9CompactButton")
        self.page9_filter_button.setToolTip("切换显示全部 recording 或仅显示可纳入 recording")
        self.page9_filter_button.clicked.connect(self._page9_toggle_filter)
        header.addWidget(self.page9_filter_button)
        # One toolbar row: title, count, select-all, filter, search, refresh and
        # list collapse.  The scope summary label is kept for tests/tooltips but
        # hidden, since the footer under the table already shows the same counts.
        layout.addLayout(header)
        self.page9_inclusion_search = QLineEdit(placeholderText="搜索被试 / 记录")
        self.page9_inclusion_search.setObjectName("page9SearchField")
        self.page9_inclusion_search.setMinimumWidth(140)
        self.page9_inclusion_search.textChanged.connect(self._page9_filter_rows)
        header.addWidget(self.page9_inclusion_search, 1)
        scope_summary = header
        self.page9_scope_summary = QLabel(
            "打开项目后将读取 recording 来源状态",
            objectName="page9ScopeSummary",
        )
        self.page9_scope_summary.setWordWrap(False)
        self.page9_scope_summary.setVisible(False)
        scope_summary.addWidget(self.page9_scope_summary)
        # Kept as an empty compatibility map for old callers that only
        # queried the removed Subjects/Sessions/Gaze/Epoch/AOI cards.
        self._page9_scope_metric_values: dict[str, QLabel] = {}
        self.page9_source_refresh_button = QPushButton(
            "刷新", objectName="page9SourceRefreshButton"
        )
        # Compatibility alias retained for existing retry wiring/callers.
        self.page9_source_retry_button = self.page9_source_refresh_button
        self.page9_source_refresh_button.setAccessibleName("刷新项目 recording 统计来源")
        self.page9_source_refresh_button.setFixedWidth(78)
        self.page9_source_refresh_button.setToolTip("重新读取项目 recording 的统计来源")
        self.page9_source_refresh_button.clicked.connect(
            self.recording_sources_retry_requested.emit
        )
        scope_summary.addWidget(self.page9_source_refresh_button)
        self.page9_scope_toggle_button = QPushButton("收起列表", objectName="page9CompactButton")
        self.page9_scope_toggle_button.setFixedWidth(68)
        self.page9_scope_toggle_button.setToolTip("保留当前纳入选择，仅收起或展开 recording 列表")
        self.page9_scope_toggle_button.clicked.connect(self._page9_toggle_scope)
        scope_summary.addWidget(self.page9_scope_toggle_button)
        self.page9_inclusion_table = QTableWidget(0, 7)
        self.page9_inclusion_table.setObjectName("page9InclusionTable")
        self.page9_inclusion_table.setHorizontalHeaderLabels(("☑ 记录", "分析源", "纳入状态", "眼动", "Epoch", "说明", ""))
        self.page9_inclusion_table.setMinimumHeight(56)
        self.page9_inclusion_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self.page9_inclusion_table.verticalHeader().setVisible(False)
        self.page9_inclusion_table.horizontalHeader().setObjectName("page9TableHeader")
        self.page9_inclusion_table.horizontalHeader().setFixedHeight(25)
        self._style_page9_table_header(self.page9_inclusion_table.horizontalHeader())
        self.page9_inclusion_table.verticalHeader().setDefaultSectionSize(30)
        self.page9_inclusion_table.setCornerButtonEnabled(False)
        self.page9_inclusion_table.setItemDelegateForColumn(0, _Page9InclusionDelegate(self.page9_inclusion_table))
        # The record name takes the remaining width (Stretch) so the trailing
        # id stays visible with middle elision; the 说明 column is kept narrow.
        # The empty trailing column is hidden instead of absorbing the width.
        inclusion_header = self.page9_inclusion_table.horizontalHeader()
        inclusion_header.setStretchLastSection(False)
        inclusion_header.setMinimumSectionSize(60)
        for column, width in enumerate((0, 190, 118, 82, 82, 200)):
            if column == 0:
                inclusion_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            else:
                inclusion_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
                self.page9_inclusion_table.setColumnWidth(column, width)
        self.page9_inclusion_table.hideColumn(6)
        self.page9_inclusion_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.page9_inclusion_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.page9_inclusion_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.page9_inclusion_table.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_inclusion_table.itemChanged.connect(self._page9_inclusion_changed)
        layout.addSpacing(3)
        # The table takes the card's remaining height, so the footer sits at the
        # bottom of the step area instead of leaving an empty band below.
        layout.addWidget(self.page9_inclusion_table, 1)
        pager = QHBoxLayout()
        pager.addStretch(1)
        self.page9_pager_label = QLabel("—", objectName="page9Pager")
        pager.addWidget(self.page9_pager_label)
        layout.addLayout(pager)
        return card

    def _build_page9_factors_card(self) -> QFrame:
        """Read-only Label Epoch scope with its existing detail tables collapsed."""
        card = QFrame(objectName="page9FactorsCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(7)
        layout.addWidget(self._page9_section_title("条件列"))
        self.page9_factor_title = QLabel("暂无已定义因子", objectName="page9InnerTitle")
        self.page9_factor_title.setVisible(False)
        self.page9_scope_summary_label = _Page9ElidedLabel(
            "等待 Label Epoch 实验设计", object_name="page9ScopeSummary"
        )
        self.page9_scope_summary_label.setWordWrap(False)
        self.page9_scope_summary_label.setMinimumWidth(0)
        self.page9_condition_chips_host = QWidget(objectName="page9ConditionChips")
        self.page9_condition_chips_layout = QVBoxLayout(self.page9_condition_chips_host)
        self.page9_condition_chips_layout.setContentsMargins(0, 0, 0, 0)
        self.page9_condition_chips_layout.setSpacing(6)
        condition_row = QHBoxLayout()
        condition_row.setContentsMargins(0, 0, 0, 0)
        condition_row.setSpacing(8)
        condition_row.addWidget(self.page9_condition_chips_host, 1)
        self.page9_scope_details_button = QPushButton("全部水平 ›", objectName="page9TextLink")
        self.page9_scope_details_button.setCheckable(True)
        self.page9_scope_details_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_scope_details_button.toggled.connect(self._page9_toggle_scope_details)
        condition_row.addWidget(self.page9_scope_details_button, 0)
        layout.addLayout(condition_row)

        self.page9_factor_source_label = QLabel(
            "来源：Label Epoch 已保存的项目实验设计 · 仅查看",
            objectName="page9ReadOnlyHint",
        )
        self.page9_factor_source_label.hide()
        self.page9_view_epoch_button = QPushButton("查看 Epoch 标注 ›", objectName="page9LinkButton")
        self.page9_view_epoch_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_view_epoch_button.setToolTip("前往 Analysis › Epoch 标注查看或编辑实验设计与区间")
        self.page9_view_epoch_button.clicked.connect(self.epoch_navigation_requested.emit)
        self.page9_view_epoch_button.hide()
        self.page9_factor_structure_badge = QLabel(
            "—", card, objectName="page9FactorStructureBadge"
        )
        self.page9_factor_structure_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page9_factor_structure_badge.setFixedSize(112, 22)
        self.page9_factor_structure_badge.hide()
        self.page9_scope_coverage_label = QLabel("", objectName="page9ScopeCoverage")
        self.page9_scope_coverage_label.hide()

        self.page9_scope_details_host = QWidget(objectName="page9ScopeDetails")
        details_layout = QVBoxLayout(self.page9_scope_details_host)
        details_layout.setContentsMargins(0, 6, 0, 0)
        details_layout.setSpacing(7)
        # Keep the V2 status label as a compact provenance line.  Factor and
        # condition data are rendered below in the unified project-wide
        # design catalog and condition-by-recording coverage matrix.
        v2_block = QWidget(objectName="page9V2CatalogBlock")
        v2_layout = QVBoxLayout(v2_block)
        v2_layout.setContentsMargins(0, 0, 0, 0)
        v2_layout.setSpacing(2)
        self.page9_v2_status_label = QLabel("—", objectName="page9V2Status")
        self.page9_v2_status_label.setWordWrap(False)
        v2_layout.addWidget(self.page9_v2_status_label)
        self.page9_v2_factors_label = QLabel("—", objectName="page9V2Factors")
        self.page9_v2_factors_label.setWordWrap(True)
        self.page9_v2_factors_label.setVisible(False)
        v2_layout.addWidget(self.page9_v2_factors_label)
        self.page9_v2_conditions_label = QLabel("—", objectName="page9V2Conditions")
        self.page9_v2_conditions_label.setWordWrap(True)
        self.page9_v2_conditions_label.setVisible(False)
        v2_layout.addWidget(self.page9_v2_conditions_label)
        self.page9_v2_catalog_block = v2_block
        v2_block.setVisible(False)
        details_layout.addWidget(v2_block)

        design_heading = QHBoxLayout()
        design_heading.setContentsMargins(0, 2, 0, 0)
        design_heading.setSpacing(8)
        design_heading.addWidget(QLabel("因子与水平", objectName="page9MatrixHeading"))
        self.page9_design_factor_count = QLabel("0 个因子", objectName="page9Muted")
        design_heading.addWidget(self.page9_design_factor_count)
        design_heading.addStretch(1)
        details_layout.addLayout(design_heading)

        self.page9_design_factor_table = QTableWidget(0, 2)
        self.page9_design_factor_table.setObjectName("page9DesignFactorTable")
        self.page9_design_factor_table.setHorizontalHeaderLabels(("因子", "水平"))
        self.page9_design_factor_table.verticalHeader().setVisible(False)
        self.page9_design_factor_table.horizontalHeader().setObjectName("page9TableHeader")
        self.page9_design_factor_table.horizontalHeader().setFixedHeight(25)
        self._style_page9_table_header(self.page9_design_factor_table.horizontalHeader())
        self.page9_design_factor_table.horizontalHeader().setStretchLastSection(True)
        self.page9_design_factor_table.verticalHeader().setDefaultSectionSize(28)
        self.page9_design_factor_table.setColumnWidth(0, 116)
        self.page9_design_factor_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.page9_design_factor_table.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self.page9_design_factor_table.setWordWrap(True)
        self.page9_design_factor_table.setMinimumHeight(54)
        self.page9_design_factor_table.setMaximumHeight(112)
        self.page9_design_factor_empty = QLabel(
            "尚无已保存因子与水平；请在 Label Epoch 中定义实验设计。",
            objectName="page9TableEmptyState",
        )
        self.page9_design_factor_empty.setWordWrap(True)
        self.page9_design_factor_empty.setVisible(False)
        details_layout.addWidget(self.page9_design_factor_table)
        details_layout.addWidget(self.page9_design_factor_empty)

        coverage_heading = QHBoxLayout()
        coverage_heading.setContentsMargins(0, 3, 0, 0)
        coverage_heading.setSpacing(8)
        coverage_heading.addWidget(
            QLabel("条件与记录覆盖 · 已标注区间", objectName="page9MatrixHeading")
        )
        self.page9_condition_count = QLabel("0 个条件", objectName="page9Muted")
        coverage_heading.addWidget(self.page9_condition_count)
        coverage_heading.addStretch(1)
        details_layout.addLayout(coverage_heading)

        self.page9_condition_matrix = QTableWidget(0, 1)
        self.page9_condition_matrix.setObjectName("page9ConditionCoverageTable")
        self.page9_condition_matrix.setHorizontalHeaderLabels(("实验条件",))
        self.page9_condition_matrix.verticalHeader().setVisible(False)
        self.page9_condition_matrix.horizontalHeader().setObjectName("page9TableHeader")
        self.page9_condition_matrix.horizontalHeader().setFixedHeight(25)
        self._style_page9_table_header(self.page9_condition_matrix.horizontalHeader())
        self.page9_condition_matrix.horizontalHeader().setStretchLastSection(False)
        self.page9_condition_matrix.verticalHeader().setDefaultSectionSize(30)
        self.page9_condition_matrix.setColumnWidth(0, 204)
        self.page9_condition_matrix.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.page9_condition_matrix.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        self.page9_condition_matrix.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_condition_matrix.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_condition_matrix.setMinimumHeight(80)
        self.page9_condition_matrix.setMaximumHeight(170)
        self.page9_condition_matrix.cellClicked.connect(
            self._page9_condition_matrix_cell_clicked
        )
        self.page9_condition_empty = QLabel(
            "尚无已保存的实验条件或 Epoch 区间。",
            objectName="page9TableEmptyState",
        )
        self.page9_condition_empty.setWordWrap(True)
        self.page9_condition_empty.setVisible(False)
        details_layout.addWidget(self.page9_condition_matrix)
        details_layout.addWidget(self.page9_condition_empty)

        # Retain the legacy grid objects for compatibility with older callers;
        # the visible Page9 surface now uses the hierarchy and coverage tables.
        self.page9_factor_legacy_grid_host = QWidget()
        self.page9_factor_grid = QGridLayout()
        self.page9_factor_grid.setVerticalSpacing(4)
        grid = self.page9_factor_grid
        grid.setColumnMinimumWidth(0, 158)
        grid.setColumnMinimumWidth(1, 216)
        grid.addWidget(QLabel("水平 (Level)", objectName="page9Muted"), 0, 0)
        grid.addWidget(QLabel("分配的 Epoch", objectName="page9Muted"), 0, 1, 1, 2)
        for row in range(1, 4):
            level_label = QLabel("—", objectName="page9BodyText")
            level_label.setWordWrap(True)
            epoch_label = QLabel("—", objectName="page9Chip")
            epoch_label.setWordWrap(True)
            epoch_label.setFixedWidth(216)
            grid.addWidget(level_label, row, 0)
            grid.addWidget(epoch_label, row, 1)
            self._page9_factor_rows.append((level_label, epoch_label))
        self.page9_factor_legacy_grid_host.setLayout(grid)
        self.page9_factor_legacy_grid_host.setVisible(False)
        details_layout.addWidget(self.page9_factor_legacy_grid_host)
        buttons = QHBoxLayout()
        self.page9_add_level_button = QPushButton("＋ Add Level", objectName="page9OutlineButton")
        self.page9_add_level_button.setEnabled(False)
        self.page9_add_level_button.setToolTip("因子与水平由 Epoch 页面提供，只读")
        self.page9_add_level_button.setVisible(False)
        buttons.addWidget(self.page9_add_level_button)
        self.page9_add_factor_button = QPushButton("＋ Add Factor", objectName="page9OutlineButton")
        self.page9_add_factor_button.setEnabled(False)
        self.page9_add_factor_button.setToolTip("因子与水平由 Epoch 页面提供，只读")
        self.page9_add_factor_button.setVisible(False)
        buttons.addWidget(self.page9_add_factor_button)
        buttons.addStretch(1)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(0)
        details_layout.addLayout(buttons)
        self.page9_scope_details_host.setVisible(False)
        layout.addWidget(self.page9_scope_details_host)
        return card

    def _page9_toggle_scope_details(self, expanded: bool) -> None:
        self.page9_scope_details_host.setVisible(bool(expanded))
        self.page9_scope_details_button.setText("收起水平 ‹" if expanded else "全部水平 ›")

    def _build_page9_variables_card(self) -> QFrame:
        card = QFrame(objectName="page9VariablesCard")
        install_analysis_light_card_shadow(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("指标库 *", objectName="page9SectionTitle"), 1)
        self.page9_metric_count_badge = QLabel("0 已选", objectName="page9AccentPill")
        self.page9_metric_count_badge.setMinimumWidth(56)
        self.page9_metric_count_badge.setFixedHeight(26)
        self.page9_metric_count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.addWidget(self.page9_metric_count_badge)
        layout.addLayout(heading)
        self.page9_metric_select_button = QPushButton("选择指标", objectName="page9MetricSelectButton")
        self.page9_metric_select_button.setEnabled(False)
        self.page9_metric_select_button.setToolTip("打开分类列表，选择要写入分析数据集的一个或多个指标")
        self.page9_metric_select_button.clicked.connect(self._open_page9_metric_dialog)
        self.page9_metric_select_button.hide()
        self.page9_metric_selection_summary = QLabel(
            "尚未选择指标",
            objectName="page9MetricSelectionSummary",
        )
        self.page9_metric_selection_summary.setWordWrap(True)
        # Keep the text summary as a hidden compatibility value.
        self.page9_metric_selection_summary.setVisible(False)
        self.page9_metric_cards_host = QWidget(objectName="page9SelectedMeasuresHost")
        self.page9_metric_cards_host.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        cards_host_layout = QVBoxLayout(self.page9_metric_cards_host)
        cards_host_layout.setContentsMargins(0, 0, 0, 0)
        cards_host_layout.setSpacing(0)
        self.page9_metric_cards_layout = QGridLayout()
        self.page9_metric_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.page9_metric_cards_layout.setHorizontalSpacing(7)
        self.page9_metric_cards_layout.setVerticalSpacing(7)
        for column in range(2):
            self.page9_metric_cards_layout.setColumnStretch(column, 1)
        cards_host_layout.addLayout(self.page9_metric_cards_layout)
        # Keep the populated rows anchored at the top.  Surplus card-panel
        # height belongs below the grid, not above or between its rows.
        cards_host_layout.addStretch(1)
        self.page9_metric_cards: dict[str, _Page9SelectedMeasureCard] = {}
        self.page9_metric_cards_host.setVisible(False)
        empty_state = QWidget(objectName="page9MetricEmptyState")
        empty_layout = QHBoxLayout(empty_state)
        empty_layout.setContentsMargins(0, 3, 0, 3)
        empty_layout.setSpacing(7)
        empty_layout.addWidget(_Page9EmptyStateIcon("metrics"), 0)
        self.page9_metric_empty_label = QLabel(
            "选择至少一项指标，生成数据预览。",
            objectName="page9EmptyStateLabel",
        )
        self.page9_metric_empty_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.page9_metric_empty_label.setWordWrap(True)
        empty_layout.addWidget(self.page9_metric_empty_label)
        self.page9_metric_empty_state = empty_state

        self.page9_preset_combo = AoiRunComboBox()
        self.page9_preset_combo.setObjectName("page9PresetCombo")
        self.page9_preset_combo.setFixedHeight(36)
        self.page9_preset_combo.setMinimumWidth(0)
        self.page9_preset_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.page9_preset_combo.currentIndexChanged.connect(self._page9_preset_changed)
        self._preset_delegate = _configure_page9_preset_selector(
            self.page9_preset_combo,
            owner=self,
        )
        self._preset_delegate.delete_requested.connect(self._on_delete_custom_set_clicked)
        layout.addWidget(self.page9_preset_combo)

        self.page9_metric_search = QLineEdit(placeholderText="搜索指标")
        self.page9_metric_search.setObjectName("page9MetricSearch")
        self.page9_metric_search.textChanged.connect(self._page9_filter_metrics)
        self.page9_metric_search.setVisible(False)

        self.page9_metric_grid_host = QWidget(objectName="page9MetricLegacyOptions")
        self.page9_metric_grid = QVBoxLayout(self.page9_metric_grid_host)
        self.page9_metric_grid.setContentsMargins(0, 0, 0, 0)
        self.page9_metric_grid.setSpacing(5)
        self.page9_metric_library_scroll = QScrollArea(objectName="page9MetricLibraryScroll")
        self.page9_metric_library_scroll.setWidgetResizable(True)
        self.page9_metric_library_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page9_metric_library_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.page9_metric_library_scroll.setWidget(self.page9_metric_grid_host)
        layout.addWidget(self.page9_metric_library_scroll, 1)
        return card

    def _build_page9_model_card(self) -> QFrame:
        card = QFrame(objectName="page9ModelCard")
        install_analysis_light_card_shadow(card)
        card.setMinimumWidth(0)
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        self.page9_model_heading_layout = QHBoxLayout()
        self.page9_model_heading_layout.setContentsMargins(0, 0, 0, 0)
        self.page9_model_heading_layout.setSpacing(8)
        self.page9_model_heading = QLabel("数据集结构", objectName="page9SectionTitle")
        self.page9_model_heading.setMinimumWidth(0)
        self.page9_model_heading.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.page9_model_heading_layout.addWidget(self.page9_model_heading, 1)
        layout.addLayout(self.page9_model_heading_layout)

        summary_host = QWidget(objectName="page9BuilderLegacySummary")
        summary_layout = QVBoxLayout(summary_host)
        summary_layout.setContentsMargins(0, 0, 0, 0)
        summary_row = QHBoxLayout()
        summary_row.setContentsMargins(0, 0, 0, 0)
        summary_row.setSpacing(8)

        def add_summary_cell(caption: str, object_name: str) -> QLabel:
            cell = QFrame(objectName="page9BuilderSummaryCell")
            cell.setMinimumHeight(42)
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(9, 4, 9, 4)
            cell_layout.setSpacing(1)
            cell_layout.addWidget(QLabel(caption, objectName="page9BuilderSummaryCaption"))
            value = QLabel("—", objectName=object_name)
            value.setWordWrap(False)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            cell_layout.addWidget(value)
            summary_row.addWidget(cell, 1)
            return value

        self.page9_builder_row_summary_value = add_summary_cell(
            "每行代表", "page9BuilderRowValue"
        )
        self.page9_builder_condition_summary_value = add_summary_cell(
            "实验条件", "page9BuilderConditionValue"
        )
        self.page9_builder_measure_summary_value = add_summary_cell(
            "指标", "page9BuilderMeasureSummaryValue"
        )
        self.page9_builder_aoi_summary_value = add_summary_cell(
            "AOI 来源", "page9BuilderAoiSummaryValue"
        )
        summary_layout.addLayout(summary_row)
        summary_host.hide()
        layout.addWidget(summary_host)

        self.page9_builder_grain_label = QLabel("分析行粒度", objectName="page9Muted", parent=card)
        self.page9_builder_grain_label.hide()
        self.page9_builder_grain_combo = AoiRunComboBox()
        self.page9_builder_grain_combo.setObjectName("page9AnalysisGrainCombo")
        self.page9_builder_grain_combo.setFixedHeight(40)
        self.page9_builder_grain_combo.add_colored_item(
            "记录 × 全部因子 × 水平", "RECORDING_FACTOR", "#2563EB"
        )
        self.page9_builder_grain_combo.add_colored_item(
            "记录 × AOI × 全部因子 × 水平",
            "RECORDING_AOI_FACTOR",
            "#60A5FA",
        )
        self.page9_builder_grain_combo.setMinimumWidth(0)
        self.page9_builder_grain_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.page9_builder_grain_combo.setToolTip(
            "因子范围固定包含 Epoch 设计中的全部因子与水平；AOI 分析按每个 fixation 的有效 AOI 归属分行。"
        )
        self.page9_builder_grain_combo.currentIndexChanged.connect(
            self._page9_dataset_controls_changed
        )

        def add_structure_row(label_text: str, content: QWidget) -> None:
            row = QWidget(objectName="page9StructureRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            label = QLabel(label_text, objectName="page9FieldTitle")
            label.setFixedWidth(72)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            row_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
            row_layout.addWidget(content, 1)
            layout.addWidget(row, 0)

        def add_structure_divider() -> None:
            divider = QFrame(objectName="page9StructureDivider")
            divider.setFrameShape(QFrame.Shape.HLine)
            divider.setFixedHeight(1)
            layout.addWidget(divider, 0)

        add_structure_row("行粒度", self.page9_builder_grain_combo)
        add_structure_divider()

        condition_cell = QWidget(objectName="page9StructureConditions")
        condition_layout = QVBoxLayout(condition_cell)
        condition_layout.setContentsMargins(0, 0, 0, 0)
        condition_layout.setSpacing(8)
        condition_header = QHBoxLayout()
        condition_header.setContentsMargins(0, 0, 0, 0)
        condition_header.setSpacing(8)
        condition_header.addStretch(1)
        condition_header.addWidget(self.page9_scope_details_button, 0)
        condition_layout.addLayout(condition_header)
        self.page9_condition_chips_host.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        condition_layout.addWidget(self.page9_condition_chips_host, 0)
        condition_layout.addWidget(self.page9_scope_details_host, 0)
        add_structure_row("条件列", condition_cell)
        add_structure_divider()

        measures_cell = QWidget(objectName="page9StructureMeasures")
        measures_layout = QVBoxLayout(measures_cell)
        measures_layout.setContentsMargins(0, 0, 0, 0)
        measures_layout.setSpacing(8)
        measures_layout.addWidget(self.page9_metric_cards_host, 0)
        measures_layout.addWidget(self.page9_metric_empty_state, 0)
        add_structure_row("指标列", measures_cell)

        self.page9_column_preview = QTableWidget(0, 1, objectName="page9ColumnPreview")
        self.page9_column_preview.setHorizontalHeaderLabels(("记录标识",))
        self.page9_column_preview.horizontalHeader().setObjectName("page9TableHeader")
        self.page9_column_preview.horizontalHeader().setFixedHeight(27)
        self._style_page9_table_header(self.page9_column_preview.horizontalHeader())
        self.page9_column_preview.horizontalHeader().setStretchLastSection(True)
        self.page9_column_preview.verticalHeader().setVisible(False)
        self.page9_column_preview.setMinimumHeight(31)
        self.page9_column_preview.setMaximumHeight(52)
        self.page9_column_preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.page9_column_preview.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.page9_column_preview.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_column_preview.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.page9_column_preview.setMinimumWidth(0)
        self.page9_column_preview.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.page9_column_preview.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        measures_layout.addWidget(QLabel("列预览", objectName="page9FieldTitle"), 0)
        measures_layout.addWidget(self.page9_column_preview, 0)

        self.page9_builder_value_policy_label = QLabel(
            "数值规则：无事件 = 0 · 无效 gaze = Missing · 不适用 = N/A",
            objectName="page9BuilderSemantics",
        )
        self.page9_builder_value_policy_label.setWordWrap(True)
        measures_layout.addWidget(self.page9_builder_value_policy_label, 0)

        self.page9_builder_readiness_label = QLabel(
            "等待选择 recording、实验条件和指标",
            objectName="page9BuilderReadiness",
        )
        self.page9_builder_readiness_label.setVisible(False)

        self.page9_last_run_label = QLabel(
            "尚未生成数据集", objectName="page9BuilderStatus"
        )
        self.page9_last_run_label.setWordWrap(True)
        self.page9_last_run_label.hide()

        # Keep the former controls as hidden compatibility objects for saved
        # recipes and focused tests.  The visible 04 section is informational;
        # step 02's footer owns the only user action for dataset generation.
        legacy_controls = QWidget(card)
        legacy_controls.setObjectName("page9LegacyBuilderControls")
        legacy_controls.setVisible(False)
        legacy_grid = QGridLayout(legacy_controls)
        legacy_grid.setContentsMargins(0, 0, 0, 0)
        legacy_grid.setHorizontalSpacing(10)
        legacy_grid.setVerticalSpacing(5)
        builder_grid = legacy_grid

        builder_grid.addWidget(QLabel("已选指标", objectName="page9Muted"), 0, 0)
        self.page9_builder_measure_value = QLabel("尚未选择", objectName="page9BuilderValue")
        self.page9_builder_measure_value.setWordWrap(True)
        self.page9_builder_measure_value.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.page9_builder_measure_value.setFixedWidth(192)
        self.page9_builder_measure_value.setFixedHeight(38)
        builder_grid.addWidget(self.page9_builder_measure_value, 1, 0)
        builder_grid.addWidget(QLabel("数据粒度", objectName="page9Muted"), 0, 1)
        self.page9_builder_unit_combo = AoiRunComboBox()
        self.page9_builder_unit_combo.setObjectName("page9ModelCombo")
        self.page9_builder_unit_combo.add_colored_item(
            "Subject × factor × AOI", "SUBJECT_FACTOR_AOI", "#60A5FA"
        )
        self.page9_builder_unit_combo.setItemData(
            0,
            "Subject × factor × AOI（推荐）",
            Qt.ItemDataRole.ToolTipRole,
        )
        # Keep Event at index 1 for the legacy contract/tests.  It is now an
        # explicit dataset row mode, never an invitation to run inference.
        self.page9_builder_unit_combo.add_colored_item(
            "Event rows（高级，需谨慎）", "EVENT", "#60A5FA"
        )
        self.page9_builder_unit_combo.add_colored_item(
            "Subject × factor", "SUBJECT_FACTOR", "#60A5FA"
        )
        self.page9_builder_unit_combo.add_colored_item(
            "Recording × factor（推荐）", "RECORDING_FACTOR", "#2563EB"
        )
        self.page9_builder_unit_combo.setToolTip(
            "默认按 recording × 全部因子/水平汇总；需要 AOI 时可切换到被试 × 因子 × AOI。"
        )
        self.page9_builder_unit_combo.currentIndexChanged.connect(self._page9_builder_unit_changed)
        builder_grid.addWidget(self.page9_builder_unit_combo, 1, 1)
        # Page9 exports the complete project design.  Keep the legacy combo
        # attributes below for old recipe/test integrations, but do not expose
        # a "primary factor" selector: choosing one factor here used to make
        # the visible workflow look as if the other factors were discarded.
        self.page9_builder_factor_scope_label = QLabel("因子范围", objectName="page9Muted")
        builder_grid.addWidget(self.page9_builder_factor_scope_label, 2, 0)
        self.page9_builder_factor_scope_value = QLabel(
            "全部因子 · 全部水平（由 Epoch 设计提供）",
            objectName="page9BuilderValue",
        )
        self.page9_builder_factor_scope_value.setWordWrap(True)
        self.page9_builder_factor_scope_value.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.page9_builder_factor_scope_value.setMinimumHeight(30)
        builder_grid.addWidget(self.page9_builder_factor_scope_value, 3, 0, 1, 2)

        # Hidden compatibility controls.  They are intentionally not added to
        # the visible grid; the real dataset dimensions are derived from all
        # factor definitions in ``_page9_dataset_dimensions``.
        self.page9_builder_compare_combo = AoiRunComboBox()
        self.page9_builder_compare_combo.setObjectName("page9ModelCombo")
        self.page9_builder_compare_combo.setFixedWidth(192)
        self.page9_builder_compare_combo.setFixedHeight(30)
        self.page9_builder_compare_combo.currentIndexChanged.connect(self._page9_builder_compare_changed)
        self.page9_builder_group_combo = AoiRunComboBox()
        self.page9_builder_group_combo.setObjectName("page9ModelCombo")
        self.page9_builder_group_combo.setFixedWidth(205)
        self.page9_builder_group_combo.setFixedHeight(30)
        self.page9_builder_group_combo.currentIndexChanged.connect(self._page9_builder_group_changed)
        page9_compat_factor_controls = QWidget(card)
        page9_compat_factor_controls.setObjectName("page9CompatFactorControls")
        page9_compat_factor_layout = QHBoxLayout(page9_compat_factor_controls)
        page9_compat_factor_layout.setContentsMargins(0, 0, 0, 0)
        page9_compat_factor_layout.setSpacing(6)
        page9_compat_factor_layout.addWidget(self.page9_builder_compare_combo)
        page9_compat_factor_layout.addWidget(self.page9_builder_group_combo)
        page9_compat_factor_controls.setVisible(False)
        legacy_grid.addWidget(page9_compat_factor_controls, 6, 0, 1, 3)
        self.page9_compat_factor_controls = page9_compat_factor_controls
        builder_grid.addWidget(QLabel("AOI", objectName="page9Muted"), 2, 2)
        self.page9_builder_aoi_value = QLabel("尚未读取", objectName="page9BuilderValue")
        self.page9_builder_aoi_value.setWordWrap(True)
        self.page9_builder_aoi_value.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.page9_builder_aoi_value.setFixedWidth(120)
        self.page9_builder_aoi_value.setFixedHeight(38)
        self.page9_builder_aoi_value.setToolTip(
            "AOI 名称来自项目中已保存的 AOI 定义与 source catalog；Page9 仅用于检查，不在此处创建或修改 AOI。"
        )
        builder_grid.addWidget(self.page9_builder_aoi_value, 3, 2)
        self.page9_builder_validity_label = QLabel("有效 gaze", objectName="page9Muted")
        builder_grid.addWidget(self.page9_builder_validity_label, 4, 0)
        self.page9_builder_validity_combo = AoiRunComboBox()
        self.page9_builder_validity_combo.setObjectName("page9ModelCombo")
        self.page9_builder_validity_combo.add_colored_item("≥ 80%（推荐）", 0.8, "#2563EB")
        self.page9_builder_validity_combo.add_colored_item("≥ 90%", 0.9, "#60A5FA")
        self.page9_builder_validity_combo.add_colored_item("不筛选", None, "#94A3B8")
        self.page9_builder_validity_combo.setToolTip("无效 gaze 不静默转换为 0；由数据集编译器保留 missing 状态。")
        self.page9_builder_validity_combo.currentIndexChanged.connect(self._page9_dataset_controls_changed)
        builder_grid.addWidget(self.page9_builder_validity_combo, 5, 0)
        self.page9_builder_layout_label = QLabel("输出布局", objectName="page9Muted")
        builder_grid.addWidget(self.page9_builder_layout_label, 4, 1)
        self.page9_builder_layout_combo = AoiRunComboBox()
        self.page9_builder_layout_combo.setObjectName("page9ModelCombo")
        for layout_value, layout_name, _description in PAGE9_EXPORT_LAYOUT_CHOICES:
            self.page9_builder_layout_combo.add_colored_item(
                layout_name,
                layout_value,
                "#2563EB" if layout_value == PAGE9_DEFAULT_EXPORT_LAYOUT else "#94A3B8",
            )
        self.page9_builder_layout_combo.setCurrentIndex(
            max(0, self.page9_builder_layout_combo.findData(PAGE9_DEFAULT_EXPORT_LAYOUT))
        )
        self.page9_builder_layout_combo.setToolTip(
            "SPSS 宽表：每个被试一行；长表：每条记录 × 水平（× AOI）一行。与导出中心共用同一选择。"
        )
        self.page9_builder_layout_combo.currentIndexChanged.connect(
            lambda _index: self._page9_layout_changed("builder")
        )
        builder_grid.addWidget(self.page9_builder_layout_combo, 5, 1)
        # These choices are shown in Export Center in the reference layout.
        # Keep the controls for the existing dataset contract, but remove
        # their rows from the compact visible Builder card.
        self.page9_builder_validity_label.setVisible(False)
        self.page9_builder_validity_combo.setVisible(False)
        self.page9_builder_layout_label.setVisible(False)
        self.page9_builder_layout_combo.setVisible(False)
        self.page9_builder_measure_value.setVisible(False)
        self.page9_builder_unit_combo.setVisible(False)
        self.page9_builder_factor_scope_label.setVisible(False)
        self.page9_builder_factor_scope_value.setVisible(False)
        self.page9_builder_aoi_value.setVisible(False)
        legacy_controls.setVisible(False)
        self.page9_legacy_builder_controls = legacy_controls

        self.page9_builder_aggregation_label = QLabel("聚合逻辑：选择指标后生成", objectName="page9BuilderHint")
        self.page9_builder_aggregation_label.setWordWrap(True)
        self.page9_builder_aggregation_label.setVisible(False)
        identity_row = QHBoxLayout()
        identity_row.setSpacing(8)
        self.page9_builder_subject_key_label = QLabel("Subject key：尚未选择被试", objectName="page9BuilderHint")
        self.page9_builder_subject_key_label.setWordWrap(False)
        self.page9_builder_subject_key_label.setMaximumHeight(16)
        identity_row.addWidget(self.page9_builder_subject_key_label, 2)
        self.page9_builder_aoi_label = QLabel("AOI：等待已验证的 mapping", objectName="page9BuilderHint")
        self.page9_builder_aoi_label.setWordWrap(False)
        self.page9_builder_aoi_label.setMaximumHeight(16)
        identity_row.addWidget(self.page9_builder_aoi_label, 1)
        identity_row_widget = QWidget(card)
        identity_row_widget.setLayout(identity_row)
        identity_row_widget.setVisible(False)
        legacy_grid.addWidget(identity_row_widget, 7, 0, 1, 3)
        self.page9_builder_subject_key_label.setVisible(False)
        self.page9_builder_aoi_label.setVisible(False)
        self.page9_builder_recommendation_label = QLabel("数据集建议：等待指标与因子", objectName="page9BuilderRecommendation")
        self.page9_builder_recommendation_label.setWordWrap(True)
        self.page9_builder_recommendation_label.setMaximumHeight(28)
        self.page9_builder_recommendation_label.setVisible(False)
        self.page9_builder_aggregation_label.setParent(legacy_controls)
        self.page9_builder_recommendation_label.setParent(legacy_controls)
        self.page9_builder_aggregation_label.setParent(legacy_controls)

        # Keep the original model controls for the recipe/computation
        # contract, but remove them from the visible Page9 surface while the
        # semantic builder becomes the single source of user choices.
        legacy_model_host = QWidget(objectName="page9LegacyModelControls")
        legacy_layout = QVBoxLayout(legacy_model_host)
        legacy_layout.setContentsMargins(0, 0, 0, 0)
        legacy_layout.setSpacing(4)
        fields = QHBoxLayout()
        self.page9_model_combos: list[QComboBox] = []
        for label, values in (("Analysis Type", ("Descriptive (R1)",)), ("Model", ("Cell summary",)), ("Family", ("Not applicable",))):
            box = QVBoxLayout()
            box.addWidget(QLabel(label, objectName="page9Muted"))
            combo = AoiRunComboBox()
            combo.setObjectName("page9ModelCombo")
            for index, value in enumerate(values):
                combo.add_colored_item(value, value, "#94A3B8" if index else "#2563EB")
            combo.setEnabled(False)
            combo.setToolTip("R1 仅支持描述统计；推断统计模型将在专项审计后开放")
            box.addWidget(combo)
            fields.addLayout(box, 1)
            self.page9_model_combos.append(combo)
        legacy_layout.addLayout(fields)
        legacy_layout.addWidget(QLabel("模型公式", objectName="page9Muted"))
        self.page9_formula = QLabel("选择数据集与因变量后生成", objectName="page9Formula")
        legacy_layout.addWidget(self.page9_formula)
        legacy_model_host.setVisible(False)
        legacy_model_host.setParent(legacy_controls)
        # The old compute button remains as a hidden compatibility object.  A
        # visible Page9 control must never dispatch StatisticsComputationSpec.
        self.page9_run_analysis_button = QPushButton("运行分析", objectName="page9RunButton")
        self.page9_run_analysis_button.setEnabled(False)
        self.page9_run_analysis_button.setToolTip("推断统计已延期；请使用分析数据集导出")
        self.page9_run_analysis_button.clicked.connect(self._individual_compute_requested)
        self.page9_run_analysis_button.setVisible(False)
        self.page9_generate_preview_button = QPushButton("生成预览", objectName="page9RunButton")
        self.page9_generate_preview_button.setFixedHeight(30)
        self.page9_generate_preview_button.setEnabled(False)
        self.page9_generate_preview_button.setToolTip("生成分析数据集预览（按当前来源、条件与指标）")
        self.page9_generate_preview_button.clicked.connect(self._page9_generate_preview_requested)
        self.page9_save_recipe_button = QPushButton("保存配置", objectName="page9OutlineButton")
        self.page9_save_recipe_button.setFixedHeight(30)
        self.page9_save_recipe_button.setToolTip("保存当前 source/factor/metric 选择为 immutable recipe revision")
        self.page9_save_recipe_button.clicked.connect(self._save_requested)
        self.page9_validate_button = QPushButton("验证来源", objectName="page9OutlineButton")
        self.page9_validate_button.setFixedHeight(30)
        self.page9_validate_button.setToolTip("验证 Event/AOI/Epoch/video 版本兼容性")
        self.page9_validate_button.clicked.connect(self._validate_requested)
        self.page9_create_dataset_button = QPushButton("生成分析数据集", objectName="page9OutlineButton")
        self.page9_create_dataset_button.setFixedHeight(30)
        self.page9_create_dataset_button.setEnabled(False)
        self.page9_create_dataset_button.setToolTip("仅在 recipe 验证通过后创建 immutable dataset")
        self.page9_create_dataset_button.clicked.connect(self._create_requested)
        for legacy_button in (
            self.page9_generate_preview_button,
            self.page9_save_recipe_button,
            self.page9_validate_button,
            self.page9_create_dataset_button,
            self.page9_run_analysis_button,
        ):
            legacy_button.setVisible(False)
            legacy_button.setParent(legacy_controls)

        self._refresh_page9_builder()
        return card

    def _build_page9_result_card(self) -> QFrame:
        card = QFrame(objectName="page9ResultCard")
        install_analysis_light_card_shadow(card)
        card.setMinimumHeight(240)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        layout.addWidget(self._page9_section_title("数据集摘要"))
        summary_row = QHBoxLayout()
        summary_row.setSpacing(10)
        summary_widths = (105, 114, 118, 93, 106)
        for index, (key, title, background, rows) in enumerate((
            (
                "config",
                "配置摘要",
                "#F4F1FF",
                (("指标", "—"), ("因子", "—"), ("粒度", "—"), ("数据集", "—")),
            ),
            (
                "mapping",
                "数据映射",
                "#EFF8FA",
                (("数据源", "—"), ("记录", "—"), ("因子", "—"), ("指标", "—")),
            ),
            (
                "scale",
                "数据规模",
                "#F0F8F2",
                (("被试", "—"), ("会话", "—"), ("记录", "—"), ("AOI", "—")),
            ),
            (
                "valid",
                "有效数据",
                "#FFF8ED",
                (("眼动", "—"), ("Epoch", "—")),
            ),
            (
                "status",
                "数据状态",
                "#FFF5F4",
                (("状态", "等待选择指标"),),
            ),
        )):
            summary_card, values = self._page9_summary_card(title, background, rows)
            summary_card.setFixedWidth(summary_widths[index])
            self._page9_summary_card_values[key] = values
            summary_row.addWidget(summary_card, 0)
        layout.addLayout(summary_row)

        overview = QFrame(objectName="page9SummaryBox")
        overview.setFixedHeight(56)
        overview_layout = QVBoxLayout(overview)
        overview_layout.setContentsMargins(10, 7, 10, 7)
        overview_layout.setSpacing(0)
        self.page9_analysis_summary = QLabel(
            "概述：等待选择来源与指标。",
            objectName="page9SummaryBoxText",
        )
        self.page9_analysis_summary.setWordWrap(True)
        overview_layout.addWidget(self.page9_analysis_summary)
        # Keep the detailed legacy text available to callers/tests without
        # consuming space in the compact reference layout.
        self.page9_model_summary = QLabel(
            "数据就绪\nSources:       —\nRecordings:  —\n状态:          等待真实数据集",
            objectName="page9BodyText",
        )
        self.page9_model_summary.setVisible(False)
        overview_layout.addWidget(self.page9_model_summary)
        layout.addWidget(overview)

        legacy_metrics = QWidget(objectName="page9LegacyResultMetrics")
        legacy_metrics.setVisible(False)
        legacy_metric_layout = QHBoxLayout(legacy_metrics)
        legacy_metric_layout.setContentsMargins(0, 0, 0, 0)
        self.page9_subjects_value = self._page9_metric(
            legacy_metric_layout, "Subjects", "—", "#F2F0FF"
        )
        self.page9_recordings_value = self._page9_metric(
            legacy_metric_layout, "Recordings", "—", "#EEF8F5"
        )
        self.page9_observations_value = self._page9_metric(
            legacy_metric_layout, "Rows", "—", "#EFF7FF"
        )
        self.page9_excluded_value = self._page9_metric(
            legacy_metric_layout, "Excluded", "—", "#FFF7ED"
        )
        self.page9_missing_value = self._page9_metric(
            legacy_metric_layout, "Missing", "—", "#FFF3F3"
        )
        layout.addWidget(legacy_metrics)
        return card

    @staticmethod
    def _page9_summary_card(
        title: str,
        background: str,
        rows: tuple[tuple[str, str], ...],
    ) -> tuple[QFrame, dict[str, QLabel]]:
        """Build one compact summary tile and return its value labels."""

        card = QFrame(objectName="page9SummaryCard")
        card.setProperty("summaryBackground", background)
        # Keep enough vertical room for a two-line value without compressing
        # the following key/value rows into one another.
        card.setFixedHeight(122)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(9, 7, 9, 6)
        card_layout.setSpacing(2)
        card_layout.addWidget(QLabel(title, objectName="page9SummaryCardTitle"))
        value_labels: dict[str, QLabel] = {}
        for key, value in rows:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(3)
            row.setAlignment(Qt.AlignmentFlag.AlignTop)
            row.addWidget(QLabel(key, objectName="page9SummaryKey"))
            value_label = QLabel(value, objectName="page9SummaryValue")
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            value_label.setWordWrap(True)
            value_label.setToolTip(value if value not in ("", "—") else "")
            row.addWidget(value_label, 1)
            card_layout.addLayout(row)
            value_labels[key] = value_label
        card_layout.addStretch(1)
        return card, value_labels

    def _build_page9_descriptive_card(self) -> QFrame:
        card = QFrame(objectName="page9DescriptiveCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(self._page9_section_title("数据质量摘要"))
        charts = QHBoxLayout()
        left = QVBoxLayout()
        self.page9_bar_chart_title = QLabel("基础描述（仅用于 sanity check）", objectName="page9ChartTitle")
        self.page9_bar_chart_title.setWordWrap(True)
        left.addWidget(self.page9_bar_chart_title)
        self.page9_bar_chart = _Page9BarChart()
        left.addWidget(self.page9_bar_chart, 1)
        right = QVBoxLayout()
        self.page9_distribution_chart_title = QLabel("分布（仅用于 sanity check）", objectName="page9ChartTitle")
        self.page9_distribution_chart_title.setWordWrap(True)
        right.addWidget(self.page9_distribution_chart_title)
        self.page9_distribution_chart = _Page9DistributionChart()
        right.addWidget(self.page9_distribution_chart, 1)
        charts.addLayout(left, 1)
        charts.addLayout(right, 1)
        layout.addLayout(charts)
        return card

    def _build_page9_inferential_card(self) -> QFrame:
        card = QFrame(objectName="page9InferentialCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(self._page9_section_title("推断统计（已延期）"))
        columns = QHBoxLayout()
        self.page9_inferential_table = QTableWidget(0, 6)
        table = self.page9_inferential_table
        table.setObjectName("page9InferentialTable")
        table.setHorizontalHeaderLabels(("Predictor", "Estimate", "SE", "t", "p", "95% CI"))
        table.verticalHeader().setVisible(False)
        table.setCornerButtonEnabled(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 178)
        for column in range(1, 5):
            table.setColumnWidth(column, 72)
        columns.addWidget(table, 2)
        self.page9_inferential_summary = QLabel(
            "Reserved：本应用不执行 t-test、ANOVA、混合模型或 p-value 计算。\n"
            "请导出 analysis-ready dataset 后，在 SPSS、JASP、jamovi、R 或 Python 中完成推断统计。",
            objectName="page9SignificanceSummary",
        )
        self.page9_inferential_summary.setWordWrap(True)
        columns.addWidget(self.page9_inferential_summary, 1)
        layout.addLayout(columns)
        return card

    def _build_page9_preview_card(self) -> QFrame:
        card = QFrame(objectName="page9PreviewCard")
        install_analysis_light_card_shadow(card)
        # The preview step owns the whole step area: the table scrolls
        # independently instead of showing a single fixed-height row.
        card.setMinimumHeight(420)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(17, 12, 17, 12)
        layout.setSpacing(5)
        header = QHBoxLayout()
        header.addWidget(self._page9_section_title("数据集预览"))
        header.addStretch(1)
        self.page9_preview_count = QLabel("尚未生成数据预览", objectName="page9Muted")
        header.addWidget(self.page9_preview_count)
        # P5: real paging over the projection instead of a permanently fixed
        # first page.  The offset resets when the previewed dataset changes.
        self._page9_preview_offset = 0
        self._page9_preview_dataset_id = ""
        self.page9_preview_prev_button = QPushButton("上一页", objectName="page9OutlineButton")
        self.page9_preview_prev_button.setFixedHeight(24)
        self.page9_preview_prev_button.setEnabled(False)
        self.page9_preview_prev_button.setToolTip("显示前一页数据行")
        self.page9_preview_prev_button.clicked.connect(self._page9_preview_prev_page)
        header.addWidget(self.page9_preview_prev_button)
        self.page9_preview_next_button = QPushButton("下一页", objectName="page9OutlineButton")
        self.page9_preview_next_button.setFixedHeight(24)
        self.page9_preview_next_button.setEnabled(False)
        self.page9_preview_next_button.setToolTip("显示下一页数据行")
        self.page9_preview_next_button.clicked.connect(self._page9_preview_next_page)
        header.addWidget(self.page9_preview_next_button)
        self.page9_preview_copy_button = QPushButton("复制当前页", objectName="page9OutlineButton")
        self.page9_preview_copy_button.setFixedHeight(24)
        self.page9_preview_copy_button.setEnabled(False)
        self.page9_preview_copy_button.setToolTip("将当前页表格数据（含表头）复制到剪贴板")
        self.page9_preview_copy_button.clicked.connect(self._copy_page9_preview_table)
        header.addWidget(self.page9_preview_copy_button)
        layout.addLayout(header)
        self.page9_preview_table = QTableWidget(0, 5)
        self.page9_preview_table.setObjectName("page9PreviewTable")
        self.page9_preview_table.setHorizontalHeaderLabels(("被试", "因子 / 水平", "AOI", "指标", "数值"))
        self.page9_preview_table.verticalHeader().setVisible(False)
        self.page9_preview_table.horizontalHeader().setObjectName("page9TableHeader")
        self._style_page9_table_header(self.page9_preview_table.horizontalHeader())
        self.page9_preview_table.setCornerButtonEnabled(False)
        self.page9_preview_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.page9_preview_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.page9_preview_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.page9_preview_table.horizontalHeader().setStretchLastSection(True)
        self.page9_preview_table.setMinimumHeight(220)
        self.page9_preview_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        for column, width in enumerate((118, 92, 102, 180)):
            self.page9_preview_table.setColumnWidth(column, width)
        layout.addWidget(self.page9_preview_table, 1)
        self.page9_rtgct_preview = QWidget(objectName="page9RtgctPreview")
        rtgct_layout = QVBoxLayout(self.page9_rtgct_preview)
        rtgct_layout.setContentsMargins(0, 5, 0, 0)
        rtgct_layout.setSpacing(4)
        rtgct_header = QHBoxLayout()
        rtgct_header.addWidget(QLabel("RTGCT 图形预览", objectName="page9Muted"))
        rtgct_header.addStretch(1)
        self.page9_rtgct_graph_combo = QComboBox(objectName="page9RtgctGraphSelector")
        self.page9_rtgct_graph_combo.setMinimumWidth(220)
        self.page9_rtgct_graph_combo.currentIndexChanged.connect(
            self._page9_rtgct_graph_selection_changed
        )
        rtgct_header.addWidget(self.page9_rtgct_graph_combo)
        rtgct_layout.addLayout(rtgct_header)
        self.page9_rtgct_canvas = StatisticsFigureCanvas(
            show_data_table=False, parent=self.page9_rtgct_preview
        )
        self.page9_rtgct_canvas.setMinimumHeight(285)
        rtgct_layout.addWidget(self.page9_rtgct_canvas, 1)
        self.page9_rtgct_preview.setVisible(False)
        layout.addWidget(self.page9_rtgct_preview, 1)
        empty_state = QWidget(objectName="page9PreviewEmptyState")
        empty_layout = QVBoxLayout(empty_state)
        empty_layout.setContentsMargins(0, 4, 0, 0)
        empty_layout.setSpacing(3)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addStretch(1)
        empty_layout.addWidget(
            _Page9EmptyStateIcon("preview"),
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        self.page9_preview_empty_label = QLabel(
            "请完成配置并生成预览",
            objectName="page9EmptyStateLabel",
        )
        self.page9_preview_empty_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addWidget(self.page9_preview_empty_label)
        # Same action as the toolbar's generate-preview button: the click calls
        # the identical handler, and enabled/tooltip state mirrors that button.
        self.page9_preview_empty_action = QPushButton(
            "生成预览", objectName="page9PreviewEmptyAction"
        )
        self.page9_preview_empty_action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_preview_empty_action.clicked.connect(self._page9_preview_empty_action_clicked)
        empty_layout.addWidget(
            self.page9_preview_empty_action,
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        empty_layout.addStretch(1)
        self.page9_preview_empty_state = empty_state
        generate_button = getattr(self, "page9_generate_preview_button", None)
        if generate_button is not None:
            generate_button.installEventFilter(self)
            self._sync_page9_preview_empty_action()
        layout.addWidget(empty_state, 1)
        return card

    def _build_page9_export_card(self) -> QFrame:
        card = QFrame(objectName="page9ExportCard")
        card.setMinimumHeight(292)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(8)
        layout.addWidget(self._page9_section_title("导出中心"))
        format_grid = QGridLayout()
        format_grid.setHorizontalSpacing(8)
        format_grid.setVerticalSpacing(4)
        format_grid.addWidget(QLabel("目标", objectName="page9Muted"), 0, 0)
        self.page9_export_target_combo = AoiRunComboBox()
        self.page9_export_target_combo.setObjectName("page9ModelCombo")
        self.page9_export_target_combo.setFixedHeight(30)
        for index, (label, value) in enumerate((
            ("通用 CSV", "general_csv"),
            ("SPSS 可导入 CSV", "spss"),
            ("JASP 可导入 CSV", "jasp"),
            ("jamovi 可导入 CSV", "jamovi"),
            ("R 可导入 CSV", "r"),
            ("Python 可导入 CSV", "python"),
        )):
            self.page9_export_target_combo.add_colored_item(
                label, value, "#2563EB" if index == 0 else "#94A3B8"
            )
            item_index = self.page9_export_target_combo.count() - 1
            item = self.page9_export_target_combo.model().item(item_index)
            if item is not None:
                item.setToolTip(
                    "CSV bundle with analysis-ready and Psychology Wide projections"
                    if value != "general_csv"
                    else "通用 CSV：默认导出 analysis-ready 数据集"
                )
        self.page9_export_target_combo.currentIndexChanged.connect(self._page9_export_target_changed)
        format_grid.addWidget(self.page9_export_target_combo, 1, 0)
        format_grid.addWidget(QLabel("布局", objectName="page9Muted"), 0, 1)
        self.page9_export_layout_combo = AoiRunComboBox()
        self.page9_export_layout_combo.setObjectName("page9ModelCombo")
        self.page9_export_layout_combo.setFixedHeight(30)
        for layout_value, layout_name, _description in PAGE9_EXPORT_LAYOUT_CHOICES:
            self.page9_export_layout_combo.add_colored_item(
                layout_name,
                layout_value,
                "#2563EB" if layout_value == PAGE9_DEFAULT_EXPORT_LAYOUT else "#94A3B8",
            )
        self.page9_export_layout_combo.setCurrentIndex(
            max(0, self.page9_export_layout_combo.findData(PAGE9_DEFAULT_EXPORT_LAYOUT))
        )
        self.page9_export_layout_combo.setToolTip(
            "SPSS 宽表：每个被试一行；长表：每条记录 × 水平（× AOI）一行。"
        )
        self.page9_export_layout_combo.currentIndexChanged.connect(
            lambda _index: self._page9_layout_changed("export")
        )
        self.page9_export_layout_combo.currentIndexChanged.connect(
            lambda _index: self._page9_sync_export_style_buttons()
        )
        format_grid.addWidget(self.page9_export_layout_combo, 1, 1)
        format_grid.addWidget(QLabel("统计用途", objectName="page9Muted"), 2, 0)
        self.page9_export_use_combo = AoiRunComboBox()
        self.page9_export_use_combo.setObjectName("page9ModelCombo")
        self.page9_export_use_combo.setFixedHeight(30)
        for label, value in (("描述统计 / 数据检查", "descriptive"),):
            self.page9_export_use_combo.add_colored_item(label, value, "#AAB4C2")
        self.page9_export_use_combo.setToolTip(
            "本页只整理描述性数据集和数据质量信息，不执行推断统计。"
        )
        # Keep the wire-compatible combo for saved recipes and old callers,
        # while making the visible contract unambiguous: Page9 does not choose
        # or run a statistical model.
        self.page9_export_use_combo.setEnabled(False)
        self.page9_export_use_combo.currentIndexChanged.connect(self._page9_dataset_controls_changed)
        format_grid.addWidget(self.page9_export_use_combo, 3, 0)
        format_grid.addWidget(QLabel("文件格式", objectName="page9Muted"), 2, 1)
        self.page9_export_file_format_combo = AoiRunComboBox()
        self.page9_export_file_format_combo.setObjectName("page9ModelCombo")
        self.page9_export_file_format_combo.setFixedHeight(30)
        for label, value in (("CSV（UTF-8）", "csv"),):
            self.page9_export_file_format_combo.add_colored_item(label, value, "#AAB4C2")
        self.page9_export_file_format_combo.setToolTip(
            "Page9 对外输出统一为 UTF-8 CSV；内部 Parquet 仅作为数据集缓存。"
        )
        # SAV/Parquet remain accepted by the backend compatibility DTO, but
        # are intentionally not exposed by the current CSV workflow.
        self.page9_export_file_format_combo.setEnabled(False)
        self.page9_export_file_format_combo.currentIndexChanged.connect(self._page9_dataset_controls_changed)
        format_grid.addWidget(self.page9_export_file_format_combo, 3, 1)
        layout.addLayout(format_grid)
        options = QHBoxLayout()
        self.page9_export_dictionary_checkbox = _Page9OptionCheckBox("变量字典")
        self.page9_export_dictionary_checkbox.setChecked(True)
        self.page9_export_dictionary_checkbox.setObjectName("page9ExportOption")
        self.page9_export_exclusions_checkbox = _Page9OptionCheckBox("排除报告")
        self.page9_export_exclusions_checkbox.setChecked(True)
        self.page9_export_exclusions_checkbox.setObjectName("page9ExportOption")
        self.page9_export_readme_checkbox = _Page9OptionCheckBox("README / manifest")
        self.page9_export_readme_checkbox.setChecked(True)
        self.page9_export_readme_checkbox.setObjectName("page9ExportOption")
        for checkbox in (
            self.page9_export_dictionary_checkbox,
            self.page9_export_exclusions_checkbox,
            self.page9_export_readme_checkbox,
        ):
            checkbox.stateChanged.connect(self._page9_dataset_controls_changed)
            options.addWidget(checkbox)
        options.addStretch(1)
        layout.addLayout(options)
        # These legacy checkbox objects remain addressable for old tests and
        # integrations, but the export contract always includes explanatory
        # artifacts.  A read-only sentence makes that policy visible.
        for checkbox in (
            self.page9_export_dictionary_checkbox,
            self.page9_export_exclusions_checkbox,
            self.page9_export_readme_checkbox,
        ):
            checkbox.setVisible(False)
        self.page9_export_required_artifacts_label = QLabel(
            "始终包含：变量字典 · 质量报告 · 排除/未映射审计 · 来源溯源清单 · 说明文件",
            objectName="page9Muted",
        )
        self.page9_export_required_artifacts_label.setWordWrap(True)
        layout.addWidget(self.page9_export_required_artifacts_label)

        dict_header = QHBoxLayout()
        dict_header.setContentsMargins(0, 2, 0, 0)
        dict_header.setSpacing(8)
        self.page9_dictionary_toggle_button = QPushButton(
            "查看变量字典与代码对应 ⌄",
            objectName="page9LinkButton",
        )
        self.page9_dictionary_toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.page9_dictionary_toggle_button.setToolTip(
            "展开或收起内联变量字典，查看宽表变量代码 (Code) 与显示名称、指标、单位及实验条件的对应关系"
        )
        self.page9_dictionary_toggle_button.clicked.connect(
            self._toggle_page9_dictionary_drawer
        )
        dict_header.addWidget(self.page9_dictionary_toggle_button, 0)
        self.page9_dictionary_count_label = QLabel(
            "0 个变量列",
            objectName="page9Muted",
        )
        dict_header.addWidget(self.page9_dictionary_count_label, 0)
        dict_header.addStretch(1)
        layout.addLayout(dict_header)

        self.page9_dictionary_drawer = QFrame(objectName="page9DictionaryDrawer")
        self.page9_dictionary_drawer.setVisible(False)
        drawer_layout = QVBoxLayout(self.page9_dictionary_drawer)
        drawer_layout.setContentsMargins(10, 8, 10, 8)
        drawer_layout.setSpacing(6)
        self.page9_dictionary_hint_label = QLabel(
            "变量代码（Code）与显示名称、指标、单位及实验条件的对应关系（与导出包 data_dictionary.csv 一致）：",
            objectName="page9Muted",
        )
        self.page9_dictionary_hint_label.setWordWrap(True)
        drawer_layout.addWidget(self.page9_dictionary_hint_label)
        self.page9_dictionary_table = QTableWidget(0, 5)
        self.page9_dictionary_table.setObjectName("page9DictionaryTable")
        self.page9_dictionary_table.setHorizontalHeaderLabels(
            (
                "变量代码",
                "显示名称",
                "指标",
                "单位",
                "实验条件",
            )
        )
        self.page9_dictionary_table.verticalHeader().setVisible(False)
        self.page9_dictionary_table.horizontalHeader().setObjectName("page9TableHeader")
        self.page9_dictionary_table.horizontalHeader().setFixedHeight(25)
        self._style_page9_table_header(self.page9_dictionary_table.horizontalHeader())
        self.page9_dictionary_table.horizontalHeader().setStretchLastSection(True)
        self.page9_dictionary_table.verticalHeader().setDefaultSectionSize(26)
        for col_idx, col_width in enumerate((190, 210, 140, 80, 180)):
            self.page9_dictionary_table.setColumnWidth(col_idx, col_width)
        self.page9_dictionary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.page9_dictionary_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.page9_dictionary_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.page9_dictionary_table.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_dictionary_table.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.page9_dictionary_table.setMinimumHeight(110)
        self.page9_dictionary_table.setMaximumHeight(220)
        drawer_layout.addWidget(self.page9_dictionary_table)
        layout.addWidget(self.page9_dictionary_drawer)

        self.page9_export_items: list[QPushButton] = []
        for text in ("▧ PDF Report", "▥ Analysis Dataset", "▤ CSV Tables", "⚙ Analysis Config JSON", "▣ PNG Figures"):
            item = QPushButton(f"{text}    ›", objectName="page9ExportItem")
            item.setEnabled(False)
            item.setToolTip("推断统计报告和图形不属于当前 Page9 产品范围")
            item.setVisible(False)
            self.page9_export_items.append(item)
            layout.addWidget(item)
        self.page9_export_button = QPushButton("▣ 导出分析数据集", objectName="page9SaveButton")
        self.page9_export_button.setFixedHeight(30)
        self.page9_export_button.clicked.connect(self._export_requested)
        self.page9_export_button.setEnabled(False)
        self.page9_export_button.setToolTip("导出不可变分析数据集（CSV）；导出内容与预览来自同一数据集版本")
        layout.addWidget(self.page9_export_button)
        self.page9_rebuild_action_button = QPushButton(
            "↻ 重新生成 v3 分析数据集",
            objectName="page9SecondaryButton",
        )
        self.page9_rebuild_action_button.setFixedHeight(30)
        self.page9_rebuild_action_button.setToolTip(
            "旧版 v2 数据集不再支持导出；按已保存的配置重新生成 v3 分析数据集。"
        )
        self.page9_rebuild_action_button.setVisible(False)
        self.page9_rebuild_action_button.clicked.connect(self._page9_rebuild_requested)
        layout.addWidget(self.page9_rebuild_action_button)
        self.page9_export_status = QLabel(
            "等待分析数据集。推断统计不会在本应用内运行；可导出分析就绪表、心理学宽表或长表数据包。",
            objectName="page9Muted",
        )
        self.page9_export_status.setWordWrap(True)
        layout.addWidget(self.page9_export_status)
        return card

    @staticmethod
    def _page9_metric(layout: QHBoxLayout, title: str, value: str, background: str) -> QLabel:
        card = QFrame()
        card.setObjectName("page9MetricCard")
        card.setProperty("metricBackground", background)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(1)
        card_layout.addWidget(QLabel(title, objectName="page9MetricLabel"))
        value_label = QLabel(value, objectName="page9MetricValue")
        card_layout.addWidget(value_label)
        layout.addWidget(card, 1)
        return value_label

    def _navigation(self) -> QWidget:
        frame = QFrame(objectName="statisticsNavigation")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(24, 14, 24, 8)
        layout.setSpacing(8)
        self.nav_buttons: list[QPushButton] = []
        for index, title in enumerate(("1  Analysis Dataset", "2  Scope & Measures", "3  Dataset Preview", "4  Export Center")):
            button = QPushButton(title, objectName="statisticsNavButton")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked, value=index: self.switch_sub_page(value))
            layout.addWidget(button)
            self.nav_buttons.append(button)
        layout.addStretch(1)
        self.nav_buttons[0].setChecked(True)
        return frame

    def _header(self, title: str, subtitle: str) -> QWidget:
        frame = QWidget(objectName="statisticsHeader")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(24, 12, 24, 10)
        layout.setSpacing(3)
        layout.addWidget(QLabel("Statistics Analysis", objectName="statisticsEyebrow"))
        layout.addWidget(QLabel(title, objectName="statisticsTitle"))
        label = QLabel(subtitle, objectName="statisticsSubtitle")
        label.setWordWrap(True)
        layout.addWidget(label)
        return frame

    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(objectName="statisticsCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        layout.addWidget(QLabel(title, objectName="statisticsCardTitle"))
        return card, layout

    def _recipe_page(self) -> QWidget:
        page = QWidget(objectName="statisticsRecipePage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 24)
        outer.setSpacing(12)
        outer.addWidget(self._header("Analysis Recipe", "Pin each recording's Event, reviewed AOI mapping, and Epoch revision before defining factors and features."))

        source_header, source_layout = self._card("Participant and recording-scoped sources")
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Participant", objectName="statisticsFieldLabel"))
        self.participant_combo = SafeComboBox()
        self.participant_combo.setObjectName("statisticsParticipantCombo")
        self.participant_combo.currentIndexChanged.connect(self._participant_changed)
        controls.addWidget(self.participant_combo, 1)
        self.recording_count_label = QLabel("0 recordings selected", objectName="statisticsMuted")
        controls.addWidget(self.recording_count_label)
        source_layout.addLayout(controls)
        self.source_table = QTableView()
        self.source_table.setObjectName("statisticsSourceTable")
        self.source_table.setModel(StatisticsSourceTableModel(self.source_table))
        self.source_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.source_table.setAlternatingRowColors(True)
        self.source_table.setMinimumHeight(150)
        self.source_table.verticalHeader().setDefaultSectionSize(34)
        self.source_table.model().selection_changed.connect(self._source_selection_changed)
        self.source_table.clicked.connect(self._source_row_clicked)
        source_layout.addWidget(self.source_table)
        pin_controls = QHBoxLayout()
        pin_controls.addWidget(QLabel("Pin source for recording", objectName="statisticsFieldLabel"))
        self.source_recording_combo = SafeComboBox()
        self.source_recording_combo.setObjectName("statisticsSourceRecordingCombo")
        self.source_recording_combo.currentIndexChanged.connect(self._source_editor_changed)
        pin_controls.addWidget(self.source_recording_combo, 1)
        self.source_analysis_combo = SafeComboBox()
        self.source_analysis_combo.setObjectName("statisticsAnalysisSourceCombo")
        self.source_analysis_combo.setToolTip("选择该 recording 的原始或同步后分析数据源")
        self.source_analysis_combo.currentIndexChanged.connect(self._source_editor_changed)
        pin_controls.addWidget(self.source_analysis_combo, 1)
        self.source_event_combo = SafeComboBox()
        self.source_event_combo.setObjectName("statisticsSourceEventCombo")
        self.source_event_combo.currentIndexChanged.connect(self._source_editor_changed)
        pin_controls.addWidget(self.source_event_combo, 1)
        self.pin_source_button = QPushButton("Pin", objectName="SecondaryButton")
        self.pin_source_button.clicked.connect(self._pin_source_requested)
        pin_controls.addWidget(self.pin_source_button)
        source_layout.addLayout(pin_controls)
        self.source_status_label = QLabel("No source snapshots pinned", objectName="statisticsMuted")
        source_layout.addWidget(self.source_status_label)
        outer.addWidget(source_header)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        factor_card, factor_layout = self._card("Factor Mapping")
        self.factor_mapping_editor = FactorMappingEditor()
        factor_layout.addWidget(self.factor_mapping_editor)
        columns.addWidget(factor_card, 1)
        feature_card, feature_layout = self._card("Dataset Features")
        self.metric_catalog_widget = MetricCatalogWidget()
        feature_layout.addWidget(self.metric_catalog_widget, 1)
        columns.addWidget(feature_card, 1)
        validation_card, validation_layout = self._card("Validation")
        self.validation_label = QLabel("Save a recipe, then validate exact source/version compatibility.", objectName="statisticsValidationLabel")
        self.validation_label.setWordWrap(True)
        validation_layout.addWidget(self.validation_label)
        self.validation_table = ValidationFindingsWidget()
        validation_layout.addWidget(self.validation_table, 1)
        columns.addWidget(validation_card, 1)
        outer.addLayout(columns, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.save_draft_button = QPushButton("Save Draft", objectName="SecondaryButton")
        self.save_draft_button.clicked.connect(self._save_requested)
        actions.addWidget(self.save_draft_button)
        self.validate_button = QPushButton("Validate Recipe", objectName="SecondaryButton")
        self.validate_button.clicked.connect(self._validate_requested)
        actions.addWidget(self.validate_button)
        self.create_dataset_button = QPushButton("Create Dataset", objectName="PrimaryButton")
        self.create_dataset_button.clicked.connect(self._create_requested)
        actions.addWidget(self.create_dataset_button)
        outer.addLayout(actions)
        return page

    def _individual_page(self) -> QWidget:
        page = QWidget(objectName="statisticsIndividualPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(24, 16, 24, 24)
        outer.setSpacing(12)
        outer.addWidget(self._header("Individual Results", "Explore descriptive and inferential results from one immutable participant dataset."))
        self.individual_provenance = StatisticsProvenancePanel()
        outer.addWidget(self.individual_provenance)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Metric", objectName="statisticsFieldLabel"))
        self.individual_metric_combo = SafeComboBox()
        controls.addWidget(self.individual_metric_combo, 1)
        controls.addWidget(QLabel("Analysis unit", objectName="statisticsFieldLabel"))
        self.analysis_unit_combo = SafeComboBox()
        self.analysis_unit_combo.addItems(("CELL_SUMMARY", "EVENT", "FRAME"))
        self.analysis_unit_combo.currentIndexChanged.connect(self._page9_analysis_unit_changed)
        controls.addWidget(self.analysis_unit_combo, 1)
        self.compute_individual_button = QPushButton("Compute Result", objectName="PrimaryButton")
        self.compute_individual_button.setEnabled(False)
        self.compute_individual_button.clicked.connect(self._individual_compute_requested)
        controls.addWidget(self.compute_individual_button)
        outer.addLayout(controls)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.descriptive_table = QTableWidget(0, 4)
        self.descriptive_table.setHorizontalHeaderLabels(("Group", "n", "Mean", "Coverage"))
        self.descriptive_table.setObjectName("statisticsDescriptiveTable")
        splitter.addWidget(self.descriptive_table)
        self.figure_canvas = StatisticsFigureCanvas()
        splitter.addWidget(self.figure_canvas)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter, 1)
        self.inference_label = QLabel("Inference is configured after a metric and factor are selected.", objectName="statisticsMuted")
        self.inference_label.setWordWrap(True)
        outer.addWidget(self.inference_label)
        return page

    def _group_page(self) -> QWidget:
        page = QWidget(objectName="statisticsGroupPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 16, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(self._header("Group Analysis", "Select compatible individual datasets and configure group-level models."))
        card, card_layout = self._card("Dataset membership")
        self.group_status_label = QLabel("Group analysis is not ready.\n0 compatible datasets selected. At least 2 are required to configure a group analysis.", objectName="statisticsGroupStatus")
        self.group_status_label.setWordWrap(True)
        card_layout.addWidget(self.group_status_label)
        self.group_table = QTableWidget(0, 4)
        self.group_table.setHorizontalHeaderLabels(("Participant", "Dataset ID", "Schema", "Coverage"))
        card_layout.addWidget(self.group_table, 1)
        layout.addWidget(card, 1)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.group_compute_button = QPushButton("Compute Group Result", objectName="PrimaryButton")
        self.group_compute_button.setEnabled(False)
        self.group_compute_button.clicked.connect(self._group_compute_requested)
        actions.addWidget(self.group_compute_button)
        layout.addLayout(actions)
        return page

    def _export_page(self) -> QWidget:
        page = QWidget(objectName="statisticsExportPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 16, 24, 24)
        layout.setSpacing(12)
        layout.addWidget(self._header("Export & Provenance", "Export only immutable dataset and result bundle IDs with their source manifest."))
        card, card_layout = self._card("Export Bundle")
        self.export_status_label = QLabel("No result bundle selected", objectName="statisticsMuted")
        card_layout.addWidget(self.export_status_label)
        self.export_button = QPushButton("Export Bundle", objectName="PrimaryButton")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._export_requested)
        card_layout.addWidget(self.export_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def switch_sub_page(self, index: int) -> None:
        if not 0 <= index < len(self._pages):
            return
        self.stack.setCurrentIndex(index)
        for position, button in enumerate(self.nav_buttons):
            button.setChecked(position == index)

    def get_secondary_tabs_config(self) -> list[tuple[str, str]]:
        return [
            ("Analysis Dataset", "Ready"),
            ("Scope & Measures", "Dataset required" if self._dataset is None else "Ready"),
            ("Dataset Preview", "Compiler required"),
            ("Export Center", "Dataset export required"),
        ]

    def set_participants(self, participants) -> None:
        values = tuple(participants)
        self.participant_combo.blockSignals(True)
        self.participant_combo.clear()
        for participant in values:
            self.participant_combo.addItem(participant.display_name, participant.participant_id)
        self.participant_combo.blockSignals(False)
        self.page9_participant_combo.blockSignals(True)
        self.page9_participant_combo.clear()
        for participant in values:
            self.page9_participant_combo.addItem(participant.display_name, participant.participant_id)
        self.page9_participant_combo.blockSignals(False)
        if values:
            # Page9 loads the complete project recording catalog.  Do not
            # emit the legacy participant-scoped reload here, otherwise the
            # project-wide source list is immediately replaced by one
            # participant's rows during project bootstrap.
            self.page9_participant_combo.setCurrentIndex(self.participant_combo.currentIndex())
        self._update_create_enabled()

    def set_project_id(self, project_id: str | None, project_name: str | None = None) -> None:
        next_project_id = str(project_id or "")
        next_project_name = str(project_name or "").strip() or None
        self._project_name = next_project_name
        changed = next_project_id != self._project_id
        if changed:
            self._current_recipe = None
            self._saved = False
            self._recipe_sha256 = ""
            self._validation_sha256 = ""
            self._validation_error_count = 0
            self._validation = None
            self._group_compatibility = None
            self._page9_epoch_factor_source_ready = False
            self._page9_epoch_factor_definitions = ()
            self._page9_epoch_label_bindings = ()
            self._page9_epoch_label_display_names = {}
            self._page9_factor_level_display_names = {}
            self._page9_aoi_display_names = {}
            self._page9_factor_assignment_names = {}
            self._page9_factor_assignments_by_recording = {}
            self._page9_factor_inferences = ()
            self._page9_analysis_spec = None
            self._page9_dataset_spec = None
            self._page9_builder_group_touched = False
            self._page9_builder_unit_touched = False
            self._page9_preview_requested = False
            self._page9_scope_collapsed = False
            self._page9_sources = ()
            self._page9_pending_recordings = ()
            self._page9_sources_loaded = False
            self._page9_sources_loading = False
            self._dataset_export_receipts = ()
            self.page9_inclusion_search.clear()
            self.page9_inclusion_search.setVisible(True)
            self.page9_inclusion_table.setVisible(True)
            self.page9_pager_label.setVisible(True)
            self.page9_scope_toggle_button.setText("收起列表")
            self.page9_inclusion_table.blockSignals(True)
            self.page9_inclusion_table.setRowCount(0)
            self.page9_inclusion_table.blockSignals(False)
            self.source_table.model().set_sources(())
            self._set_page9_aoi_display_names(())
            self._refresh_page9_v2_catalog()
            self.factor_mapping_editor.set_factor_definitions(())
            self._refresh_page9_factor_summary()
            self.set_dataset(None)
        self._project_id = next_project_id
        if changed:
            self._load_custom_metric_sets()
            self._refresh_preset_combo()
        if changed and next_project_id:
            self.begin_recording_sources_loading()
        elif changed:
            self.page9_scope_summary.setText("请先打开一个项目")
            self.page9_pager_label.setText("—")
            self.page9_inclusion_count.setText("0 / 0 已纳入")
            self._update_source_refresh_button()
        self._update_create_enabled()

    def begin_recording_sources_loading(self) -> None:
        """Show the project-source loading state without blocking the page."""

        if not self._project_id:
            return
        self._page9_sources_loading = True
        self._update_source_refresh_button()
        if self._page9_sources_loaded:
            self.page9_scope_summary.setText(
                f"项目共 {len(self._page9_sources)} 条记录 · 正在刷新来源"
            )
            self.page9_pager_label.setText("正在刷新记录来源状态…")
        else:
            self.page9_scope_summary.setText("正在检查项目记录的统计来源…")
            self.page9_inclusion_count.setText("来源检查中")
            self.page9_pager_label.setText("正在读取记录来源状态…")
        self.page9_select_all_button.setEnabled(False)
        if not self._page9_sources_loaded and self._page9_pending_recordings:
            self.set_recordings_pending(self._page9_pending_recordings)

    def _update_source_refresh_button(self) -> None:
        button = self.page9_source_refresh_button
        loading = self._page9_sources_loading
        button.setText("刷新中…" if loading else "刷新")
        button.setEnabled(bool(self._project_id) and not loading)
        button.setToolTip(
            "正在读取项目记录的统计来源…"
            if loading
            else "重新读取项目记录的统计来源"
        )

    def set_recordings_pending(self, recordings) -> None:
        """Render the lightweight project catalog while source checks run.

        These rows are intentionally not selectable. Eligibility is still
        determined only by the completed statistics-source projection.
        """

        if self._page9_sources_loaded:
            return
        values = tuple(recordings or ())
        self._page9_pending_recordings = values
        self._page9_sources_loading = True
        self._update_source_refresh_button()
        self.page9_inclusion_table.blockSignals(True)
        self.page9_inclusion_table.setRowCount(0)
        for recording in values:
            recording_id = str(getattr(recording, "recording_id", "") or "").strip()
            participant_id = str(getattr(recording, "participant_id", "") or "").strip()
            display_label = participant_id or recording_id or "未知记录"
            row = self.page9_inclusion_table.rowCount()
            self.page9_inclusion_table.insertRow(row)
            cells = (
                display_label,
                "读取中",
                "检查中",
                "—",
                "—",
                "正在核对眼动、AOI 映射和 Epoch 来源",
                "",
            )
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setFlags(
                    item.flags()
                    & ~Qt.ItemFlag.ItemIsEnabled
                    & ~Qt.ItemFlag.ItemIsSelectable
                    & ~Qt.ItemFlag.ItemIsUserCheckable
                )
                item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_MUTED)))
                item.setBackground(QBrush(QColor("#F6F3EC")))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, recording_id)
                    item.setToolTip(f"{display_label}\nID: {recording_id}\n来源资格检查中")
                self.page9_inclusion_table.setItem(row, column, item)
        self.page9_inclusion_table.blockSignals(False)
        self.page9_inclusion_count.setText(f"检查中 / {len(values)} 条")
        self.page9_scope_summary.setText(
            f"项目共 {len(values)} 条记录 · 正在检查纳入资格"
        )
        self.page9_pager_label.setText(
            f"{len(values)} 条记录 · 来源检查中…"
            if values
            else "正在读取项目记录…"
        )
        self.page9_select_all_button.setEnabled(False)
        self._resize_page9_inclusion_table()
        self._page9_filter_rows(self.page9_inclusion_search.text())

    def set_recording_sources_error(self, message: str) -> None:
        """Expose a retry state if the project-source scan cannot complete."""

        was_loaded = self._page9_sources_loaded
        self._page9_sources_loading = False
        detail = str(message or "未知错误").strip()
        self._update_source_refresh_button()
        if was_loaded:
            self.page9_select_all_button.setEnabled(
                any(
                    self._page9_source_selection_state(source)[0]
                    for source in self._page9_sources
                )
            )
            self.page9_scope_summary.setText(
                f"项目共 {len(self._page9_sources)} 条记录 · 刷新失败，保留上次目录"
            )
            self.page9_pager_label.setText("来源刷新失败 · 保留上次结果")
            self.page9_source_refresh_button.setToolTip(
                f"刷新失败：{detail}。点击重新读取项目记录的统计来源。"
            )
            return
        self.page9_scope_summary.setText("项目记录来源检查失败")
        self.page9_inclusion_count.setText("检查失败")
        self.page9_pager_label.setText("来源检查失败 · 可重试")
        self.page9_select_all_button.setEnabled(False)
        for row in range(self.page9_inclusion_table.rowCount()):
            for column, value in (
                (1, "未完成"),
                (2, "检查失败"),
                (5, "点击“重试”重新读取统计来源"),
            ):
                item = self.page9_inclusion_table.item(row, column)
                if item is not None:
                    item.setText(value)
                    item.setToolTip(detail)

    @Slot(str, object)
    def recording_sources_task_failed(self, task_id: str, error) -> None:
        """Handle failures from the project-source task only."""

        if not str(task_id or "").startswith("statistics_sources_") or not str(
            task_id or ""
        ).endswith("_project"):
            return
        message = getattr(error, "message", str(error))
        self.set_recording_sources_error(message)

    def set_sources(self, sources) -> None:
        values = tuple(sources)
        self._page9_sources_loaded = True
        self._page9_sources_loading = False
        self._page9_pending_recordings = ()
        self._update_source_refresh_button()
        self._page9_sources = values
        self._set_page9_aoi_display_names(values)
        self._set_page9_epoch_factor_summary(values)
        self._refresh_page9_v2_catalog()
        self.source_table.model().set_sources(values)
        self._refresh_source_row_selectors()
        selected_ids = {
            source.recording_id
            for source in self.source_table.model().selected_sources()
        }
        self.page9_inclusion_table.blockSignals(True)
        self.page9_inclusion_table.setRowCount(0)
        # Display order only: includable rows first, catalog order kept within
        # each group.  Selection is keyed by recording_id, so it is unaffected.
        for source in self._page9_table_order(values):
            row = self.page9_inclusion_table.rowCount()
            self.page9_inclusion_table.insertRow(row)
            selectable, reason = self._page9_source_selection_state(source)
            epoch_v2 = getattr(source, "epoch_v2", None)
            event = tuple(getattr(source, "event_candidates", ()))
            recording_id = str(getattr(source, "recording_id", "—"))
            display_label = str(getattr(source, "display_label", "") or recording_id)
            active_source_id = str(
                getattr(source, "active_analysis_source_id", "original_scene")
                or "original_scene"
            )
            active_source = next(
                (
                    candidate
                    for candidate in tuple(getattr(source, "analysis_sources", ()) or ())
                    if str(getattr(candidate, "source_id", "") or "") == active_source_id
                ),
                None,
            )
            source_label = analysis_source_display_name(
                active_source,
                source_id=active_source_id,
                source_kind=getattr(source, "active_analysis_source_kind", "original_scene"),
                original_label="原始视频+原厂事件",
            )
            cells = (
                display_label,
                source_label,
                "可纳入" if selectable else "不可纳入",
                "眼动 ✓" if event else "眼动 —",
                "Epoch ✓"
                if epoch_v2 is not None
                and bool(getattr(epoch_v2, "finalized", False))
                and bool(getattr(epoch_v2, "revision_id", ""))
                else "Epoch —",
                "—" if selectable else reason,
                "",
            )
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setData(Qt.ItemDataRole.UserRole, recording_id)
                    item.setToolTip(
                        f"{display_label}\nID: {recording_id}"
                        + (f"\n{reason}" if reason else "")
                    )
                    item.setCheckState(
                        Qt.CheckState.Checked
                        if source.recording_id in selected_ids
                        else Qt.CheckState.Unchecked
                    )
                elif column == 1:
                    item.setToolTip(
                        analysis_source_tooltip(active_source)
                        if active_source is not None
                        else f"数据源 ID：{active_source_id}"
                    )
                elif column == 5 and reason:
                    item.setToolTip(reason)
                if not selectable:
                    item.setFlags(
                        item.flags()
                        & ~Qt.ItemFlag.ItemIsEnabled
                        & ~Qt.ItemFlag.ItemIsSelectable
                        & ~Qt.ItemFlag.ItemIsUserCheckable
                    )
                    item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_MUTED)))
                    item.setBackground(QBrush(QColor("#F6F3EC")))
                    item.setToolTip(reason or "当前 recording 尚未满足统计数据源要求")
                elif column == 2:
                    item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_ACCENT)))
                self.page9_inclusion_table.setItem(row, column, item)
        self.page9_inclusion_table.blockSignals(False)
        self._resize_page9_inclusion_table()
        self._update_page9_inclusion_count()
        self.source_recording_combo.blockSignals(True)
        self.source_recording_combo.clear()
        for source in values:
            recording_id = str(getattr(source, "recording_id", ""))
            display_label = str(getattr(source, "display_label", "") or recording_id)
            self.source_recording_combo.addItem(display_label, recording_id)
            self.source_recording_combo.setItemData(
                self.source_recording_combo.count() - 1,
                f"{display_label} · {recording_id}",
                Qt.ItemDataRole.ToolTipRole,
            )
        self.source_recording_combo.blockSignals(False)
        if values:
            self.source_recording_combo.setCurrentIndex(0)
            self._source_editor_changed(0)
        self._source_selection_changed()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()
        self._refresh_selection_summary()

    def _page9_table_order(self, sources) -> tuple:
        """Sort key for the step 1 table only: includable recordings first."""

        return tuple(
            sorted(
                sources,
                key=lambda source: 0 if self._page9_source_selection_state(source)[0] else 1,
            )
        )

    @staticmethod
    def _page9_source_selection_state(source) -> tuple[bool, str]:
        """Return the adapter-authoritative inclusion state and explanation.

        The reason comes from the adapter's readiness projection so the record
        list, the source table and the backend cannot disagree; the local
        fallback only serves hosts whose adapter predates that field.
        """

        status = str(getattr(source, "status", "") or "").upper()
        readiness_reason = str(getattr(source, "readiness_reason", "") or "").strip()
        if status == "READY":
            if not bool(getattr(source, "aoi_ready", True)):
                # AOI readiness is a hint, not an inclusion blocker: overall
                # event metrics must work without a finished AOI review.
                return True, readiness_reason or "AOI mapping 尚未审核；整体事件指标不受影响"
            return True, ""
        if readiness_reason:
            return False, readiness_reason
        reasons: list[str] = []
        if status:
            reasons.append(f"来源状态：{status}")
        else:
            reasons.append("来源状态未知")
        if not tuple(getattr(source, "event_candidates", ()) or ()):
            reasons.append("缺少已完成的 Gaze/Event 来源")
        epoch_v2 = getattr(source, "epoch_v2", None)
        if (
            epoch_v2 is None
            or not bool(getattr(epoch_v2, "finalized", False))
            or not bool(getattr(epoch_v2, "revision_id", ""))
        ):
            reasons.append("缺少已确认的 V2 Epoch section revision")
        aoi = getattr(source, "aoi_mapping", None)
        if aoi is None:
            reasons.append("缺少 AOI mapping")
        elif str(getattr(aoi, "status", "") or "").upper() != "VERIFIED":
            reasons.append("AOI mapping 尚未审核通过")
        elif not bool(getattr(aoi, "approved_for_statistics", False)):
            reasons.append("AOI mapping 尚未批准用于统计")
        return False, "；".join(reasons)

    def set_metric_catalog(self, metrics) -> None:
        values = tuple(metrics)
        selected_before = self._selected_page9_metric_ids()
        self._page9_metrics = values
        self._page9_measure_registry = build_measure_registry(values)
        self.metric_catalog_widget.set_catalog(values)
        for index in reversed(range(self.page9_metric_grid.count())):
            item = self.page9_metric_grid.takeAt(index)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._page9_metric_checkboxes.clear()
        self._page9_metric_category_by_id.clear()
        self._page9_metric_category_headers.clear()
        self._page9_metric_base_labels = {}
        self.individual_metric_combo.clear()
        current_category = None
        aoi_split = self._page9_aoi_split()
        for metric in values:
            if page9_metric_hidden_from_picker(str(getattr(metric, "metric_id", ""))):
                continue
            category_key = str(getattr(metric, "category", "其他") or "其他").strip()
            category_label = self._page9_metric_category_label(category_key)
            if category_key != current_category:
                heading = QLabel(category_label, objectName="page9MetricCategoryTitle")
                heading.setProperty("metricCategory", category_key)
                self.page9_metric_grid.addWidget(heading)
                self._page9_metric_category_headers[category_key] = heading
                current_category = category_key
            if metric.availability:
                self.individual_metric_combo.addItem(
                    f"{self._page9_metric_label(metric)} ({metric.unit})", metric.metric_id
                )
            unit = self._page9_metric_unit_label(str(getattr(metric, "unit", "") or ""))
            base_label = (
                f"{self._page9_metric_label(metric)} · {unit}"
                if unit
                else self._page9_metric_label(metric)
            )
            state, reason = _page9_metric_picker_state(metric, aoi_split=aoi_split)
            self._page9_metric_base_labels[metric.metric_id] = base_label
            checkbox = _Page9MetricOptionCheckBox(_page9_tagged_label(base_label, state))
            checkbox.setObjectName("page9MetricOption")
            checkbox.setProperty("metricId", metric.metric_id)
            checkbox.setProperty("metricState", state)
            checkbox.setEnabled(state == PAGE9_METRIC_AVAILABLE)
            checkbox.setToolTip(
                f"{html_escape(base_label)}<br>"
                + _page9_metric_picker_tooltip(metric, state, reason)
            )
            checkbox.stateChanged.connect(self._page9_metric_changed)
            self.page9_metric_grid.addWidget(checkbox)
            self._page9_metric_checkboxes[metric.metric_id] = checkbox
            self._page9_metric_category_by_id[metric.metric_id] = category_key
        self.page9_metric_grid.addStretch(1)
        self.individual_metric_combo.setCurrentIndex(-1)
        self._page9_filter_metrics(self.page9_metric_search.text())
        has_available_metric = any(
            bool(getattr(metric, "availability", True)) for metric in values
        )
        self.page9_metric_select_button.setEnabled(has_available_metric)
        self.page9_metric_select_button.setToolTip(
            "打开分类列表，选择要用于统计分析的因变量"
            if has_available_metric
            else "当前项目没有可用的因变量目录"
        )
        # Preserve a user's draft selection when the source-aware catalog is
        # re-projected after recording loading.  Metrics that are no longer
        # available are intentionally dropped and will be reported by the
        # backend validation rather than silently calculated.
        available_ids = {
            str(getattr(metric, "metric_id", ""))
            for metric in values
            if _page9_metric_picker_state(metric, aoi_split=aoi_split)[0] == PAGE9_METRIC_AVAILABLE
        }
        self._apply_page9_metric_selection(
            tuple(metric_id for metric_id in selected_before if metric_id in available_ids)
        )
        self._update_page9_metric_count()
        self._refresh_page9_formula()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()

    _PAGE9_PRESET_DISPLAY_NAMES = {
        "fixation_descriptives": "注视描述统计 (Fixation descriptives)",
        "aoi_engagement_by_epoch": "Epoch AOI 参与度 (AOI engagement by Epoch)",
        "custom_recipe": "自定义 recipe",
        "data_quality_overview": "数据质量概览 (Data quality overview)",
    }

    def _project_custom_metric_sets_file(self, project_id: str | None = None) -> Path | None:
        pid = str(project_id or self._project_id or "").strip()
        if not pid:
            return None
        project_dir = self._resolve_project_dir(pid)
        if project_dir is not None:
            return project_dir / "derived" / "statistics" / "custom_metric_sets.json"
        return None

    def _resolve_project_dir(self, project_id: str) -> Path | None:
        pid = str(project_id or "").strip()
        if not pid:
            return None
        controller = getattr(self, "_statistics_controller", None)
        if controller is not None:
            port = getattr(controller, "port", None)
            engine = getattr(port, "_engine", None)
            store = getattr(engine, "store", None)
            if store is not None and hasattr(store, "project_path"):
                try:
                    p = store.project_path(pid)
                    if p and Path(p).is_dir():
                        return Path(p)
                except Exception:
                    pass
        for base in (Path("projects/projects"), Path("projects"), Path(".")):
            if not base.is_dir():
                continue
            try:
                from headgaze_v01.infrastructure.filesystem_store import FilesystemStore
                fs = FilesystemStore(base.resolve())
                p = fs.project_path(pid)
                if p and Path(p).is_dir():
                    return Path(p)
            except Exception:
                pass
        for root in (Path("projects"), Path(".")):
            if not root.is_dir():
                continue
            for p in root.rglob(pid):
                if p.is_dir():
                    return p
        return None

    def _load_custom_metric_sets(self) -> list[dict[str, Any]]:
        pid = str(self._project_id or "").strip()
        file_path = self._project_custom_metric_sets_file(pid)
        if file_path is not None and file_path.exists():
            try:
                data = json.loads(file_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._custom_metric_sets_by_project[pid] = data
                    return data
            except Exception:
                pass
        return self._custom_metric_sets_by_project.get(pid, [])

    def _get_custom_metric_sets(self) -> list[dict[str, Any]]:
        pid = str(self._project_id or "").strip()
        return self._custom_metric_sets_by_project.get(pid, [])

    def _save_custom_metric_set(self, name: str, metric_ids: Sequence[str]) -> None:
        pid = str(self._project_id or "").strip()
        sets = list(self._get_custom_metric_sets())
        existing = next((item for item in sets if item.get("name") == name), None)
        if existing is not None:
            existing["metric_ids"] = list(metric_ids)
        else:
            sets.append({"name": name, "metric_ids": list(metric_ids)})
        self._custom_metric_sets_by_project[pid] = sets
        self._custom_metric_sets_persist_error = None

        file_path = self._project_custom_metric_sets_file(pid)
        if file_path is not None:
            try:
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(
                    json.dumps(sets, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as error:
                # The in-memory set stays applied for this session; only the
                # project-file write failed, so the loss is deferred to the
                # next start and must be attributable.
                self._custom_metric_sets_persist_error = f"{type(error).__name__}: {error}"
                log_event(
                    "custom_metric_sets.persist_failed",
                    "Custom metric set could not be written to the project",
                    level="ERROR",
                    exc=error,
                    project_id=pid,
                    metric_set_name=name,
                    operation="save",
                    file_path=str(file_path),
                )

    def _delete_custom_metric_set(self, name: str) -> None:
        pid = str(self._project_id or "").strip()
        current_sets = list(self._get_custom_metric_sets())
        updated_sets = [item for item in current_sets if item.get("name") != name]
        self._custom_metric_sets_by_project[pid] = updated_sets
        self._custom_metric_sets_persist_error = None

        file_path = self._project_custom_metric_sets_file(pid)
        if file_path is not None:
            try:
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(
                    json.dumps(updated_sets, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as error:
                # The in-memory removal stays applied for this session; the
                # set will reappear after the next start because the project
                # file still carries it.
                self._custom_metric_sets_persist_error = f"{type(error).__name__}: {error}"
                log_event(
                    "custom_metric_sets.persist_failed",
                    "Custom metric set deletion could not be written to the project",
                    level="ERROR",
                    exc=error,
                    project_id=pid,
                    metric_set_name=name,
                    operation="delete",
                    file_path=str(file_path),
                )
                # Reuse the existing preset status label: the delete flow has
                # no competing status text, unlike the save dialog flow.
                self.page9_preset_status.setText(
                    f"自定义指标集“{name}”已从当前会话移除，但写入项目失败：{error}"
                )

        current_data = self.page9_preset_combo.currentData()
        if current_data == f"custom_set:{name}":
            valid_presets = [
                p for p in self._page9_presets if getattr(p, "preset_id", "") != "custom_recipe"
            ]
            target_data = (
                valid_presets[0].preset_id
                if valid_presets
                else None
            )
        else:
            target_data = current_data

        self._refresh_preset_combo(select_data=target_data)

    def _on_delete_custom_set_clicked(self, row: int) -> None:
        self.page9_preset_combo.hidePopup()
        item_data = str(self.page9_preset_combo.itemData(row) or "").strip()
        if not item_data.startswith("custom_set:"):
            return
        set_name = item_data[len("custom_set:"):]
        label = str(self.page9_preset_combo.itemText(row) or "").strip()
        display_title = label.lstrip("★ ").strip() or set_name

        box = QMessageBox(self)
        box.setWindowTitle("确认删除")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"确认删除该自定义指标集吗？\n\n{display_title}")
        box.setInformativeText("删除后将从当前项目中移除该指标集配置，此操作不可撤销。")
        confirm_btn = box.addButton("确认删除", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        if is_analysis_light_widget(self):
            box.setProperty("analysisLightTheme", True)
        box.exec()

        if box.clickedButton() == confirm_btn:
            self._delete_custom_metric_set(set_name)

    def _refresh_preset_combo(self, select_data: str | None = None) -> None:
        current_data = select_data or (
            self.page9_preset_combo.currentData() if self.page9_preset_combo.count() else None
        )
        if current_data == "action:create_custom_set":
            current_data = None
        self._preset_combo_updating = True
        self.page9_preset_combo.blockSignals(True)
        self.page9_preset_combo.clear()

        preset_colors = ("#4D86F7", "#8065F4", "#2ABB8B", "#F59E0B")

        for preset in self._page9_presets:
            p_id = preset.preset_id
            if p_id == "custom_recipe":
                continue
            name = self._PAGE9_PRESET_DISPLAY_NAMES.get(p_id, getattr(preset, "display_name", p_id))
            if not getattr(preset, "availability", True):
                name = f"{name}（Unavailable）"
            idx = self.page9_preset_combo.add_colored_item(
                name,
                p_id,
                preset_colors[self.page9_preset_combo.count() % len(preset_colors)]
                if getattr(preset, "availability", True)
                else "#AAB4C2",
            )
            self.page9_preset_combo.setItemData(
                idx, getattr(preset, "description", ""), Qt.ItemDataRole.ToolTipRole
            )

        custom_sets = self._get_custom_metric_sets()
        for cs in custom_sets:
            cs_name = cs.get("name", "未命名指标集")
            metric_ids = cs.get("metric_ids", [])
            idx = self.page9_preset_combo.add_colored_item(
                f"★ {cs_name}",
                f"custom_set:{cs_name}",
                "#10B981",
            )
            self.page9_preset_combo.setItemData(
                idx,
                f"自定义指标集：{cs_name}\n包含 {len(metric_ids)} 项指标",
                Qt.ItemDataRole.ToolTipRole,
            )

        action_idx = self.page9_preset_combo.add_colored_item(
            "＋ 自定义指标集...",
            "action:create_custom_set",
            "#64748B",
        )
        self.page9_preset_combo.setItemData(
            action_idx,
            "选择指标并保存为新的自定义指标集",
            Qt.ItemDataRole.ToolTipRole,
        )

        target_index = -1
        if current_data:
            target_index = self.page9_preset_combo.findData(current_data)
        if (target_index < 0 or self.page9_preset_combo.itemData(target_index) == "action:create_custom_set") and self.page9_preset_combo.count() > 1:
            target_index = 0
        if target_index >= 0 and self.page9_preset_combo.itemData(target_index) != "action:create_custom_set":
            self.page9_preset_combo.setCurrentIndex(target_index)
            self._last_selected_preset_data = self.page9_preset_combo.itemData(target_index)
        else:
            target_index = -1

        self.page9_preset_combo.blockSignals(False)
        self._preset_combo_updating = False
        if target_index >= 0:
            self._page9_preset_changed(target_index)

    def _revert_preset_combo(self) -> None:
        last = getattr(self, "_last_selected_preset_data", None)
        if last is not None:
            idx = self.page9_preset_combo.findData(last)
            if idx >= 0:
                self._preset_combo_updating = True
                self.page9_preset_combo.setCurrentIndex(idx)
                self._preset_combo_updating = False
                return
        if self.page9_preset_combo.count() > 0:
            self._preset_combo_updating = True
            self.page9_preset_combo.setCurrentIndex(0)
            self._preset_combo_updating = False

    def _open_custom_metric_set_dialog(self) -> None:
        dialog = _Page9CustomMetricSetDialog(
            metrics=self._page9_metrics,
            selected_ids=self._selected_page9_metric_ids(),
            parent=self,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            name = dialog.custom_set_name()
            metric_ids = dialog.selected_metric_ids()
            self._save_custom_metric_set(name, metric_ids)
            self._refresh_preset_combo(select_data=f"custom_set:{name}")
            self._apply_page9_metric_selection(metric_ids)
            self._last_selected_preset_data = f"custom_set:{name}"
            persist_error = getattr(self, "_custom_metric_sets_persist_error", None)
            self._custom_metric_sets_persist_error = None
            if persist_error is None:
                self.page9_preset_status.setText(f"自定义指标集：{name} · 已保存并应用")
            else:
                # The set stays applied in memory for this session; without
                # this hint the failed project write would look successful.
                self.page9_preset_status.setText(
                    f"自定义指标集：{name} · 已应用当前会话，但写入项目失败：{persist_error}"
                )
        else:
            self._revert_preset_combo()

    def set_preset_catalog(self, presets) -> None:
        self._page9_presets = tuple(presets)
        self._refresh_preset_combo()
        if self.page9_preset_combo.count() > 0 and self.page9_preset_combo.currentIndex() >= 0:
            self._page9_preset_changed(self.page9_preset_combo.currentIndex())

    def set_recipe(self, recipe) -> None:
        recipe = getattr(recipe, "recipe", recipe)
        self._current_recipe = recipe
        self._saved = True
        self._recipe_sha256 = recipe.recipe_sha256
        self._validation_sha256 = ""
        self._validation_error_count = 0
        self.factor_mapping_editor.set_factor_definitions(recipe.factor_definitions, recipe.label_bindings)
        self.factor_mapping_editor.set_policies(recipe.epoch_assignment_policy, recipe.aoi_assignment_policy)
        if self._page9_epoch_factor_source_ready:
            self.factor_mapping_editor.set_factor_definitions(
                self._page9_epoch_factor_definitions,
                self._page9_epoch_label_bindings,
            )
        if getattr(recipe, "feature_ids", ()):
            self._apply_page9_metric_selection(getattr(recipe, "feature_ids", ()))
        dimensions = tuple(getattr(recipe, "dimensions", ()) or ())
        unit = (
            "RECORDING_FACTOR"
            if "recording" in dimensions and "subject" not in dimensions
            else "EVENT"
            if "event" in dimensions
            else "SUBJECT_FACTOR_AOI"
            if "aoi" in dimensions
            else "SUBJECT_FACTOR"
        )
        unit_index = self.page9_builder_unit_combo.findData(unit)
        if unit_index >= 0:
            self.page9_builder_unit_combo.blockSignals(True)
            self.page9_builder_unit_combo.setCurrentIndex(unit_index)
            self.page9_builder_unit_combo.blockSignals(False)
        threshold = getattr(recipe, "filters", {}).get("min_valid_gaze_ratio")
        threshold_index = self.page9_builder_validity_combo.findData(threshold)
        if threshold_index >= 0:
            self.page9_builder_validity_combo.blockSignals(True)
            self.page9_builder_validity_combo.setCurrentIndex(threshold_index)
            self.page9_builder_validity_combo.blockSignals(False)
        # Export target/representation/file format are request-time state and
        # intentionally are not restored from the immutable recipe.  Loading
        # an old recipe must not silently overwrite the user's current export
        # profile.
        self.validation_label.setText("Recipe saved. Validate before creating the dataset.")
        self._refresh_page9_factor_summary()
        self._refresh_page9_formula()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()
        self._update_create_enabled()
        self._page9_continue_preview_pipeline_after_save()

    def _page9_recipe_save_succeeded(self, recipe) -> None:
        """Accept the backend's canonical hash for this exact save response.

        Saving a follow-up revision can add its parent revision and recompute
        the recipe hash. That expected normalization must not be confused with
        an unrelated recipe loaded while the preview pipeline is saving.
        Recipe load callbacks still go directly through ``set_recipe`` and
        retain the stale-response guard.
        """

        saved_recipe = getattr(recipe, "recipe", recipe)
        requested = self._current_recipe
        same_request = bool(
            requested is not None
            and str(getattr(saved_recipe, "recipe_id", "") or "")
            == str(getattr(requested, "recipe_id", "") or "")
            and str(getattr(saved_recipe, "revision_id", "") or "")
            == str(getattr(requested, "revision_id", "") or "")
        )
        if self._page9_preview_pipeline_stage == "saving" and same_request:
            self._page9_pipeline_recipe_sha256 = str(
                getattr(saved_recipe, "recipe_sha256", "") or ""
            )
        self.set_recipe(recipe)

    def set_recipe_state(self, *, saved: bool, recipe_sha256: str, validation_sha256: str, error_count: int) -> None:
        self._saved = saved
        self._recipe_sha256 = recipe_sha256
        self._validation_sha256 = validation_sha256
        self._validation_error_count = error_count
        self._update_create_enabled()

    def set_validation(self, validation) -> None:
        self._validation = validation
        self._validation_sha256 = validation.validated_recipe_sha256
        self._validation_error_count = validation.error_count
        self.validation_label.setText(f"{validation.status} · {validation.error_count} errors · {validation.warning_count} warnings")
        self.validation_table.set_findings(validation.findings)
        self._render_page9_validation_findings(validation)
        self._update_create_enabled()
        if hasattr(self, "page9_preflight_card"):
            self._refresh_page9_preflight_presentation()
        self._page9_continue_preview_pipeline_after_validation()

    def set_dataset(self, dataset) -> None:
        dataset = getattr(dataset, "dataset", dataset)
        self._clear_page9_result_state()
        self._dataset = dataset
        self._dataset_summary = None
        self._dataset_readiness = None
        self._dataset_preview = None
        self.individual_provenance.set_dataset(dataset)
        self.compute_individual_button.setEnabled(False)
        # A materialised dataset is the hand-off point for external
        # statistics software.  Never enable the legacy in-app compute path.
        self.page9_run_analysis_button.setEnabled(False)
        if dataset is None:
            self._page9_set_legacy_dataset_state(False)
            self.page9_subjects_value.setText("—")
            self.page9_recordings_value.setText("—")
            self.page9_observations_value.setText("—")
            self.page9_excluded_value.setText("—")
            self.page9_missing_value.setText("—")
            self.page9_analysis_summary.setText("配置摘要\n指标：     —\n因子：     —\n粒度：     —\n数据集：   —")
            self._refresh_page9_export_receipt_status()
            self._refresh_page9_readiness_summary()
            if self._page9_preview_pipeline_stage == "materializing":
                self._page9_fail_preview_pipeline("数据集未能生成；请重试")
            return
        self.page9_subjects_value.setText(self._display_value(getattr(dataset, "participant_count", None)))
        self.page9_recordings_value.setText(self._display_value(getattr(dataset, "recording_count", None)))
        self.page9_observations_value.setText(self._format_count(getattr(dataset, "row_count", None)))
        self.page9_excluded_value.setText(self._format_count(getattr(dataset, "excluded_row_count", None)))
        self.page9_missing_value.setText(self._format_ratio(getattr(dataset, "missing_ratio", None)))
        is_legacy = str(getattr(dataset, "artifact_schema_version", "")) == "analysis-dataset/v2"
        self._page9_set_legacy_dataset_state(is_legacy)
        self.page9_analysis_summary.setText(
            "配置摘要\n"
            f"指标：     {self._page9_metric_summary_text()}\n"
            f"因子：     {self._factor_display_name()}\n"
            f"粒度：     {self._page9_dataset_dimension_text()}\n"
            f"数据集：   {getattr(dataset, 'dataset_id', '—')}"
        )
        self.page9_generate_preview_button.setEnabled(True)
        self.page9_generate_preview_button.setToolTip("加载已物化 canonical analysis dataset 的有界预览")
        self.page9_export_button.setEnabled(True)
        self.page9_export_button.setToolTip(
            "旧版 v2 仅可导出 Fully Long；重新生成 v3 后可导出 Analysis-ready / Psychology Wide"
            if is_legacy
            else "将 immutable analysis dataset 导出为 analysis-ready / Psychology Wide / Fully Long bundle"
        )
        na_suffix = self._page9_status_summary_suffix()
        self.page9_export_status.setText(
            "旧版 v2 数据集：仅可导出 Fully Long / Interchange；请重新生成 v3 分析数据集。"
            if is_legacy
            else f"数据集已生成；可加载预览或导出 analysis-ready / Psychology Wide 文件{na_suffix}"
        )
        if self.page9_step_stack.currentIndex() in {2, 3} and na_suffix:
            self.page9_footer_status.setText(
                f"数据集已生成{na_suffix}"
            )
        self._refresh_page9_export_receipt_status()
        self._refresh_page9_readiness_summary()
        self._refresh_page9_dictionary_drawer()
        self._page9_continue_preview_pipeline_after_materialization()

    def set_dataset_summary(self, summary) -> None:
        """Apply a persisted, path-free summary returned by the backend."""

        summary = getattr(summary, "summary", summary)
        if summary is None:
            return
        summary_project_id = str(getattr(summary, "project_id", "") or "")
        if self._project_id and summary_project_id and summary_project_id != self._project_id:
            return
        if self._dataset is not None and str(getattr(summary, "dataset_id", "")) != str(
            getattr(self._dataset, "dataset_id", "")
        ):
            return
        self._dataset_summary = summary
        if self._dataset is None:
            self.page9_generate_preview_button.setEnabled(bool(getattr(summary, "dataset_id", "")))
            self.page9_generate_preview_button.setToolTip("加载已物化 canonical analysis dataset 的有界预览")
            is_legacy = str(getattr(summary, "artifact_schema_version", "")) == "analysis-dataset/v2"
            self._page9_set_legacy_dataset_state(is_legacy)
            self.page9_export_button.setEnabled(bool(getattr(summary, "dataset_id", "")))
            self.page9_export_button.setToolTip(
                "旧版 v2 仅可导出 Fully Long；请重新生成 v3 分析数据集"
                if is_legacy
                else "将 immutable analysis dataset 导出为 analysis-ready / Psychology Wide / Fully Long bundle"
            )
            set_summary = getattr(self.individual_provenance, "set_summary", None)
            if callable(set_summary):
                set_summary(summary)
        for widget, value in (
            (self.page9_subjects_value, getattr(summary, "participant_count", None)),
            (self.page9_recordings_value, getattr(summary, "recording_count", None)),
            (self.page9_observations_value, getattr(summary, "row_count", None)),
            (self.page9_excluded_value, getattr(summary, "excluded_row_count", None)),
        ):
            widget.setText(self._format_count(value))
        self.page9_missing_value.setText(
            self._format_ratio(getattr(summary, "missing_ratio", None))
        )
        status = str(getattr(summary, "status", "READY") or "READY")
        self._page9_set_legacy_dataset_state(
            str(getattr(summary, "artifact_schema_version", "")) == "analysis-dataset/v2"
        )
        na_suffix = self._page9_status_summary_suffix()
        self.page9_export_status.setText(
            f"数据集状态：{status}；"
            + (
                "旧版 v2 仅支持 Fully Long，请重新生成 v3。"
                if str(getattr(summary, "artifact_schema_version", "")) == "analysis-dataset/v2"
                else f"可加载预览或导出 analysis-ready / Psychology Wide 文件{na_suffix}"
            )
        )
        if self.page9_step_stack.currentIndex() in {2, 3} and na_suffix:
            self.page9_footer_status.setText(
                f"数据集状态：{status}{na_suffix}"
            )
        self._refresh_page9_export_receipt_status()
        self._refresh_page9_readiness_summary()
        self._refresh_page9_dictionary_drawer()

    def set_dataset_summaries(self, summaries) -> None:
        """Select the newest persisted dataset after reopening a project.

        Only the path-free summary crosses the application boundary.  The
        selected ID is sufficient for subsequent preview/export requests.
        """

        values = tuple(summaries or ())
        if values:
            self.set_dataset_summary(values[0])

    def set_dataset_export_receipts(self, receipts) -> None:
        """Render the latest persisted receipt for the active dataset."""

        self._dataset_export_receipts = tuple(receipts or ())
        self._refresh_page9_export_receipt_status()

    def _page9_set_legacy_dataset_state(self, is_legacy: bool) -> None:
        """Expose the v2 compatibility boundary in the central Page9 UI."""

        legacy = bool(is_legacy)
        self._page9_legacy_dataset = legacy
        for value in ("analysis_ready", "psychology_wide"):
            index = self.page9_export_layout_combo.findData(value)
            item = self.page9_export_layout_combo.model().item(index) if index >= 0 else None
            if item is not None:
                item.setEnabled(not legacy)
        if hasattr(self, "page9_export_style_standard_btn"):
            self.page9_export_style_standard_btn.setEnabled(not legacy)
        if hasattr(self, "page9_export_style_wide_btn"):
            self.page9_export_style_wide_btn.setEnabled(not legacy)
        if legacy:
            index = self.page9_export_layout_combo.findData("fully_long")
            if index >= 0:
                self.page9_export_layout_combo.blockSignals(True)
                self.page9_export_layout_combo.setCurrentIndex(index)
                self.page9_export_layout_combo.blockSignals(False)
        self.page9_rebuild_action_button.setVisible(legacy)
        self.page9_rebuild_action_button.setEnabled(legacy)
        self.page9_export_layout_combo.setToolTip(
            "旧版 v2 数据集不再支持导出；请点击「重新生成 v3 分析数据集」后导出 SPSS 宽表或长表。"
            if legacy
            else "SPSS 宽表：每个被试一行；长表：每条记录 × 水平（× AOI）一行。"
        )

    def _page9_rebuild_requested(self) -> None:
        """Start a fresh immutable v3 materialisation from the saved recipe."""

        if self._current_recipe is None:
            self.page9_export_status.setText(
                "请先加载该数据集对应的 recipe；旧版 v2 不会被原地修改。"
            )
            return
        self.page9_last_run_label.setText("◷ 正在从保存的 recipe 重新生成 v3 数据集…")
        self._create_requested()

    def _refresh_page9_export_receipt_status(self) -> None:
        values = tuple(self._dataset_export_receipts or ())
        if not values:
            return
        active_dataset_id = self._active_dataset_id()
        matching = tuple(
            item
            for item in values
            if not active_dataset_id
            or str(getattr(item, "dataset_id", "")) == active_dataset_id
        )
        if not matching:
            return
        receipt = matching[0]
        export_id = self._display_value(getattr(receipt, "export_id", None))
        output_directory = self._display_value(getattr(receipt, "output_directory", None))
        self.page9_export_status.setText(f"最近导出：{export_id}\n{output_directory}")
        self.export_status_label.setText(f"Export {export_id} ready · {output_directory}")

    def _page9_not_applicable_count(self, rows: tuple = ()) -> int:
        """Return the count of NOT_APPLICABLE cells from dataset/summary or preview rows."""

        for source in (self._dataset, self._dataset_summary):
            if source is None:
                continue
            count = getattr(source, "not_applicable_count", None)
            if count is not None and int(count or 0) > 0:
                return int(count)
        preview_rows = rows or tuple(getattr(self._dataset_preview, "rows", ()) or ())
        row_na = 0
        for raw in preview_rows:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("value_status") or "").strip().upper() == "NOT_APPLICABLE":
                row_na += 1
                continue
            if str(raw.get("cell_status") or "").strip().lower() == "not_applicable":
                row_na += 1
                continue
            for key, val in raw.items():
                if (
                    str(key).endswith("_status")
                    and str(val or "").strip().upper() == "NOT_APPLICABLE"
                ) or str(val or "").strip().upper() == "NOT_APPLICABLE":
                    row_na += 1
                    break
        return row_na

    def _page9_status_summary_suffix(self, rows: tuple = ()) -> str:
        """Return a concise status suffix for NOT_APPLICABLE cells when present."""

        na_count = self._page9_not_applicable_count(rows)
        if na_count > 0:
            return f" · 含 {na_count} 个 NOT_APPLICABLE（不适用）单元"
        return ""

    def _toggle_page9_dictionary_drawer(self) -> None:
        """Toggle the inline variable dictionary drawer in Step 4."""

        expanded = self.page9_dictionary_drawer.isHidden()
        if expanded:
            self._refresh_page9_dictionary_drawer()
        self.page9_dictionary_drawer.setVisible(expanded)
        self.page9_dictionary_toggle_button.setText(
            "收起变量字典与代码对应 ⌃" if expanded else "查看变量字典与代码对应 ⌄"
        )

    def _refresh_page9_dictionary_drawer(self) -> None:
        """Populate the inline variable dictionary table from preview metadata or planned design."""

        if not hasattr(self, "page9_dictionary_table"):
            return
        metadata = list(getattr(self._dataset_preview, "column_metadata", ()) or ())
        factors = self._page9_visible_factor_definitions()
        factor_names = {
            str(getattr(f, "factor_id", "") or ""): str(
                getattr(f, "display_name", "") or getattr(f, "factor_id", "") or ""
            )
            for f in factors
        }
        level_names = {
            (
                str(getattr(f, "factor_id", "") or ""),
                str(getattr(lvl, "level_id", "") or ""),
            ): str(
                getattr(lvl, "display_name", "") or getattr(lvl, "level_id", "") or ""
            )
            for f in factors
            for lvl in tuple(getattr(f, "levels", ()) or ())
        }
        if not metadata:
            metric_ids = self._selected_page9_metric_ids()
            if metric_ids:
                catalog_page = build_condition_catalog_preview(
                    factors,
                    limit=self._PAGE9_DESIGN_ROW_LIMIT,
                    max_combinations=self._PAGE9_DESIGN_ROW_LIMIT,
                )
                synth_rows: list[dict[str, object]] = []
                if catalog_page.rows:
                    for comb in catalog_page.rows:
                        row_dict: dict[str, object] = {
                            "participant_id": "P01",
                            "recording_id": "R01",
                            "condition_id": comb.combination_key,
                        }
                        for fid, lid in comb.assignments:
                            row_dict[f"factor_{fid}"] = lid
                        synth_rows.append(row_dict)
                else:
                    synth_rows.append({"participant_id": "P01", "recording_id": "R01"})
                projection = build_recording_wide_projection(
                    synth_rows,
                    factor_definitions=factors,
                    metric_ids=metric_ids,
                    metric_units={
                        mid: self._metric_unit(mid) for mid in metric_ids
                    },
                    include_recording=True,
                )
                metadata = [
                    {
                        "code": col.code,
                        "label": col.label,
                        "kind": col.kind,
                        "metric_id": col.metric_id,
                        "unit": col.unit,
                        "condition_id": col.condition_id,
                        "factor_levels": [list(pair) for pair in col.factor_levels],
                        "aoi_id": col.aoi_id,
                    }
                    for col in projection.columns
                ]

        table = self.page9_dictionary_table
        table.setRowCount(0)
        metric_col_count = 0
        identity_labels = {
            "participant_id": "被试 ID (subject_id)",
            "recording_id": "记录 ID (recording_id)",
            "session_id": "会话 ID (session_id)",
        }
        for item in metadata:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "")
            if not code:
                continue
            kind = str(item.get("kind") or "metric")
            metric_id = str(item.get("metric_id") or "")
            raw_unit = str(item.get("unit") or "").strip()
            factor_levels = tuple(item.get("factor_levels") or ())
            condition_parts = []
            for pair in factor_levels:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    fid, lid = str(pair[0]), str(pair[1])
                    fname = factor_names.get(fid, fid)
                    lname = level_names.get((fid, lid), lid)
                    condition_parts.append(f"{fname}={lname}")
            condition_text = " × ".join(condition_parts)
            if not condition_text:
                cond_id = str(item.get("condition_id") or "").strip()
                if cond_id:
                    condition_text = cond_id
                elif kind == "metric":
                    condition_text = "整体条件 (Overall)"
                else:
                    condition_text = "—"
            if kind == "identity":
                display_label = identity_labels.get(code, str(item.get("label") or code))
                metric_text = "身份标识 (Identity)"
                unit_text = "—"
            else:
                metric_col_count += 1
                metric_display = self._metric_display_name(metric_id) if metric_id else code
                metric_text = f"{metric_display} ({metric_id})" if metric_id and metric_display != metric_id else (metric_id or "—")
                unit_text = raw_unit or (self._metric_unit(metric_id) if metric_id else "—")
                display_label = (
                    f"{metric_display} · {condition_text}"
                    if condition_text and condition_text != "—"
                    else str(item.get("label") or code)
                )

            row_idx = table.rowCount()
            table.insertRow(row_idx)
            for col_idx, cell_text in enumerate(
                (code, display_label, metric_text, unit_text, condition_text)
            ):
                cell_item = QTableWidgetItem(str(cell_text))
                cell_item.setToolTip(str(cell_text))
                table.setItem(row_idx, col_idx, cell_item)

        total_cols = table.rowCount()
        self.page9_dictionary_count_label.setText(
            f"{total_cols} 个变量列（含 {metric_col_count} 个指标列）"
            if total_cols
            else "0 个变量列"
        )

    def set_dataset_preview(self, preview) -> None:
        """Render a bounded backend preview in the existing Page9 table."""

        preview = getattr(preview, "preview", preview)
        if preview is None:
            if self._page9_preview_pipeline_stage:
                self._page9_fail_preview_pipeline("预览未返回；请重试生成")
            return
        expected_dataset_id = self._active_dataset_id()
        if expected_dataset_id and str(getattr(preview, "dataset_id", "")) != expected_dataset_id:
            if self._page9_preview_pipeline_stage:
                self._page9_fail_preview_pipeline(
                    "预览对应的数据集与当前结果不一致；请重新生成"
                )
            return
        self._dataset_preview = preview
        rows = tuple(getattr(preview, "rows", ()) or ())
        artifact = str(getattr(preview, "artifact", "analysis_long") or "analysis_long")
        self._set_page9_rtgct_specs(tuple(getattr(preview, "figure_specs", ()) or ()))
        if artifact == "figure_specs":
            self.page9_preview_table.setVisible(False)
            self.page9_preview_empty_state.setVisible(False)
            self.page9_preview_copy_button.setEnabled(False)
            self.page9_preview_prev_button.setEnabled(False)
            self.page9_preview_next_button.setEnabled(False)
            self.page9_preview_count.setText(
                f"{len(self._page9_rtgct_specs)} 个图形 · RTGCT"
                if self._page9_rtgct_specs
                else str(getattr(preview, "figure_message", "No valid AOI fixation data"))
            )
            self.page9_last_run_label.setText(
                "RTGCT 图形预览已加载"
                if self._page9_rtgct_specs
                else str(getattr(preview, "figure_message", "No valid AOI fixation data"))
            )
            self._refresh_page9_dictionary_drawer()
            self._finish_page9_preview_request()
            return
        self.page9_preview_table.setVisible(True)
        self.page9_preview_table.setRowCount(0)
        self.page9_preview_table.setFixedHeight(38)
        if artifact in {"analysis_cell", "analysis_cells", "canonical_cells", "recording_wide"}:
            self._set_page9_canonical_preview(preview, rows)
            self._refresh_page9_dictionary_drawer()
            self._finish_page9_preview_request()
            return
        self.page9_preview_table.setColumnCount(5)
        self.page9_preview_table.setHorizontalHeaderLabels(
            ("被试", "因子 / 水平", "AOI", "指标", "数值")
        )
        self.page9_preview_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.page9_preview_table.horizontalHeader().setStretchLastSection(True)
        # Keep the already accepted five-column visual structure. Values are
        # projected from immutable Long rows; no raw file access happens in
        # the widget. A complete subject × measure × factor × AOI row is more
        # useful on the bounded first page than an aggregate UNMAPPED cell,
        # so stable rows with both mappings are shown first. Unmapped rows are
        # still retained in the backend and remain available to later pages.
        ordered_rows = tuple(
            raw
            for _index, raw in sorted(
                enumerate(rows),
                key=lambda item: (self._page9_preview_row_priority(item[1]), item[0]),
            )
        )
        # P5: show a real page of the preview instead of a fixed four-row
        # teaser; the table scrolls for the remainder.
        for raw in ordered_rows[:50]:
            row = self.page9_preview_table.rowCount()
            self.page9_preview_table.insertRow(row)
            status = str(raw.get("value_status") or "")
            value = raw.get("value")
            if status and status != "OBSERVED":
                value = status
            values = (
                raw.get("participant_id") or raw.get("subject_id") or "—",
                self._page9_preview_factor_text(raw),
                self._page9_preview_aoi_text(raw),
                raw.get("metric_id") or "—",
                value if value is not None else "—",
            )
            for column, value in enumerate(values):
                self.page9_preview_table.setItem(row, column, QTableWidgetItem(str(value)))
        has_rows = bool(rows)
        # P5: size to the real page (at least 12 rows when available) instead of
        # a fixed four-row teaser.  The table keeps its scroll area for longer
        # pages, and the header label reports the true range and total.
        self.page9_preview_table.setMinimumHeight(
            38 + max(0, min(12, len(rows))) * 22
        )
        self.page9_preview_table.setMaximumHeight(16777215)
        self.page9_preview_empty_state.setVisible(not has_rows)
        self.page9_preview_copy_button.setEnabled(has_rows)
        offset = int(getattr(preview, "offset", 0) or 0)
        total = int(getattr(preview, "total_rows", len(rows)) or 0)
        end = min(offset + len(rows), total)
        # P5: say when the page is not the whole table, instead of implying the
        # dataset ends here.
        remainder = " · 还有更多" if end < total else ""
        na_suffix = self._page9_status_summary_suffix(rows)
        self.page9_preview_count.setText(
            f"{offset + 1}–{end} / {total} 行 · {artifact}{remainder}"
            if has_rows
            else f"0 / {total} 行 · {artifact}"
        )
        self.page9_last_run_label.setText(
            f"预览已加载：{len(rows)} 行（{artifact}）{na_suffix}"
        )
        if na_suffix:
            self.page9_footer_status.setText(
                f"已加载数据预览（{artifact}）{na_suffix}"
            )
        self._refresh_page9_dictionary_drawer()
        self._finish_page9_preview_request()

    def _set_page9_rtgct_specs(self, specs) -> None:
        """Render immutable RTGCT FigureSpecs in their separate preview area."""

        self._page9_rtgct_specs = tuple(
            dict(item) for item in tuple(specs or ()) if isinstance(item, dict)
        )
        combo = self.page9_rtgct_graph_combo
        combo.blockSignals(True)
        combo.clear()
        for index, spec in enumerate(self._page9_rtgct_specs):
            grouping = spec.get("grouping") if isinstance(spec.get("grouping"), dict) else {}
            title = str(spec.get("title") or spec.get("graph_id") or f"RTGCT {index + 1}")
            recording_id = str(grouping.get("recording_id") or "")
            recording_label = str(grouping.get("recording_name") or recording_id[-8:] or "")
            if recording_label:
                title = f"{recording_label} · {title}"
            combo.addItem(title, str(spec.get("graph_id") or index))
            combo.setItemData(
                index,
                json.dumps(
                    {
                        "grouping": grouping,
                        "source_lineage": spec.get("source_lineage") or {},
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                Qt.ItemDataRole.ToolTipRole,
            )
        combo.blockSignals(False)
        has_specs = bool(self._page9_rtgct_specs)
        self.page9_rtgct_preview.setVisible(has_specs)
        if has_specs:
            self.page9_rtgct_canvas.set_figure_spec(self._page9_rtgct_specs[0])
        else:
            self.page9_rtgct_canvas.clear_figure("此数据集没有 RTGCT 图形")

    def _page9_rtgct_graph_selection_changed(self, index: int) -> None:
        if index < 0 or index >= len(self._page9_rtgct_specs):
            return
        self.page9_rtgct_canvas.set_figure_spec(self._page9_rtgct_specs[index])

    def _finish_page9_preview_request(self) -> None:
        """Advance from Conditions to Preview after the async preview arrives."""

        should_advance = self._page9_preview_step_pending
        self._page9_preview_step_pending = False
        self._page9_preview_pipeline_stage = ""
        self._page9_pipeline_recipe_sha256 = ""
        self._set_page9_pipeline_inputs_locked(False)
        self._page9_set_selected_recording_status(None)
        self.page9_primary_action_button.setEnabled(True)
        self.page9_builder_readiness_label.setText(
            f"预览已就绪 · {self.page9_preview_count.text()}"
        )
        if should_advance:
            self._apply_page9_step(2)

    def _set_page9_canonical_preview(self, preview, rows) -> None:
        """Render the user-facing analysis table matching the final exported CSV."""

        columns = tuple(getattr(preview, "columns", ()) or ())
        if not columns and rows:
            columns = tuple(rows[0].keys())

        artifact = str(getattr(preview, "artifact", "analysis_cell") or "analysis_cell")
        is_wide = (
            artifact == "recording_wide"
            or str(getattr(preview, "representation", "") or "") == "recording_wide"
        )
        artifact_label = "recording 宽表" if is_wide else "canonical cells"
        offset = int(getattr(preview, "offset", 0) or 0)
        total = int(getattr(preview, "total_rows", len(rows)) or 0)
        end = min(offset + len(rows), total)
        remainder = " · 还有更多" if end < total else ""
        na_suffix = self._page9_status_summary_suffix(rows)

        if is_wide:
            visible_columns = self._page9_canonical_preview_columns(columns)
            labels = {
                "participant_id": "subject_id",
                "recording_id": "recording_id",
                "aoi_id": "AOI",
                "cell_status": "cell_status",
            }
            for item in tuple(getattr(preview, "column_metadata", ()) or ()):
                code = str(item.get("code") or "")
                if not code:
                    continue
                label = str(item.get("label") or code)
                unit = str(item.get("unit") or "").strip()
                labels.setdefault(code, f"{label}（{unit}）" if unit else label)
            self.page9_preview_table.setColumnCount(len(visible_columns))
            self.page9_preview_table.setHorizontalHeaderLabels(
                tuple(labels.get(column, column) for column in visible_columns)
            )
            self.page9_preview_table.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded
            )
            self.page9_preview_table.horizontalHeader().setStretchLastSection(False)
            for index, column in enumerate(visible_columns):
                width = 96
                if column in {"participant_id", "recording_id"}:
                    width = 112
                elif column == "aoi_id":
                    width = 105
                elif column == "cell_status":
                    width = 118
                elif column.endswith("_duration_ms"):
                    width = 150
                self.page9_preview_table.setColumnWidth(index, width)
            for raw in rows[:50]:
                row_index = self.page9_preview_table.rowCount()
                self.page9_preview_table.insertRow(row_index)
                for column_index, column in enumerate(visible_columns):
                    value = raw.get(column)
                    col_status = str(raw.get(f"{column}_status") or raw.get("value_status") or "").upper()
                    tooltip = ""
                    if col_status == "NOT_APPLICABLE" or str(value).upper() == "NOT_APPLICABLE":
                        value = "NOT_APPLICABLE"
                        tooltip = "NOT_APPLICABLE"
                    item = QTableWidgetItem(str(value) if value is not None else "")
                    if tooltip:
                        item.setToolTip(tooltip)
                    self.page9_preview_table.setItem(row_index, column_index, item)
            has_rows = bool(rows)
            self.page9_preview_table.setMinimumHeight(
                38 + max(0, min(12, len(rows))) * 22
            )
            self.page9_preview_table.setMaximumHeight(16777215)
            self.page9_preview_empty_state.setVisible(not has_rows and not self._page9_rtgct_specs)
            self.page9_preview_copy_button.setEnabled(has_rows)
            self.page9_preview_count.setText(f"{offset + 1}–{end} / {total} 行 · {artifact_label}{remainder}")
            self.page9_last_run_label.setText(f"◷ 已加载数据集预览：{len(rows)} 行（{artifact_label}）{na_suffix}")
            if na_suffix:
                self.page9_footer_status.setText(f"已加载数据集预览（{artifact_label}）{na_suffix}")
            self.page9_preview_prev_button.setEnabled(offset > 0)
            self.page9_preview_next_button.setEnabled(end < total)
            return

        from headgaze_v01.application.statistics_service import StatisticsService

        recipe = getattr(self, "_current_recipe", None)
        if recipe is None:
            try:
                recipe = self._build_recipe_from_ui()
            except Exception:
                recipe = None

        aoi_names = {}
        if hasattr(self, "_aoi_catalog"):
            for aoi in getattr(self, "_aoi_catalog", ()) or ():
                aid = str(getattr(aoi, "aoi_id", "") or "")
                name = str(getattr(aoi, "name", "") or getattr(aoi, "display_name", "") or aid)
                if aid:
                    aoi_names[aid] = name
        elif hasattr(self, "_page9_sources"):
            for src in getattr(self, "_page9_sources", ()) or ():
                for aoi in getattr(src, "aoi_definitions", ()) or ():
                    aid = str(getattr(aoi, "aoi_id", "") or "")
                    name = str(getattr(aoi, "name", "") or getattr(aoi, "display_name", "") or aid)
                    if aid:
                        aoi_names[aid] = name

        if recipe is not None:
            fields, projected_rows = StatisticsService._user_facing_analysis_dataset(
                list(rows),
                recipe,
                aoi_names,
            )
            metric_output_kinds = {
                str(getattr(metric, "metric_id", "")): str(
                    getattr(metric, "output_kind", "scalar") or "scalar"
                ).casefold()
                for metric in tuple(getattr(self, "_page9_metrics", ()) or ())
            }
            current_selected = [
                metric_id
                for metric_id in self._selected_page9_metric_ids()
                # Figures have their own preview surface and never become
                # canonical numeric table columns.
                if metric_output_kinds.get(metric_id, "scalar") == "scalar"
            ]
            preview_metrics = [c for c in fields if c not in ["recording", "AOI"] and c in current_selected]
            if current_selected and preview_metrics != current_selected:
                import logging
                logging.getLogger(__name__).warning(
                    "[HMET INVARIANT VIOLATION] Preview metric columns mismatch: preview=%s, selected=%s",
                    preview_metrics,
                    current_selected,
                )
        else:
            visible_cols = [c for c in columns if c not in {
                "cell_status", "valid_sample_count", "valid_gaze_duration_ms",
                "valid_gaze_ratio", "cell_id", "epoch_label_id",
            } and not c.endswith("_status") and not c.endswith("_missing_reason")]
            fields = []
            if any(c in visible_cols for c in ("recording", "recording_id", "participant_id")):
                fields.append("recording")
            for c in visible_cols:
                if c in {"recording", "recording_id", "participant_id"}:
                    continue
                if c in {"aoi_id", "AOI"}:
                    if "AOI" not in fields:
                        fields.append("AOI")
                else:
                    fields.append(c)
            projected_rows = []
            for r in rows:
                p_row = {}
                rec = r.get("recording") or r.get("recording_name") or r.get("recording_id") or r.get("participant_id") or ""
                p_row["recording"] = str(rec)
                for f_col in fields:
                    if f_col in {"recording", "AOI"}:
                        continue
                    p_row[f_col] = r.get(f_col, "")
                if "AOI" in fields:
                    raw_aoi = r.get("aoi_id") or r.get("AOI")
                    if raw_aoi in (None, "", "UNMAPPED"):
                        p_row["AOI"] = ""
                    else:
                        p_row["AOI"] = aoi_names.get(str(raw_aoi), str(raw_aoi))
                projected_rows.append(p_row)

        self.page9_preview_table.setColumnCount(len(fields))
        self.page9_preview_table.setHorizontalHeaderLabels(tuple(fields))
        self.page9_preview_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.page9_preview_table.horizontalHeader().setStretchLastSection(False)
        for index, column in enumerate(fields):
            width = 110
            if column == "recording":
                width = 130
            elif column == "AOI":
                width = 110
            elif column.endswith("_ms") or len(column) > 15:
                width = 160
            self.page9_preview_table.setColumnWidth(index, width)

        self.page9_preview_table.setRowCount(0)
        for r_dict in projected_rows[:50]:
            row_idx = self.page9_preview_table.rowCount()
            self.page9_preview_table.insertRow(row_idx)
            for col_idx, col_name in enumerate(fields):
                val = r_dict.get(col_name)
                val_str = "" if val is None or val == "" else str(val)
                item = QTableWidgetItem(val_str)
                if val_str == "":
                    item.setToolTip("无数据")
                else:
                    item.setToolTip(val_str)
                self.page9_preview_table.setItem(row_idx, col_idx, item)

        has_rows = bool(projected_rows)
        self.page9_preview_table.setMinimumHeight(
            38 + max(0, min(12, len(projected_rows))) * 22
        )
        self.page9_preview_table.setMaximumHeight(16777215)
        self.page9_preview_empty_state.setVisible(not has_rows and not self._page9_rtgct_specs)
        self.page9_preview_copy_button.setEnabled(has_rows)
        self.page9_preview_count.setText(
            f"{offset + 1}–{end} / {total} 行 · {artifact_label}{remainder}"
            if has_rows
            else f"0 / {total} 行 · {artifact_label}"
        )
        self.page9_last_run_label.setText(
            f"◷ 已加载数据集预览：{len(projected_rows)} 个 analysis cell（{artifact_label}）{na_suffix}"
        )
        if na_suffix:
            self.page9_footer_status.setText(
                f"已加载数据集预览（{artifact_label}）{na_suffix}"
            )
        self.page9_preview_prev_button.setEnabled(offset > 0)
        self.page9_preview_next_button.setEnabled(end < total)

    def _page9_canonical_preview_columns(self, columns) -> tuple[str, ...]:
        """Select public identity/factor/measure columns from v3 rows."""

        available = tuple(str(column) for column in columns if str(column))
        if not available:
            return ()
        metric_ids = tuple(
            str(item)
            for item in (
                getattr(self._dataset, "metric_ids", ())
                or getattr(self._dataset_summary, "metric_ids", ())
                or self._selected_page9_metric_ids()
            )
            if str(item)
        )
        if not metric_ids:
            # A reopened page may receive only the bounded preview DTO before
            # its summary has arrived.  v3 carries a companion ``_status``
            # column for every measure, which is enough to recover the public
            # measure list without guessing that a factor is a metric.
            metric_ids = tuple(
                column.removesuffix("_status")
                for column in available
                if column.endswith("_status")
                and column.removesuffix("_status") in available
            )
        reserved = {
            "dataset_id", "recipe_id", "recipe_revision_id", "analysis_schema_hash",
            "project_id", "participant_id", "recording_id", "epoch_label_id",
            "aoi_id", "cell_id", "condition_key", "factor_id", "factor_level_id",
            "factor_level_name", "cell_status", "cell_status_reason",
            "valid_sample_count", "valid_gaze_duration_ms", "valid_viewing_time_ms",
            "epoch_duration_ms", "valid_gaze_ratio",
            "n_frames", "n_valid_samples", "n_events", "n_fixations", "n_saccades",
            "n_blinks", "excluded_count", "excluded_reason", "validity_policy_id",
        }
        reserved.update(metric_ids)
        reserved.update(f"{metric_id}_status" for metric_id in metric_ids)
        reserved.update(f"{metric_id}_missing_reason" for metric_id in metric_ids)
        factor_columns = [
            column
            for column in available
            if column not in reserved
            and not column.startswith("factor_")
            and not column.endswith("_status")
            and not column.endswith("_missing_reason")
        ]
        factor_columns = [
            *(
                column
                for column in available
                if column.startswith("factor_")
                and column not in {"factor_id", "factor_level_id", "factor_level_name"}
            ),
            *factor_columns,
        ]
        ordered: list[str] = []
        for column in ("participant_id", "recording_id"):
            if column in available:
                ordered.append(column)
        ordered.extend(factor_columns)
        if "aoi_id" in available:
            ordered.append("aoi_id")
        ordered.extend(metric_id for metric_id in metric_ids if metric_id in available)
        # Directed AOI transitions are represented by edge rows in the
        # fully-long artifact, not scalar cell measures. Show their explicit
        # status and reason beside the empty canonical measure so Page9 never
        # suggests a scalar transition value was calculated.
        for metric_id in metric_ids:
            if metric_id not in {
                "aoi_transition_count",
                "aoi_transition_probability",
            }:
                continue
            ordered.extend(
                column
                for column in (
                    f"{metric_id}_status",
                    f"{metric_id}_missing_reason",
                )
                if column in available
            )
        for column in (
            "valid_sample_count", "valid_gaze_duration_ms", "valid_gaze_ratio", "cell_status",
        ):
            if column in available and column not in ordered:
                ordered.append(column)
        # Hand-built/older v3 fixtures can omit metric_ids from the summary;
        # retain their remaining public columns rather than showing an empty
        # table.
        if not ordered:
            ordered = [column for column in available if column not in reserved]
        return tuple(dict.fromkeys(ordered))

    def _set_page9_aoi_display_names(self, sources) -> None:
        """Index the immutable project AOI catalog for preview labels."""

        names: dict[str, str] = {}
        for source in tuple(sources or ()):
            catalog = getattr(source, "aoi_definitions", ()) or ()
            # Keep a small compatibility path for test/demonstration ports
            # that expose a direct ``aoi_names`` mapping instead of the V01
            # DTO catalog.
            direct_names = getattr(source, "aoi_names", None)
            if hasattr(direct_names, "items"):
                for aoi_id, name in direct_names.items():
                    normalized_id = str(aoi_id or "").strip()
                    normalized_name = str(name or "").strip()
                    if normalized_id and normalized_name:
                        names[normalized_id] = normalized_name
            for definition in tuple(catalog):
                aoi_id = str(getattr(definition, "aoi_id", "") or "").strip()
                name = str(getattr(definition, "name", "") or "").strip()
                if aoi_id and name:
                    names[aoi_id] = name
        self._page9_aoi_display_names = names

    @staticmethod
    def _page9_selected_aoi_names(selected_sources) -> tuple[str, ...]:
        """Collect names from the AOI definitions already shown by Page9."""

        aoi_names: list[str] = []
        for source in tuple(selected_sources or ()):
            for definition in tuple(getattr(source, "aoi_definitions", ()) or ()):
                name = str(getattr(definition, "name", "") or "").strip()
                if name and name not in aoi_names:
                    aoi_names.append(name)
        return tuple(aoi_names)

    @staticmethod
    def _page9_factor_level_text(factor_name: str, level_name: str) -> str:
        """Use the compact Epoch convention (for example ``A1``)."""

        factor = str(factor_name or "").strip()
        level = str(level_name or "").strip()
        if not factor:
            return level or "—"
        if not level:
            return factor
        # Avoid producing ``AA1`` when a legacy label already includes its
        # factor prefix in the level text.
        if level.casefold().startswith(factor.casefold()):
            return level
        return f"{factor}{level}"

    def _page9_factor_level_display(self, factor_id: str, level_id: str) -> str:
        """Resolve a compiler factor ID/level ID pair to its Epoch label."""

        normalized_factor_id = str(factor_id or "").strip()
        normalized_level_id = str(level_id or "").strip()
        if not normalized_level_id:
            return ""
        direct = self._page9_factor_level_display_names.get(
            (normalized_factor_id, normalized_level_id),
            "",
        )
        if direct:
            return direct
        for factor in self._page9_visible_factor_definitions():
            if normalized_factor_id and str(factor.factor_id) != normalized_factor_id:
                continue
            for level in tuple(getattr(factor, "levels", ()) or ()):
                if normalized_level_id in {
                    str(getattr(level, "level_id", "") or ""),
                    str(getattr(level, "display_name", "") or ""),
                }:
                    return self._page9_factor_level_text(
                        str(getattr(factor, "display_name", "") or ""),
                        str(getattr(level, "display_name", "") or normalized_level_id),
                    )
        return ""

    def _page9_preview_factor_text(self, raw) -> str:
        """Project raw compiler factor columns into visible ``A1`` labels."""

        values: list[str] = []

        # v3 canonical rows expose factors as independent columns (for
        # example ``A: A1``) instead of the internal ``factor_<id>`` fields
        # used by v2 Long rows.  Prefer those public columns when available.
        for factor in self._page9_visible_factor_definitions():
            display_name = str(getattr(factor, "display_name", "") or "").strip()
            factor_id = str(getattr(factor, "factor_id", "") or "").strip()
            candidates = tuple(
                item
                for item in (display_name, factor_id)
                if item
            )
            for candidate in candidates:
                value = raw.get(candidate)
                if value not in (None, ""):
                    text = str(value)
                    if text not in values:
                        values.append(text)
                    break

        for key in sorted(raw):
            if not str(key).startswith("factor_"):
                continue
            level_id = raw.get(key)
            if level_id in (None, ""):
                continue
            factor_id = str(key).removeprefix("factor_")
            display = self._page9_factor_level_display(factor_id, str(level_id))
            if display and display not in values:
                values.append(display)

        # The explicit stable projections are present in analysis_long even
        # when an older compiler did not emit a populated dynamic factor
        # column. They are safe fallbacks because their meaning is fixed by
        # the saved Epoch factor definition.
        if not values:
            factor_ids = str(raw.get("factor_id") or "").split("|")
            level_ids = str(raw.get("factor_level_id") or "").split("|")
            for factor_id, level_id in zip(factor_ids, level_ids):
                display = self._page9_factor_level_display(factor_id, level_id)
                if display and display not in values:
                    values.append(display)

        # ``factor_level_name`` in early datasets used the stable factor ID
        # on the left (``epoch_factor_…=1``). Resolve that text to the same
        # compact Epoch label rather than exposing an internal hash.
        if not values:
            raw_name = str(raw.get("factor_level_name") or "").strip()
            for entry in raw_name.split("|"):
                if "=" not in entry:
                    continue
                factor_id, level_id = entry.split("=", 1)
                display = self._page9_factor_level_display(factor_id, level_id)
                if display and display not in values:
                    values.append(display)

        if not values:
            epoch_label_id = str(raw.get("epoch_label_id") or "").strip()
            display = self._page9_epoch_label_display_names.get(epoch_label_id, "")
            if display:
                values.append(display)

        return " · ".join(values) if values else "—"

    def _page9_preview_aoi_text(self, raw) -> str:
        """Project an immutable AOI ID to its project-defined display name."""

        direct_name = str(raw.get("aoi_name") or "").strip()
        if direct_name:
            return direct_name
        aoi_id = str(raw.get("aoi_id") or "").strip()
        if not aoi_id:
            return "—"
        if aoi_id.upper() in {"UNMAPPED", "N/A", "NA"}:
            return "UNMAPPED"
        return self._page9_aoi_display_names.get(aoi_id, aoi_id)

    def _page9_preview_row_priority(self, raw) -> int:
        """Prefer fully mapped cells while keeping backend row order stable."""

        factor_text = self._page9_preview_factor_text(raw)
        aoi_id = str(raw.get("aoi_id") or "").strip().upper()
        has_factor = factor_text != "—"
        has_aoi = bool(aoi_id and aoi_id not in {"UNMAPPED", "N/A", "NA"})
        if has_factor and has_aoi:
            return 0
        if has_factor:
            return 1
        if has_aoi:
            return 2
        return 3

    def _clear_page9_result_state(self) -> None:
        """Drop result presentation when the dataset/context changes."""
        self._result_bundle = None
        self.page9_preview_card.setVisible(True)
        self.page9_descriptive_card.setVisible(False)
        self.page9_inferential_card.setVisible(False)
        self.descriptive_table.setRowCount(0)
        self.figure_canvas.set_figure_spec({})
        self.page9_inferential_table.setRowCount(0)
        self.page9_preview_table.setRowCount(0)
        self.page9_preview_table.setVisible(True)
        self.page9_rtgct_graph_combo.clear()
        self._page9_rtgct_specs = ()
        self.page9_rtgct_preview.setVisible(False)
        self.page9_rtgct_canvas.clear_figure("此数据集没有 RTGCT 图形")
        self.page9_preview_table.setColumnCount(5)
        self.page9_preview_table.setHorizontalHeaderLabels(
            ("被试", "因子 / 水平", "AOI", "指标", "数值")
        )
        self.page9_preview_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.page9_preview_table.horizontalHeader().setStretchLastSection(True)
        self.page9_preview_empty_state.setVisible(True)
        self.page9_preview_count.setText("暂无结果")
        self.page9_bar_chart_title.setText("描述统计（选择数据集后显示）")
        self.page9_distribution_chart_title.setText("分布（选择数据集后显示）")
        self.page9_bar_chart.set_values(())
        self.page9_distribution_chart.set_values(())
        self.page9_distribution_chart.set_samples(())
        self.page9_generate_preview_button.setEnabled(False)
        self.page9_generate_preview_button.setToolTip("先生成 immutable analysis dataset")
        self.page9_export_button.setEnabled(False)
        self.page9_export_button.setToolTip("先生成 immutable analysis dataset")
        self.export_button.setEnabled(False)
        self.export_status_label.setText("No analysis dataset export selected")
        self.page9_export_status.setText(
            "等待分析数据集。推断统计不会在本应用内运行；导出可生成 analysis-ready、Psychology Wide 或 Fully Long bundle。"
        )

    def _refresh_page9_readiness_summary(self) -> None:
        """Show only real source/dataset state in the 05 readiness summary."""

        selected_sources = tuple(self.source_table.model().selected_sources())
        source_count = len(selected_sources)
        recording_count = len({
            str(getattr(source, "recording_id", "")).strip()
            for source in selected_sources
            if str(getattr(source, "recording_id", "")).strip()
        })
        factor_count = len(self._page9_visible_factor_definitions())
        metric_ids = self._selected_page9_metric_ids()
        metric_name = self._metric_display_name(metric_ids[0]) if metric_ids else "—"
        active_dataset_id = self._active_dataset_id()
        dataset_schema = str(
            getattr(self._dataset, "artifact_schema_version", "")
            or getattr(self._dataset_summary, "artifact_schema_version", "")
            or ""
        )
        readiness = self._dataset_readiness
        if readiness is not None:
            readiness_status = str(getattr(readiness, "status", "READY") or "READY")
            readiness_detail = (
                f" · N={getattr(readiness, 'participant_count', 0)}"
                f" · missing={getattr(readiness, 'missing_cell_count', 0)}"
                f" · unmapped={getattr(readiness, 'unmapped_row_count', 0)}"
            )
        elif dataset_schema == "analysis-dataset/v2":
            readiness_status = "LEGACY v2 · 需重建 v3"
            readiness_detail = ""
        else:
            readiness_status = "等待后端检查"
            readiness_detail = ""
        if active_dataset_id:
            status = f"数据集已就绪 · {active_dataset_id} · {readiness_status}{readiness_detail}"
        elif source_count and metric_ids:
            status = "草稿已具备 · 保存并验证后生成分析数据集"
        elif source_count:
            status = "等待选择指标"
        else:
            status = "等待纳入真实 recording"
        self.page9_model_summary.setText(
            "数据就绪\n"
            f"Sources:       {source_count}\n"
            f"Recordings:  {recording_count}\n"
            f"Factors:       {factor_count} · Measure: {metric_name}\n"
            f"Schema:        {dataset_schema or 'draft'}\n"
            f"状态:          {status}"
        )
        self._refresh_page9_builder_summary()
        self._refresh_page9_summary_cards()
        self._refresh_page9_dictionary_drawer()

    def _refresh_page9_summary_cards(self) -> None:
        """Project current Page9 state into the compact visible summary tiles."""

        if not self._page9_summary_card_values:
            return
        selected_sources = tuple(self.source_table.model().selected_sources())
        source_count = len(selected_sources)
        recording_ids = {
            str(getattr(source, "recording_id", "") or "").strip()
            for source in selected_sources
            if str(getattr(source, "recording_id", "") or "").strip()
        }
        participant_ids = {
            str(getattr(source, "participant_id", "") or "").strip()
            for source in selected_sources
            if str(getattr(source, "participant_id", "") or "").strip()
        }
        session_ids = {
            str(getattr(source, "session_id", "") or "").strip()
            for source in selected_sources
            if str(getattr(source, "session_id", "") or "").strip()
        }
        session_count = len(session_ids) if session_ids else (1 if source_count else 0)
        factor_count = len(self._page9_visible_factor_definitions())
        metric_ids = self._selected_page9_metric_ids()
        metric_name = self._metric_display_name(metric_ids[0]) if metric_ids else "—"
        factor_name = self._factor_display_name() if factor_count else "—"
        # The summary card reports a configured dataset, not the builder's
        # default suggestion.  Keep the dimension/factor blank until a
        # measure is chosen, matching the reference's initial state while
        # leaving the actual builder selection untouched.
        dimension = self._page9_dataset_dimension_text() if metric_ids else "—"
        summary_factor_name = factor_name if metric_ids else "—"
        dataset_id = self._active_dataset_id() or None
        gaze_count = sum(bool(getattr(source, "event_candidates", ())) for source in selected_sources)
        epoch_count = sum(
            bool(
                getattr(source, "epoch_v2", None)
                and bool(getattr(source.epoch_v2, "finalized", False))
                and bool(getattr(source.epoch_v2, "revision_id", ""))
            )
            for source in selected_sources
        )
        aoi_count = sum(getattr(source, "aoi_mapping", None) is not None for source in selected_sources)

        if dataset_id:
            status = "已就绪"
        elif source_count and metric_ids:
            status = "待保存验证"
        elif source_count:
            status = "待选指标"
        else:
            status = "待纳入来源"

        values = {
            "config": {
                "指标": self._page9_metric_summary_text(),
                "因子": summary_factor_name,
                "粒度": dimension,
                "数据集": str(dataset_id or "—"),
            },
            "mapping": {
                "数据源": str(source_count) if source_count else "—",
                "记录": str(len(recording_ids)) if recording_ids else "—",
                "因子": str(factor_count) if factor_count else "—",
                "指标": metric_name,
            },
            "scale": {
                "被试": str(len(participant_ids)) if participant_ids else "—",
                "会话": str(session_count) if session_count else "—",
                "记录": str(len(recording_ids)) if recording_ids else "—",
                "AOI": str(aoi_count) if aoi_count else "—",
            },
            "valid": {
                "眼动": "✓" if gaze_count and gaze_count == source_count else "—",
                "Epoch": "✓" if epoch_count and epoch_count == source_count else "—",
            },
            "status": {"状态": status},
        }
        for card_key, card_values in values.items():
            labels = self._page9_summary_card_values.get(card_key, {})
            for label_key, value in card_values.items():
                label = labels.get(label_key)
                if label is not None:
                    full_value = str(value)
                    display_value = full_value
                    if card_key == "config" and label_key == "数据集":
                        # The immutable ID is also shown in the overview
                        # sentence below.  Keep the tile readable while
                        # retaining the complete value in its tooltip.
                        display_value = self._page9_compact_identifier(full_value)
                    label.setText(display_value)
                    label.setToolTip(
                        full_value
                        if full_value not in ("", "—")
                        else ""
                    )

        if dataset_id:
            overview = (
            f"概述：已纳入 {len(participant_ids) or '—'} 个被试 / 记录（{dataset_id}）。"
                " 数据集已生成，可交给外部统计软件。"
            )
        elif source_count:
            display_label = str(getattr(selected_sources[0], "display_label", "") or "recording")
            overview = (
                f"概述：已纳入 {source_count} 个被试 / 记录（{display_label}）· "
                "眼动与 Epoch 均就绪。\n请先选择指标以完成数据集配置与生成。"
                if not metric_ids
                else "概述：来源与指标已选定，请保存并验证配置后生成分析数据集。"
            )
        else:
            overview = "概述：等待纳入真实 recording，并选择要写入分析数据集的指标。"
        self.page9_analysis_summary.setText(overview)

    def set_result_bundle(self, bundle) -> None:
        # Result bundles belong to the retired in-app statistics flow.  Keep
        # parsing for legacy callers/tests, but never surface them on the
        # dataset-only Page9 product surface.
        self.page9_preview_card.setVisible(False)
        self.page9_descriptive_card.setVisible(False)
        self._result_bundle = bundle
        rows = getattr(bundle, "descriptive_rows", ())
        self.descriptive_table.setRowCount(0)
        for item in rows:
            row = self.descriptive_table.rowCount()
            self.descriptive_table.insertRow(row)
            values = (item.get("group_id", "ALL"), item.get("n", ""), item.get("mean", ""), item.get("coverage_ratio", ""))
            for column, value in enumerate(values):
                self.descriptive_table.setItem(row, column, QTableWidgetItem(str(value)))
        specs = getattr(bundle, "figure_specs", ())
        figure_spec = specs[0] if specs else {}
        self.figure_canvas.set_figure_spec(figure_spec)
        self.export_status_label.setText(
            f"Legacy result bundle {bundle.result_bundle_id} received; Page9 does not display inferential output"
        )
        self.export_button.setEnabled(False)
        self.page9_export_button.setEnabled(False)
        self.page9_export_status.setText(
            "本版本不导出 result bundle；导出分析数据集请使用第四步的导出入口"
        )
        metric_id = (
            rows[0].get("metric_id")
            if rows and isinstance(rows[0], dict)
            else self._selected_page9_metric_ids()[0]
            if self._selected_page9_metric_ids()
            else self.individual_metric_combo.currentData()
        )
        metric_name = self._metric_display_name(metric_id)
        unit = self._metric_unit(metric_id)
        self.page9_bar_chart_title.setText(f"{metric_name}（按因子分组，单位：{unit}）")
        self.page9_distribution_chart_title.setText(f"{metric_name} 分布（真实 result bundle）")
        spec_groups = tuple(figure_spec.get("x") or ()) if isinstance(figure_spec, dict) else ()
        spec_values = tuple(figure_spec.get("y") or ()) if isinstance(figure_spec, dict) else ()
        chart_values = tuple(
            (str(group), float(value), color)
            for group, value, color in zip(
                spec_groups,
                spec_values,
                ("#9468F3", "#4D86F7", "#2ABB8B", "#F59E0B"),
            )
            if isinstance(value, (int, float))
        )
        self.page9_bar_chart.set_values(chart_values)
        self.page9_distribution_chart.set_values(chart_values)
        self.page9_distribution_chart.set_samples(tuple(
            (
                str(item.get("group_id", "Group")),
                tuple(
                    float(value)
                    for value in (item.get("values") or ())
                    if isinstance(value, (int, float))
                ),
            )
            for item in rows
            if isinstance(item, dict)
        ))
        total_observations = sum(
            int(item.get("n", 0) or 0) + int(item.get("missing", 0) or 0)
            for item in rows
            if isinstance(item, dict)
        )
        missing_observations = sum(
            int(item.get("missing", 0) or 0)
            for item in rows
            if isinstance(item, dict)
        )
        self.page9_missing_value.setText(
            self._format_ratio(missing_observations / total_observations)
            if total_observations
            else "—"
        )
        self.page9_preview_table.setRowCount(0)
        for item in rows:
            row = self.page9_preview_table.rowCount()
            self.page9_preview_table.insertRow(row)
            values = (
                item.get("group_id", "ALL"),
                item.get("n", "—"),
                item.get("mean", "—"),
                item.get("median", "—"),
                item.get("sd", "—"),
            )
            for column, value in enumerate(values):
                self.page9_preview_table.setItem(row, column, QTableWidgetItem(str(value)))
        self.page9_preview_empty_state.setVisible(False)
        self.page9_preview_count.setText(f"{len(rows)} 行真实结果")
        self.page9_last_run_label.setText(
            f"◷ 已收到旧 result bundle：{bundle.result_bundle_id}（不用于 Page9 推断统计）"
        )
        self._refresh_page9_readiness_summary()
        self._update_page9_compute_enabled()

    def set_group_membership(self, compatibility: GroupCompatibilityView) -> None:
        self._group_compatibility = compatibility
        self.group_table.setRowCount(0)
        for dataset_id in compatibility.dataset_ids:
            row = self.group_table.rowCount()
            self.group_table.insertRow(row)
            contribution = compatibility.participant_contribution_counts.get(dataset_id, "—")
            values = ("—", dataset_id, "Compatible" if dataset_id in compatibility.compatible_dataset_ids else "Conflict", contribution)
            for column, value in enumerate(values):
                self.group_table.setItem(row, column, QTableWidgetItem(str(value)))
        if compatibility.can_compute and getattr(compatibility, "model_ready", True):
            self.group_status_label.setText(f"{len(compatibility.compatible_dataset_ids)} compatible datasets selected.")
        else:
            reason = compatibility.model_block_reason or next(iter(compatibility.conflicts), "At least 2 compatible datasets are required")
            self.group_status_label.setText(f"Group model not ready.\n{len(compatibility.compatible_dataset_ids)} compatible datasets selected.\n{reason}")
        # Group inferential computation is outside the Page9 product scope.
        self.group_compute_button.setEnabled(False)

    def _group_compute_requested(self) -> None:
        self.page9_last_run_label.setText(
            "◷ 本应用不执行组间推断统计；请导出 analysis-ready dataset"
        )

    def bind_statistics_controller(self, controller) -> None:
        self._statistics_controller = controller
        controller.participants_loaded.connect(self.set_participants)
        controller.recording_sources_loaded.connect(self.set_sources)
        controller.metric_catalog_loaded.connect(self.set_metric_catalog)
        controller.preset_catalog_loaded.connect(self.set_preset_catalog)
        controller.recipe_saved.connect(self._page9_recipe_save_succeeded)
        controller.recipe_loaded.connect(self.set_recipe)
        controller.validation_progress.connect(self._page9_validation_progress)
        controller.validation_updated.connect(self._controller_validation)
        controller.dataset_materialized.connect(self.set_dataset)
        controller.dataset_summary_loaded.connect(self.set_dataset_summary)
        if hasattr(controller, "dataset_readiness_loaded"):
            controller.dataset_readiness_loaded.connect(self.set_dataset_readiness)
        controller.dataset_summaries_loaded.connect(self.set_dataset_summaries)
        controller.dataset_export_receipts_loaded.connect(self.set_dataset_export_receipts)
        controller.dataset_preview_loaded.connect(self.set_dataset_preview)
        controller.result_bundle_ready.connect(self.set_result_bundle)
        controller.group_result_ready.connect(self.set_result_bundle)
        controller.group_compatibility_updated.connect(self.set_group_membership)
        controller.dataset_progress.connect(self._page9_progress)
        controller.calculation_progress.connect(self._page9_progress)
        controller.export_progress.connect(self._page9_progress)
        controller.export_finished.connect(self._page9_export_finished)
        controller.task_cancelled.connect(self._page9_task_cancelled)
        controller.error_occurred.connect(self._page9_error)

    def _controller_validation(self, value) -> None:
        if hasattr(value, "validated_recipe_sha256"):
            self.set_validation(value)

    def set_dataset_readiness(self, readiness) -> None:
        """Render backend readiness findings in the Page9 status summary."""

        if readiness is None:
            return
        self._dataset_readiness = readiness
        status = str(getattr(readiness, "status", "READY") or "READY")
        finding_text = ", ".join(
            str(getattr(item, "code", ""))
            for item in tuple(getattr(readiness, "findings", ()) or ())
            if str(getattr(item, "code", ""))
        )
        self.page9_export_status.setText(
            f"统计就绪性：{status} · Subject N={getattr(readiness, 'participant_count', 0)} · "
            f"未映射={getattr(readiness, 'unmapped_row_count', 0)}"
            + (f"\n问题：{finding_text}" if finding_text else "")
        )

    def _page9_preset_changed(self, index: int) -> None:
        if self._preset_combo_updating or index < 0:
            return
        data = self.page9_preset_combo.itemData(index)
        if not data:
            return

        if data == "action:create_custom_set":
            self._open_custom_metric_set_dialog()
            return

        if isinstance(data, str) and data.startswith("custom_set:"):
            set_name = data[len("custom_set:"):]
            custom_set = next(
                (s for s in self._get_custom_metric_sets() if s.get("name") == set_name),
                None,
            )
            if custom_set is not None:
                self._last_selected_preset_data = data
                metric_ids = custom_set.get("metric_ids", ())
                self._apply_page9_metric_selection(metric_ids)
                self.page9_preset_status.setText(
                    f"自定义指标集：{set_name} · 已加载 {len(metric_ids)} 项指标"
                )
                self._mark_stale()
            return

        preset_id = data
        preset = next(
            (item for item in self._page9_presets if item.preset_id == preset_id),
            None,
        )
        if preset is None:
            self.page9_preset_status.setText("自定义数据集配置：请手动选择指标")
            self._apply_page9_metric_selection(())
            return
        self._last_selected_preset_data = data
        if not getattr(preset, "availability", True):
            self.page9_preset_status.setText(
                f"Unavailable：{getattr(preset, 'unavailable_reason', None) or '当前来源不满足前置条件'}"
            )
            self._apply_page9_metric_selection(())
            return
        self.page9_preset_status.setText(
            f"{preset.description} · 仅填充数据集草稿，需保存并验证（v{preset.version}）"
        )
        metric_ids = set(getattr(preset, "metric_ids", ()))
        self._apply_page9_metric_selection(metric_ids)
        self.analysis_unit_combo.setCurrentText(
            str(getattr(preset, "recommended_analysis_unit", "CELL_SUMMARY"))
        )
        self._mark_stale()

    def _page9_aoi_split(self) -> bool:
        """True when the visible row grain splits each record by AOI."""

        return self._page9_row_identity() == "RECORDING_AOI_FACTOR"

    def _refresh_page9_metric_grain_policy(self) -> None:
        """Re-evaluate picker states for the current row grain.

        Metrics that the grain cannot represent are disabled and, if checked,
        deselected; the Page9 preflight panel states what was removed.
        """

        checkboxes = getattr(self, "_page9_metric_checkboxes", None)
        if not checkboxes:
            return
        aoi_split = self._page9_aoi_split()
        base_labels = getattr(self, "_page9_metric_base_labels", {})
        removed_condition: list[str] = []
        removed_aoi: list[str] = []
        for metric in self._page9_metrics:
            metric_id = str(metric.metric_id)
            checkbox = checkboxes.get(metric_id)
            if checkbox is None:
                continue
            state, reason = _page9_metric_picker_state(metric, aoi_split=aoi_split)
            base_label = base_labels.get(metric_id, metric_id)
            checkbox.setProperty("metricState", state)
            checkbox.set_page9_full_text(_page9_tagged_label(base_label, state))
            checkbox.setEnabled(state == PAGE9_METRIC_AVAILABLE)
            checkbox.setToolTip(
                f"{html_escape(base_label)}<br>"
                + _page9_metric_picker_tooltip(metric, state, reason)
            )
            if state != PAGE9_METRIC_AVAILABLE and checkbox.isChecked():
                checkbox.setChecked(False)
                if state == PAGE9_METRIC_CONDITION_ONLY:
                    removed_condition.append(metric_id)
                else:
                    removed_aoi.append(metric_id)
        notice_parts: list[str] = []
        if removed_condition:
            notice_parts.append(
                f"已移除 {len(removed_condition)} 个条件整体指标（按 AOI 拆分时不可用）"
            )
        if removed_aoi:
            notice_parts.append(
                f"已移除 {len(removed_aoi)} 个 AOI 指标（需要按 AOI 拆分的行粒度）"
            )
        notice = "；".join(notice_parts)
        notice_label = getattr(self, "page9_metric_policy_notice", None)
        if notice_label is not None:
            notice_label.setText(notice)
            notice_label.setVisible(bool(notice))

    def _apply_page9_metric_selection(self, metric_ids) -> None:
        aoi_split = self._page9_aoi_split()
        available_ids = {
            str(metric.metric_id)
            for metric in self._page9_metrics
            if _page9_metric_picker_state(metric, aoi_split=aoi_split)[0] == PAGE9_METRIC_AVAILABLE
        }
        ordered = [str(m) for m in metric_ids if str(m) in available_ids]
        self._page9_selected_metric_order = ordered
        selected_ids = set(ordered)
        self.page9_metric_search.clear()
        for metric_id, checkbox in self._page9_metric_checkboxes.items():
            checkbox.blockSignals(True)
            checkbox.setChecked(metric_id in selected_ids)
            checkbox.blockSignals(False)
            try:
                hidden = self.metric_catalog_widget.metric_checkbox(metric_id)
            except KeyError:
                continue
            hidden.blockSignals(True)
            hidden.setChecked(metric_id in selected_ids)
            hidden.blockSignals(False)
        if selected_ids:
            first_metric = next(
                (metric for metric in self._page9_metrics if metric.metric_id in selected_ids),
                None,
            )
            if first_metric is not None:
                index = self.individual_metric_combo.findData(first_metric.metric_id)
                if index >= 0:
                    self.individual_metric_combo.setCurrentIndex(index)
        else:
            self.individual_metric_combo.setCurrentIndex(-1)
        self._update_page9_metric_count()
        self._refresh_page9_formula()
        self._update_page9_compute_enabled()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()
        self._update_create_enabled()
        self._mark_stale()

    def _page9_participant_changed(self, index: int) -> None:
        if index < 0:
            return
        participant_id = self.page9_participant_combo.itemData(index)
        hidden_index = self.participant_combo.findData(participant_id)
        if hidden_index >= 0 and hidden_index != self.participant_combo.currentIndex():
            self.participant_combo.setCurrentIndex(hidden_index)

    def _participant_changed(self, _index: int) -> None:
        value = self.participant_combo.currentData()
        if value:
            self.participant_selected.emit(str(value))

    def _source_selection_changed(self) -> None:
        selected = self.source_table.model().selected_sources()
        self.recording_count_label.setText(f"{len(selected)} recordings selected")
        self.source_status_label.setText("Each selected recording has its own source snapshot." if selected else "No source snapshots pinned")
        self._sync_page9_inclusion_selection()
        self._update_page9_inclusion_count()
        self._refresh_page9_factor_inferences()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()
        self._update_create_enabled()
        self._mark_stale()

    def _page9_inclusion_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        recording_id = str(item.data(Qt.ItemDataRole.UserRole) or item.text())
        source = next((value for value in self._page9_sources if value.recording_id == recording_id), None)
        if source is None or not self._page9_source_selection_state(source)[0]:
            item.setCheckState(Qt.CheckState.Unchecked)
            return
        index = self.source_table.model().index(
            self.source_table.model().sources().index(source), 0
        )
        self.source_table.model().setData(index, item.checkState().value, Qt.ItemDataRole.CheckStateRole)
        self._refresh_selection_summary()

    def _sync_page9_inclusion_selection(self) -> None:
        selected_ids = {
            source.recording_id for source in self.source_table.model().selected_sources()
        }
        self.page9_inclusion_table.blockSignals(True)
        for row in range(self.page9_inclusion_table.rowCount()):
            item = self.page9_inclusion_table.item(row, 0)
            if item is not None:
                item.setCheckState(
                    Qt.CheckState.Checked
                    if str(item.data(Qt.ItemDataRole.UserRole) or item.text()) in selected_ids
                    else Qt.CheckState.Unchecked
                )
        self.page9_inclusion_table.blockSignals(False)

    def _update_page9_inclusion_count(self) -> None:
        selected = len(self.source_table.model().selected_sources())
        total = len(self._page9_sources)
        self.page9_inclusion_count.setText(f"{selected} / {total} 已纳入")
        eligible = sum(
            self._page9_source_selection_state(source)[0]
            for source in self._page9_sources
        )
        self.page9_select_all_button.setText("取消全选" if eligible and selected == eligible else "全选")
        self.page9_select_all_button.setEnabled(
            self._page9_sources_loaded and eligible > 0
        )
        self.page9_pager_label.setText(f"{len(self._page9_sources)} 条记录 · {eligible} 条可纳入")
        self.page9_scope_summary.setText(
            f"项目共 {len(self._page9_sources)} 条记录 · 可纳入 {eligible} 条 · 已选 {selected} 条"
        )
        self._refresh_page9_summary_cards()

    def _resize_page9_inclusion_table(self) -> None:
        """Keep the source list compact while still showing a few rows."""

        # The table now stretches to the card height; this only keeps a floor so
        # a short window still shows a few rows before scrolling.
        row_count = self.page9_inclusion_table.rowCount()
        visible_rows = min(max(row_count, 1), 5)
        row_height = self.page9_inclusion_table.verticalHeader().defaultSectionSize()
        header_height = self.page9_inclusion_table.horizontalHeader().height()
        height = header_height + (visible_rows * row_height) + 2
        self.page9_inclusion_table.setMinimumHeight(max(56, min(196, height)))

    def _page9_toggle_scope(self) -> None:
        self._page9_scope_collapsed = not self._page9_scope_collapsed
        expanded = not self._page9_scope_collapsed
        self.page9_scope_toggle_button.setText("收起列表" if expanded else "展开列表")
        self.page9_inclusion_search.setVisible(expanded)
        self.page9_inclusion_table.setVisible(expanded)
        self.page9_pager_label.setVisible(expanded)

    def _page9_select_all(self) -> None:
        sources = self.source_table.model().sources()
        selected = self.source_table.model().selected_sources()
        eligible = tuple(
            source for source in sources if self._page9_source_selection_state(source)[0]
        )
        select = len(selected) != len(eligible)
        for row, source in enumerate(sources):
            if not self._page9_source_selection_state(source)[0]:
                continue
            index = self.source_table.model().index(row, 0)
            self.source_table.model().setData(
                index,
                Qt.CheckState.Checked.value if select else Qt.CheckState.Unchecked.value,
                Qt.ItemDataRole.CheckStateRole,
            )
        self._update_page9_inclusion_count()

    def _page9_toggle_filter(self) -> None:
        self._page9_filter_ready_only = not self._page9_filter_ready_only
        self.page9_filter_button.setText(
            "筛选：可纳入" if self._page9_filter_ready_only else "筛选⌄"
        )
        self._page9_filter_rows(self.page9_inclusion_search.text())

    def _page9_filter_rows(self, text: str = "") -> None:
        needle = str(text or "").casefold().strip()
        for row in range(self.page9_inclusion_table.rowCount()):
            recording = self.page9_inclusion_table.item(row, 0)
            status = self.page9_inclusion_table.item(row, 2)
            recording_text = recording.text() if recording else ""
            recording_id = str(recording.data(Qt.ItemDataRole.UserRole) or "") if recording else ""
            matches_text = not needle or needle in recording_text.casefold() or needle in recording_id.casefold()
            matches_status = not self._page9_filter_ready_only or (
                status is not None and status.text() in {"可纳入", "就绪", "READY"}
            )
            self.page9_inclusion_table.setRowHidden(row, not (matches_text and matches_status))

    def _open_page9_metric_dialog(self) -> None:
        """Open the metric picker without mutating the current selection."""
        if not any(
            bool(getattr(metric, "availability", True)) for metric in self._page9_metrics
        ):
            return
        dialog = _Page9MetricSelectionDialog(
            self._page9_metrics,
            self._selected_page9_metric_ids(),
            self,
            aoi_split=self._page9_aoi_split(),
        )
        self._page9_metric_dialog = dialog
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._apply_page9_metric_selection(dialog.selected_metric_ids())

    def _page9_metric_changed(self, _state: int) -> None:
        current_checked = {
            metric_id
            for metric_id, checkbox in self._page9_metric_checkboxes.items()
            if checkbox.isChecked()
        }
        order = getattr(self, "_page9_selected_metric_order", []) or []
        new_order = [m for m in order if m in current_checked]
        for m in self._page9_metric_checkboxes:
            if m in current_checked and m not in new_order:
                new_order.append(m)
        self._page9_selected_metric_order = new_order

        selected = self._selected_page9_metric_ids()
        for metric_id, checkbox in self._page9_metric_checkboxes.items():
            try:
                hidden = self.metric_catalog_widget.metric_checkbox(metric_id)
            except KeyError:
                continue
            hidden.blockSignals(True)
            hidden.setChecked(checkbox.isChecked())
            hidden.blockSignals(False)
        if selected:
            combo_index = self.individual_metric_combo.findData(selected[0])
            if combo_index >= 0:
                self.individual_metric_combo.setCurrentIndex(combo_index)
        self._update_page9_metric_count()
        self._refresh_page9_formula()
        self._update_page9_compute_enabled()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_readiness_summary()
        self._update_create_enabled()
        self._mark_stale()

    def _page9_filter_metrics(self, text: str) -> None:
        needle = str(text or "").casefold().strip()
        visible_categories: set[str] = set()
        for metric_id, checkbox in self._page9_metric_checkboxes.items():
            metric = next((item for item in self._page9_metrics if item.metric_id == metric_id), None)
            label = self._page9_metric_label(metric) if metric is not None else metric_id
            visible = not needle or needle in metric_id.casefold() or needle in label.casefold()
            checkbox.setVisible(visible)
            if visible:
                visible_categories.add(self._page9_metric_category_by_id.get(metric_id, "其他"))
        for category, heading in self._page9_metric_category_headers.items():
            heading.setVisible(category in visible_categories)

    def _update_page9_metric_count(self) -> None:
        selected_ids = self._selected_page9_metric_ids()
        self.page9_metric_count_badge.setText(f"{len(selected_ids)} 已选")
        if not selected_ids:
            self.page9_metric_selection_summary.clear()
            self.page9_metric_selection_summary.setVisible(False)
            self._render_page9_selected_measure_cards(())
            self.page9_metric_empty_state.setVisible(True)
            self._page9_refresh_column_preview()
            self._refresh_selection_summary()
            self._refresh_page9_step_progress()
            return
        self.page9_metric_selection_summary.setVisible(False)
        self.page9_metric_empty_state.setVisible(False)
        labels = []
        for metric_id in selected_ids:
            measure = self._page9_measure_registry.get(metric_id)
            if measure is None:
                labels.append(metric_id)
            else:
                labels.append(f"{measure.name} ({measure.unit})")
        self.page9_metric_selection_summary.setText("、".join(labels))
        self._render_page9_selected_measure_cards(selected_ids)
        self._page9_refresh_column_preview()
        self._refresh_selection_summary()

    def _render_page9_selected_measure_cards(
        self,
        metric_ids: tuple[str, ...],
    ) -> None:
        """Render selected measures as compact row-major cards."""

        selected = tuple(dict.fromkeys(str(metric_id) for metric_id in metric_ids))
        for index in reversed(range(self.page9_metric_cards_layout.count())):
            self.page9_metric_cards_layout.takeAt(index)

        selected_set = set(selected)
        for metric_id in tuple(self.page9_metric_cards):
            if metric_id not in selected_set:
                card = self.page9_metric_cards.pop(metric_id)
                card.deleteLater()

        for index, metric_id in enumerate(selected):
            card = self.page9_metric_cards.get(metric_id)
            if card is None:
                name = self._metric_display_name(metric_id)
                card = _Page9SelectedMeasureCard(metric_id, name)
                card.remove_requested.connect(self._remove_page9_selected_measure)
                self.page9_metric_cards[metric_id] = card
            self.page9_metric_cards_layout.addWidget(card, index // 2, index % 2)

        self.page9_metric_cards_host.setVisible(bool(selected))

    def _remove_page9_selected_measure(self, metric_id: str) -> None:
        checkbox = self._page9_metric_checkboxes.get(str(metric_id))
        if checkbox is not None and checkbox.isChecked():
            checkbox.setChecked(False)

    def _selected_page9_metric_ids(self) -> tuple[str, ...]:
        active_set = {
            metric_id
            for metric_id, checkbox in self._page9_metric_checkboxes.items()
            if checkbox.isChecked()
        }
        order = getattr(self, "_page9_selected_metric_order", []) or []
        res = [m for m in order if m in active_set]
        for m in self._page9_metric_checkboxes:
            if m in active_set and m not in res:
                res.append(m)
        return tuple(res)

    def _update_page9_compute_enabled(self) -> None:
        # The legacy result-computation controls are retained only for API
        # compatibility; Page9 no longer runs application-side statistics.
        self.compute_individual_button.setEnabled(False)
        self.page9_run_analysis_button.setEnabled(False)

    def _page9_progress(self, task_id: str, progress) -> None:
        percent = getattr(progress, "percent", None)
        stage = getattr(progress, "stage", "") or "处理中"
        if percent is None:
            message = f"{stage}…"
        else:
            message = f"{stage} · {float(percent):.0f}%"
        self.page9_last_run_label.setText(message)

    def _page9_validation_progress(self, progress) -> None:
        percent = getattr(progress, "percent", None)
        stage = getattr(progress, "stage", "验证中") or "验证中"
        message = f"{stage} · {float(percent):.0f}%" if percent is not None else f"{stage}…"
        self.validation_label.setText(message)
        self.page9_last_run_label.setText(message)

    def _page9_task_cancelled(self, task_id: str) -> None:
        # P5: an export that ends (any way) must leave the button usable again.
        self._page9_export_in_progress = False
        self.page9_export_button.setEnabled(True)
        self.page9_export_button.setToolTip("")
        if hasattr(self, "page9_primary_action_button"):
            self.page9_primary_action_button.setEnabled(True)
            self.page9_primary_action_button.setToolTip("")
        if hasattr(self, "page9_export_notice_label"):
            self.page9_export_notice_label.setText("⚠ 任务已取消；已有 immutable 数据不会被覆盖")
            self.page9_export_notice_label.setStyleSheet("color: #b45309; font-size: 11px;")
            self.page9_export_notice_label.setVisible(True)
        if self._page9_preview_pipeline_stage:
            self._page9_fail_preview_pipeline(f"生成已取消：{task_id}")
            return
        self.page9_last_run_label.setText(f"已取消：{task_id}")
        self.page9_export_status.setText("任务已取消；已有 immutable 数据不会被覆盖")
        self._update_page9_compute_enabled()

    def _page9_error(self, error) -> None:
        self._page9_export_in_progress = False
        self.page9_export_button.setEnabled(True)
        self.page9_export_button.setToolTip("")
        if hasattr(self, "page9_primary_action_button"):
            self.page9_primary_action_button.setEnabled(True)
            self.page9_primary_action_button.setToolTip("")
        message = getattr(error, "message", str(error))
        error_code = str(getattr(error, "code", "") or "")
        if hasattr(self, "page9_export_notice_label"):
            self.page9_export_notice_label.setText(f"⚠ 操作失败：{message}")
            self.page9_export_notice_label.setStyleSheet("color: #b91c1c; font-size: 11px;")
            self.page9_export_notice_label.setVisible(True)
        if self._page9_preview_pipeline_stage:
            self._page9_fail_preview_pipeline(f"生成失败：{message}")
        self.page9_last_run_label.setText(f"操作失败：{message}")
        if "LEGACY_DATASET_REBUILD_REQUIRED" in error_code:
            self._page9_set_legacy_dataset_state(True)
            self.page9_export_status.setText(
                "旧版 v2 只能导出 Fully Long / Interchange；请点击“重新生成 v3 分析数据集”后再导出。"
            )
        else:
            self.page9_export_status.setText(f"操作失败：{message}")
        self._update_page9_compute_enabled()

    def _page9_export_finished(self, receipt) -> None:
        self._page9_export_in_progress = False
        self.page9_export_button.setEnabled(True)
        self.page9_export_button.setToolTip("")
        if hasattr(self, "page9_primary_action_button"):
            self.page9_primary_action_button.setEnabled(True)
            self.page9_primary_action_button.setToolTip("")
        self._dataset_export_receipts = (receipt,)
        output_directory = self._display_value(getattr(receipt, "output_directory", None))
        export_id = self._display_value(getattr(receipt, "export_id", None))
        artifact_checksums = getattr(receipt, "artifact_checksums", {}) or {}
        exported_filename = next(iter(artifact_checksums.keys()), "") if artifact_checksums else ""
        has_rtgct_bundle = any(
            "rtgct_bundle/" in str(name) or "_rtgct_bundle/" in str(name)
            for name in artifact_checksums
        )
        display_target = (
            "分析 CSV + RTGCT 图形与数据包"
            if has_rtgct_bundle
            else exported_filename or export_id
        )
        self.page9_export_status.setText(f"已导出：{display_target}\n{output_directory}")
        self.export_status_label.setText(f"Export {display_target} ready · {output_directory}")
        self.page9_last_run_label.setText(f"◷ 导出完成：{display_target}")
        if hasattr(self, "page9_export_notice_label"):
            self.page9_export_notice_label.setText(f"✓ 已导出：{display_target}（保存至 {output_directory}）")
            self.page9_export_notice_label.setStyleSheet("color: #15803d; font-size: 11px;")
            self.page9_export_notice_label.setVisible(True)

    def _set_page9_epoch_factor_summary(self, sources) -> None:
        """Build read-only factor definitions from the saved Epoch V2 design.

        The source DTO is populated by the V01 adapter, so this presentation
        layer never reads project files or asks the Epoch controller to mutate
        its own state.  V1 labels remain provenance and are not conditions.
        """
        # Epoch V2 is authoritative for the Statistics page.  Its design
        # contains the complete factor/level catalog, including levels that do
        # not yet have a section in a particular recording.  Reading only V1
        # labels/spans here made the first factor or the levels with no span
        # look like the whole design.
        v2_catalog = next(
            (
                getattr(source, "epoch_v2", None)
                for source in tuple(sources)
                if getattr(getattr(source, "epoch_v2", None), "design_revision_id", "")
                and tuple(getattr(getattr(source, "epoch_v2", None), "factors", ()) or ())
            ),
            None,
        )
        if v2_catalog is not None:
            definitions: list[FactorDefinition] = []
            for factor in sorted(
                tuple(getattr(v2_catalog, "factors", ()) or ()),
                key=lambda item: int(getattr(item, "order", 0) or 0),
            ):
                if not bool(getattr(factor, "active", True)):
                    continue
                levels = tuple(
                    FactorLevel(
                        level_id=str(getattr(level, "level_id", "") or ""),
                        display_name=str(
                            getattr(level, "display_name", "")
                            or getattr(level, "level_id", "")
                        ),
                        order=int(getattr(level, "order", 0) or 0),
                    )
                    for level in sorted(
                        tuple(getattr(factor, "levels", ()) or ()),
                        key=lambda item: int(getattr(item, "order", 0) or 0),
                    )
                    if bool(getattr(level, "active", True))
                    and str(getattr(level, "level_id", "") or "").strip()
                )
                factor_id = str(getattr(factor, "factor_id", "") or "").strip()
                if factor_id and levels:
                    definitions.append(
                        FactorDefinition(
                            factor_id=factor_id,
                            display_name=str(
                                getattr(factor, "display_name", "") or factor_id
                            ),
                            source_kind="EPOCH",
                            role="WITHIN_RECORDING",
                            levels=levels,
                        )
                    )

            condition_by_id = {
                str(getattr(condition, "condition_id", "") or ""): condition
                for condition in tuple(getattr(v2_catalog, "conditions", ()) or ())
            }
            section_counts: dict[str, int] = {}
            for section in tuple(getattr(v2_catalog, "sections", ()) or ()):
                condition_id = str(getattr(section, "condition_id", "") or "")
                section_counts[condition_id] = section_counts.get(condition_id, 0) + 1
            assignment_names: dict[tuple[str, str], list[str]] = {}
            for condition_id, condition in condition_by_id.items():
                condition_text = str(
                    getattr(condition, "display_name", "") or condition_id
                )
                suffix = f" · {section_counts.get(condition_id, 0)} 段"
                for factor_id, level_id in tuple(
                    getattr(condition, "assignments", ()) or ()
                ):
                    key = (str(factor_id), str(level_id))
                    assignment_names.setdefault(key, [])
                    value = condition_text + suffix
                    if value not in assignment_names[key]:
                        assignment_names[key].append(value)

            factor_assignments_by_recording: dict[str, list[FactorAssignment]] = {}
            for source in tuple(sources):
                source_catalog = getattr(source, "epoch_v2", None)
                if source_catalog is None or not getattr(source_catalog, "revision_id", ""):
                    continue
                source_condition_by_id = {
                    str(getattr(condition, "condition_id", "") or ""): condition
                    for condition in tuple(
                        getattr(source_catalog, "conditions", ()) or ()
                    )
                }
                subject_id = str(
                    getattr(source, "participant_id", "")
                    or getattr(source, "display_label", "")
                    or getattr(source, "recording_id", "")
                ).strip()
                recording_id = str(getattr(source, "recording_id", "") or "")
                seen_assignments: set[tuple[str, str]] = set()
                for section in tuple(getattr(source_catalog, "sections", ()) or ()):
                    condition = source_condition_by_id.get(
                        str(getattr(section, "condition_id", "") or "")
                    )
                    assignments = (
                        tuple(getattr(condition, "assignments", ()) or ())
                        if condition is not None
                        else ()
                    )
                    for factor_id, level_id in assignments:
                        assignment_key = (str(factor_id), str(level_id))
                        if not subject_id or assignment_key in seen_assignments:
                            continue
                        seen_assignments.add(assignment_key)
                        factor_assignments_by_recording.setdefault(recording_id, []).append(
                            FactorAssignment(
                                subject_id=subject_id,
                                factor_id=assignment_key[0],
                                level_id=assignment_key[1],
                            )
                        )

            self._page9_epoch_factor_source_ready = True
            self._page9_epoch_factor_definitions = tuple(definitions)
            # V2 sections carry their explicit single Factor-Level pair.
            # There is no V1 label binding to synthesize, and fabricating one
            # would reintroduce the single-label limitation.
            self._page9_epoch_label_bindings = ()
            self._page9_epoch_label_display_names = {}
            self._page9_factor_level_display_names = {
                (str(factor.factor_id), str(level.level_id)): self._page9_factor_level_text(
                    str(factor.display_name), str(level.display_name)
                )
                for factor in definitions
                for level in tuple(factor.levels)
            }
            self._page9_factor_assignment_names = {
                key: "、".join(values) for key, values in assignment_names.items()
            }
            self._page9_factor_assignments_by_recording = {
                recording_id: tuple(values)
                for recording_id, values in factor_assignments_by_recording.items()
                if recording_id
            }
            self._refresh_page9_factor_inferences(tuple(sources))
            self.factor_mapping_editor.set_factor_definitions(definitions, ())
            self._refresh_page9_factor_summary()
            self._refresh_page9_formula()
            self._refresh_page9_analysis_spec()
            return

        # V1 label names describe single labels, not complete multi-factor
        # assignments.  Keep them as source provenance only; they cannot seed
        # Page9 factor definitions or condition rows.
        self._page9_epoch_factor_source_ready = False
        self._page9_epoch_factor_definitions = ()
        self._page9_epoch_label_bindings = ()
        self._page9_epoch_label_display_names = {}
        self._page9_factor_level_display_names = {}
        self._page9_factor_assignment_names = {}
        self._page9_factor_assignments_by_recording = {}
        self._page9_factor_inferences = ()
        self.factor_mapping_editor.set_factor_definitions((), ())
        self._refresh_page9_factor_summary()
        self._refresh_page9_formula()
        self._refresh_page9_analysis_spec()
    def _page9_visible_factor_definitions(self) -> tuple[FactorDefinition, ...]:
        """Return only saved Epoch factors for the visible Page9 surface."""

        return self._page9_epoch_factor_definitions if self._page9_epoch_factor_source_ready else ()

    def _page9_visible_label_bindings(self) -> tuple[LabelFactorBinding, ...]:
        return self._page9_epoch_label_bindings if self._page9_epoch_factor_source_ready else ()

    def _refresh_page9_factor_inferences(self, sources=None) -> None:
        if not self._page9_epoch_factor_source_ready:
            self._page9_factor_inferences = ()
            return
        if sources is None:
            sources = self.source_table.model().selected_sources()
        selected_ids = {
            str(getattr(source, "recording_id", "")).strip()
            for source in tuple(sources)
            if str(getattr(source, "recording_id", "")).strip()
        }
        assignments = tuple(
            assignment
            for recording_id, values in self._page9_factor_assignments_by_recording.items()
            if recording_id in selected_ids
            for assignment in values
        )
        self._page9_factor_inferences = tuple(
            infer_factor_structure(
                factor.factor_id,
                (level.level_id for level in factor.levels),
                assignments,
            )
            for factor in self._page9_visible_factor_definitions()
        )

    def _refresh_page9_factor_summary(self) -> None:
        factors = self._page9_visible_factor_definitions()
        inference_by_factor = {
            inference.factor_id: inference
            for inference in self._page9_factor_inferences
        }
        bindings = {
            (binding.factor_id, binding.level_id): binding.source_id
            for binding in self._page9_visible_label_bindings()
        }
        if not factors:
            self.page9_factor_title.setText("暂无已保存的 Epoch 因子")
            self.page9_factor_source_label.setText(
                "来源：Label Epoch 已保存的项目实验设计 · 仅查看"
            )
            self.page9_factor_source_label.setToolTip(
                "因子、水平和区间在 Label Epoch 中定义；统计页读取已保存内容。"
            )
            self.page9_factor_structure_badge.setText("—")
            self.page9_factor_structure_badge.setVisible(False)
            rows: tuple[tuple[str, str], ...] = ()
        else:
            self.page9_factor_title.setText(
                "、".join(
                    f"{factor.display_name} · {len(factor.levels)} levels"
                    for factor in factors
                )
            )
            semantic_notes = []
            factor_type_labels = {
                "within": "Within-subject",
                "between": "Between-subject",
                "inconsistent": "Inconsistent",
                "unknown": "Unknown structure",
            }
            for factor in factors:
                inference = inference_by_factor.get(factor.factor_id)
                if inference is None:
                    semantic_notes.append(f"{factor.display_name}: Unknown structure")
                    continue
                completeness = inference.completeness
                semantic_notes.append(
                    f"{factor.display_name}: "
                    f"{factor_type_labels.get(inference.factor_type, inference.factor_type)} · "
                    f"{completeness.subjects_complete}/{completeness.subjects_total} complete"
                )
            self.page9_factor_source_label.setText(
                "来源：Label Epoch 已保存的项目实验设计 · 仅查看"
            )
            self.page9_factor_source_label.setToolTip(
                "因子、水平和区间在 Label Epoch 中维护；统计页仅读取，不在此处修改。"
                + ("\n" + "；".join(semantic_notes) if semantic_notes else "")
            )
            # The visible Page9 contract has no primary-factor concept.  The
            # old badge used to show only ``factors[0]`` and made a complete
            # multi-factor export look as if it were scoped to one factor.
            # Keep the badge compact, but make its scope explicit and retain
            # the per-factor structure details in the tooltip above.
            structure_states = tuple(
                {
                    "within": "Within",
                    "between": "Between",
                    "inconsistent": "Check",
                    "unknown": "Unknown",
                }.get(
                    getattr(inference_by_factor.get(factor.factor_id), "factor_type", "unknown"),
                    "Unknown",
                )
                for factor in factors
            )
            summary_state = (
                structure_states[0]
                if structure_states and all(state == structure_states[0] for state in structure_states)
                else "Mixed"
            )
            self.page9_factor_structure_badge.setText(
                f"{len(factors)} 个因子 · 全部水平"
            )
            self.page9_factor_structure_badge.setToolTip(
                "导出范围：全部因子与全部已定义水平\n"
                + "；".join(semantic_notes)
                + f"\n结构摘要：{summary_state}"
            )
            self.page9_factor_structure_badge.setVisible(False)
            rows = tuple(
                (
                    (
                        f"{factor.display_name}\n{len(factor.levels)} levels"
                        if level_index == 0
                        else ""
                    ),
                    self._page9_factor_assignment_names.get(
                        (factor.factor_id, level.level_id),
                        bindings.get((factor.factor_id, level.level_id), "未绑定 Epoch"),
                    ),
                )
                for factor in factors
                for level_index, level in enumerate(factor.levels)
            )
        while len(self._page9_factor_rows) < len(rows):
            row = len(self._page9_factor_rows) + 1
            level_label = QLabel("—", objectName="page9BodyText")
            level_label.setWordWrap(True)
            epoch_label = QLabel("—", objectName="page9Chip")
            epoch_label.setWordWrap(True)
            epoch_label.setFixedWidth(216)
            self.page9_factor_grid.addWidget(level_label, row, 0)
            self.page9_factor_grid.addWidget(epoch_label, row, 1)
            self._page9_factor_rows.append((level_label, epoch_label))
        # These controls remain as compatibility attributes for old recipe
        # integrations, but the Page9 factor surface is inspection-only.
        self.page9_add_level_button.setEnabled(False)
        self.page9_add_factor_button.setEnabled(False)
        self.page9_add_level_button.setVisible(False)
        self.page9_add_factor_button.setVisible(False)
        for index, (level_label, epoch_label) in enumerate(self._page9_factor_rows):
            if index < len(rows):
                level_text, epoch_text = rows[index]
                level_label.setText(level_text)
                epoch_label.setText(epoch_text)
                level_label.show()
                epoch_label.show()
            else:
                level_label.hide()
                epoch_label.hide()
        self._refresh_page9_factor_tables()

    def _refresh_page9_factor_tables(self) -> None:
        """Render the factor hierarchy and recording-level condition coverage."""

        factors = self._page9_visible_factor_definitions()
        self.page9_design_factor_count.setText(
            f"{len(factors)} 个因子 · {sum(len(factor.levels) for factor in factors)} 个水平"
        )
        if factors:
            self.page9_design_factor_table.setVisible(True)
            self.page9_design_factor_empty.setVisible(False)
            self.page9_design_factor_table.setRowCount(len(factors))
            for row, factor in enumerate(factors):
                factor_item = QTableWidgetItem(str(factor.display_name))
                factor_item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_TEXT)))
                factor_item.setToolTip(str(factor.display_name))
                levels = tuple(factor.levels)
                level_text = "  ·  ".join(str(level.display_name) for level in levels)
                levels_item = QTableWidgetItem(level_text)
                levels_item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_MUTED)))
                levels_item.setToolTip("、".join(str(level.display_name) for level in levels))
                self.page9_design_factor_table.setItem(row, 0, factor_item)
                self.page9_design_factor_table.setItem(row, 1, levels_item)
            self.page9_design_factor_table.resizeRowsToContents()
        else:
            self.page9_design_factor_table.setRowCount(0)
            self.page9_design_factor_table.setVisible(False)
            self.page9_design_factor_empty.setVisible(True)

        self._render_page9_condition_coverage()

    # Upper bound for Factor-Level rows rendered in one pass. Larger designs
    # stay paginated in the catalog module and report the truncation instead of
    # blocking the GUI thread; the dataset still includes all active pairs.
    _PAGE9_DESIGN_ROW_LIMIT = 500

    def _add_page9_design_condition_rows(
        self,
        rows: dict,
        *,
        visible_factors: tuple = (),
        multiple_design_revisions: bool = False,
    ) -> int:
        """Add one row per active Factor-Level pair; return the design size.

        Persisted conditions keep the label built from their own catalog; a
        pair that has not been annotated yet is added explicitly and marked as
        an expected cell, so an unannotated design remains visible.
        """

        design_signatures: set = set()
        self._page9_design_signatures = frozenset()
        catalog = next(
            (
                item
                for item in self._page9_epoch_v2_designs()
                if tuple(getattr(item, "factors", ()) or ())
            ),
            None,
        )
        self._page9_condition_catalog_note = ""
        if catalog is None:
            return 0
        design_revision_id = str(getattr(catalog, "design_revision_id", "") or "")
        visible_levels_by_factor_id = {
            str(getattr(factor, "factor_id", "") or ""): {
                str(getattr(level, "level_id", "") or "")
                for level in tuple(getattr(factor, "levels", ()) or ())
            }
            for factor in visible_factors
        }
        factors = tuple(
            replace(
                factor,
                levels=tuple(
                    level
                    for level in tuple(getattr(factor, "levels", ()) or ())
                    if bool(getattr(level, "active", True))
                    and (
                        not visible_factors
                        or str(getattr(level, "level_id", "") or "")
                        in visible_levels_by_factor_id.get(
                            str(getattr(factor, "factor_id", "") or ""), set()
                        )
                    )
                ),
            )
            for factor in tuple(getattr(catalog, "factors", ()) or ())
            if bool(getattr(factor, "active", True))
            and any(
                bool(getattr(level, "active", True))
                and (
                    not visible_factors
                    or str(getattr(level, "level_id", "") or "")
                    in visible_levels_by_factor_id.get(
                        str(getattr(factor, "factor_id", "") or ""), set()
                    )
                )
                for level in tuple(getattr(factor, "levels", ()) or ())
            )
        )
        if visible_factors:
            active_factor_ids = {
                str(getattr(factor, "factor_id", "") or "")
                for factor in visible_factors
            }
            factors = tuple(
                factor
                for factor in factors
                if str(getattr(factor, "factor_id", "") or "") in active_factor_ids
            )
        saved_conditions = tuple(
            condition
            for item in self._page9_epoch_v2_catalogs()
            for condition in (getattr(item, "conditions", ()) or ())
        )
        page = build_condition_catalog_preview(
            factors,
            saved_conditions,
            offset=0,
            limit=self._PAGE9_DESIGN_ROW_LIMIT,
            max_combinations=self._PAGE9_DESIGN_ROW_LIMIT,
        )
        # Keep expected and saved rows on the same single-pair label format.
        factor_names = {
            str(getattr(factor, "factor_id", "") or ""): str(
                getattr(factor, "display_name", "")
                or getattr(factor, "factor_id", "")
                or ""
            )
            for factor in factors
        }
        level_names = {
            (
                str(getattr(factor, "factor_id", "") or ""),
                str(getattr(level, "level_id", "") or ""),
            ): str(
                getattr(level, "display_name", "")
                or getattr(level, "level_id", "")
                or ""
            )
            for factor in factors
            for level in tuple(getattr(factor, "levels", ()) or ())
        }
        for combination in page.rows:
            signature = (("__v2__", design_revision_id), *combination.assignments)
            design_signatures.add(signature)
            label = "  ".join(
                f"{factor_names.get(factor_id, factor_id)} = "
                f"{level_names.get((factor_id, level_id), level_id)}"
                for factor_id, level_id in combination.assignments
            ) or combination.display_name
            if multiple_design_revisions and design_revision_id:
                label = (
                    f"{label} · 设计 "
                    f"{self._page9_compact_identifier(design_revision_id)}"
                )
            if not combination.is_saved:
                # An expected cell must never be presented as saved data.
                label = f"{label} · 预期条件"
            rows.setdefault(signature, label)
        if page.truncated:
            self._page9_condition_catalog_note = (
                f"仅预览前 {len(page.rows)} 行（上限 {self._PAGE9_DESIGN_ROW_LIMIT} 行，导出将包含全部 {page.total_combinations} 个因子水平条件）"
            )
        self._page9_design_signatures = frozenset(design_signatures)
        return page.total_combinations

    def _render_page9_condition_coverage(self) -> None:
        """Build a condition-by-recording matrix from all persisted source catalogs."""

        sources = tuple(self._page9_sources)
        recording_labels = [
            str(
                getattr(source, "display_label", "")
                or getattr(source, "participant_id", "")
                or getattr(source, "recording_id", "")
                or "Recording"
            )
            for source in sources
        ]
        label_counts: dict[str, int] = {}
        for label in recording_labels:
            label_counts[label] = label_counts.get(label, 0) + 1
        headers = [
            label
            if label_counts[label] == 1
            else f"{label} · {str(getattr(source, 'recording_id', ''))[-6:]}"
            for source, label in zip(sources, recording_labels)
        ]
        self.page9_condition_matrix.setColumnCount(1 + len(sources))
        self.page9_condition_matrix.setHorizontalHeaderLabels(("实验条件", *headers))
        self.page9_condition_matrix.setColumnWidth(0, 204)
        for column in range(1, 1 + len(sources)):
            self.page9_condition_matrix.setColumnWidth(column, 112)

        rows: dict[tuple[tuple[str, str], ...], str] = {}
        intervals_by_cell: dict[tuple[tuple[tuple[str, str], ...], str], list[tuple[int, int]]] = {}
        present_by_recording: dict[str, set[tuple[tuple[str, str], ...]]] = {}
        finalized_by_recording: dict[str, bool] = {}
        has_v2_by_recording: dict[str, bool] = {}

        def condition_label(signature: tuple[tuple[str, str], ...]) -> str:
            return "  ×  ".join(f"{factor} = {level}" for factor, level in signature)

        visible_factors = self._page9_visible_factor_definitions()
        factor_order = {
            str(factor.display_name): index
            for index, factor in enumerate(visible_factors)
        }
        level_order = {
            (str(factor.display_name), str(level.display_name)): int(level.order)
            for factor in visible_factors
            for level in tuple(factor.levels)
        }
        factor_id_order = {
            str(factor.factor_id): index
            for index, factor in enumerate(visible_factors)
        }
        level_id_order = {
            (str(factor.factor_id), str(level.level_id)): int(level.order)
            for factor in visible_factors
            for level in tuple(factor.levels)
        }

        def order_signature(signature):
            if len(signature) == 1 and signature[0][0] == "__v2_condition__":
                return ((len(factor_order), 0, signature[0][1].casefold()),)
            if signature and signature[0][0] == "__v2__":
                return tuple(
                    (
                        factor_id_order.get(factor_id, len(factor_id_order)),
                        level_id_order.get((factor_id, level_id), 0),
                        factor_id.casefold(),
                        level_id.casefold(),
                    )
                    for factor_id, level_id in signature[1:]
                )
            return tuple(
                (
                    factor_order.get(factor_name, len(factor_order)),
                    level_order.get((factor_name, level_name), 0),
                    factor_name.casefold(),
                    level_name.casefold(),
                )
                for factor_name, level_name in signature
            )

        design_revision_ids = {
            str(getattr(getattr(source, "epoch_v2", None), "design_revision_id", "") or "")
            for source in sources
            if getattr(getattr(source, "epoch_v2", None), "design_revision_id", "")
        }
        design_revision_ids.discard("")
        multiple_design_revisions = len(design_revision_ids) > 1

        # The active Factor-Level catalog is the authoritative row set. A pair
        # that has no persisted condition yet is still a cell the experiment needs;
        # hiding it made "two factors are defined" look like "0 conditions".
        design_total = self._add_page9_design_condition_rows(
            rows,
            visible_factors=visible_factors,
            multiple_design_revisions=multiple_design_revisions,
        )

        for source in sources:
            recording_id = str(getattr(source, "recording_id", "") or "")
            if not recording_id:
                continue
            present_by_recording.setdefault(recording_id, set())
            catalog = getattr(source, "epoch_v2", None)
            has_v2 = bool(catalog is not None and getattr(catalog, "revision_id", ""))
            has_v2_by_recording[recording_id] = has_v2
            finalized_by_recording[recording_id] = bool(
                getattr(catalog, "finalized", False)
            ) if has_v2 else True

            if has_v2:
                conditions = tuple(getattr(catalog, "conditions", ()) or ())
                sections_by_condition: dict[str, list[tuple[int, int]]] = {}
                for section in tuple(getattr(catalog, "sections", ()) or ()):
                    condition_id = str(getattr(section, "condition_id", "") or "")
                    start = getattr(section, "start_frame_idx", None)
                    end = getattr(section, "end_frame_idx", None)
                    if condition_id and start is not None and end is not None:
                        sections_by_condition.setdefault(condition_id, []).append(
                            (int(start), int(end))
                        )
                if conditions:
                    for condition in conditions:
                        signature = self._page9_v2_condition_signature(condition, catalog)
                        label = self._page9_v2_condition_label(condition, catalog)
                        design_revision_id = str(
                            getattr(catalog, "design_revision_id", "") or ""
                        )
                        if multiple_design_revisions and design_revision_id:
                            label = (
                                f"{label} · 设计 "
                                f"{self._page9_compact_identifier(design_revision_id)}"
                            )
                        rows.setdefault(signature, label)
                        present_by_recording[recording_id].add(signature)
                        condition_id = str(
                            getattr(condition, "condition_id", "") or ""
                        )
                        intervals_by_cell.setdefault((signature, recording_id), []).extend(
                            sections_by_condition.get(condition_id, ())
                        )
                    continue
                if tuple(getattr(catalog, "sections", ()) or ()):
                    # Preserve sections whose condition catalog is incomplete;
                    # expose their stable ID instead of dropping the data.
                    for condition_id, intervals in sections_by_condition.items():
                        design_revision_id = str(
                            getattr(catalog, "design_revision_id", "") or ""
                        )
                        signature = ((
                            "__v2_condition__",
                            f"{design_revision_id}::{condition_id}",
                        ),)
                        condition_label = condition_id
                        if multiple_design_revisions and design_revision_id:
                            condition_label = (
                                f"{condition_label} · 设计 "
                                f"{self._page9_compact_identifier(design_revision_id)}"
                            )
                        rows.setdefault(signature, condition_label)
                        present_by_recording[recording_id].add(signature)
                        intervals_by_cell.setdefault((signature, recording_id), []).extend(
                            intervals
                        )
                    continue

        ordered_signatures = sorted(rows, key=order_signature)
        covered_signatures = {
            signature
            for signatures in present_by_recording.values()
            for signature in signatures
        }
        if design_total:
            saved_rows = sum(
                1
                for signature in ordered_signatures
                if signature in covered_signatures
                and signature in self._page9_design_signatures
            )
            # Count only saved active pairs; legacy composites remain visible
            # with a reselection marker but do not count as valid pair coverage.
            count_text = f"{design_total} 个因子水平条件 · 已标注 {saved_rows}"
            note = str(getattr(self, "_page9_condition_catalog_note", "") or "")
            if note:
                count_text = f"{count_text} · {note}"
            self.page9_condition_count.setText(count_text)
        else:
            self.page9_condition_count.setText(f"{len(ordered_signatures)} 个条件")
        self.page9_condition_matrix.setRowCount(len(ordered_signatures))
        self.page9_condition_matrix.setVisible(bool(ordered_signatures))
        self.page9_condition_empty.setVisible(not bool(ordered_signatures))
        self.page9_condition_empty.setText(
            "尚无已保存的 V2 实验条件区间。请在 Label Epoch 中补充条件区间。"
        )

        interval_role = int(Qt.ItemDataRole.UserRole) + 1
        for row, signature in enumerate(ordered_signatures):
            label = rows[signature]
            condition_item = QTableWidgetItem(label)
            condition_item.setForeground(QBrush(QColor(ANALYSIS_LIGHT_TEXT)))
            tooltip = label
            if label.startswith("需重选 · "):
                tooltip += "\n历史复合 Epoch 条件已保留，请手动编辑区间并选择一个因子和一个水平后重新保存。"
            condition_item.setToolTip(tooltip)
            self.page9_condition_matrix.setItem(row, 0, condition_item)
            for column, source in enumerate(sources, start=1):
                recording_id = str(getattr(source, "recording_id", "") or "")
                ready = str(getattr(source, "status", "") or "").upper() == "READY"
                intervals = tuple(
                    sorted(intervals_by_cell.get((signature, recording_id), ()))
                )
                present = signature in present_by_recording.get(recording_id, set())
                finalized = finalized_by_recording.get(recording_id, True)
                if intervals:
                    cell_text = f"{len(intervals)} 段"
                    if not finalized:
                        cell_text = f"未确认 · {cell_text}"
                    elif not ready:
                        cell_text = f"{cell_text} · 不可纳入"
                    cell_color = ANALYSIS_LIGHT_ACCENT if ready and finalized else ANALYSIS_LIGHT_MUTED
                    cell_background = "#EEF4FF" if ready and finalized else "#F6F3EC"
                elif not ready:
                    cell_text = "不可纳入"
                    cell_color = ANALYSIS_LIGHT_MUTED
                    cell_background = "#F6F3EC"
                elif not finalized:
                    cell_text = "未确认"
                    cell_color = ANALYSIS_LIGHT_MUTED
                    cell_background = "#F6F3EC"
                elif (
                    signature in self._page9_design_signatures
                    or present
                    or not has_v2_by_recording.get(recording_id, False)
                ):
                    # A design cell the recording has not annotated yet is
                    # "未标注"; only a condition that exists elsewhere but not
                    # here is "无此条件".
                    cell_text = "未标注"
                    cell_color = ANALYSIS_LIGHT_MUTED
                    cell_background = ANALYSIS_LIGHT_CARD
                else:
                    cell_text = "无此条件"
                    cell_color = ANALYSIS_LIGHT_MUTED
                    cell_background = ANALYSIS_LIGHT_CARD
                item = QTableWidgetItem(cell_text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setForeground(QBrush(QColor(cell_color)))
                item.setBackground(QBrush(QColor(cell_background)))
                item.setData(interval_role, intervals)
                detail = "\n".join(
                    f"{start:06d}–{end:06d}" for start, end in intervals
                )
                tooltip_lines = [
                    f"条件：{label}",
                    f"Recording：{headers[column - 1]}",
                    f"状态：{cell_text}",
                ]
                if detail:
                    tooltip_lines.extend(("点击查看区间", detail))
                item.setToolTip("\n".join(tooltip_lines))
                self.page9_condition_matrix.setItem(row, column, item)
        self.page9_condition_matrix.resizeRowsToContents()

    def _page9_condition_matrix_cell_clicked(self, row: int, column: int) -> None:
        if column <= 0:
            return
        item = self.page9_condition_matrix.item(row, column)
        condition_item = self.page9_condition_matrix.item(row, 0)
        if item is None or condition_item is None:
            return
        intervals = tuple(
            item.data(int(Qt.ItemDataRole.UserRole) + 1) or ()
        )
        if not intervals:
            return
        header = self.page9_condition_matrix.horizontalHeaderItem(column)
        recording_label = header.text() if header is not None else "Recording"
        self._show_page9_condition_intervals(
            condition_item.text(), recording_label, intervals
        )

    def _show_page9_condition_intervals(self, condition: str, recording: str, intervals) -> None:
        """Show a compact, read-only list of all spans in a matrix cell."""

        values = tuple(intervals or ())
        dialog = QDialog(self)
        dialog.setObjectName("page9CoverageDetailDialog")
        if is_analysis_light_widget(self):
            dialog.setProperty("analysisLightTheme", True)
        dialog.setWindowTitle("Epoch 区间")
        dialog.setMinimumWidth(440)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(20, 18, 20, 16)
        dialog_layout.setSpacing(10)
        dialog_layout.addWidget(
            QLabel(condition, objectName="page9CoverageDetailTitle")
        )
        dialog_layout.addWidget(
            QLabel(
                f"{recording} · 共 {len(values)} 段已标注区间",
                objectName="page9CoverageDetailMeta",
            )
        )
        table = QTableWidget(len(values), 2)
        table.setObjectName("page9CoverageDetailTable")
        table.setHorizontalHeaderLabels(("序号", "Frame 区间"))
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setObjectName("page9TableHeader")
        table.horizontalHeader().setFixedHeight(28)
        self._style_page9_table_header(table.horizontalHeader())
        table.setColumnWidth(0, 70)
        table.setColumnWidth(1, 300)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.setMaximumHeight(min(260, 32 + len(values) * 30))
        for index, (start, end) in enumerate(values, start=1):
            number_item = QTableWidgetItem(str(index))
            number_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            range_item = QTableWidgetItem(f"{int(start):06d} – {int(end):06d}")
            range_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(index - 1, 0, number_item)
            table.setItem(index - 1, 1, range_item)
        dialog_layout.addWidget(table)
        close_button = QPushButton("关闭", objectName="page9OutlineButton")
        close_button.clicked.connect(dialog.accept)
        dialog_layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def _refresh_page9_formula(self) -> None:
        metric_id = self._selected_page9_metric_ids()[0] if self._selected_page9_metric_ids() else self.individual_metric_combo.currentData()
        if not metric_id:
            self.page9_formula.setText("选择数据集与指标后生成")
            return
        factor = self._factor_display_name()
        measure = self._page9_measure_registry.get(str(metric_id))
        aggregation = measure.default_aggregation if measure is not None else "mean"
        self.page9_formula.setText(
            f"{self._metric_display_name(metric_id)} → {factor}（{aggregation} · dataset cell）"
        )

    def _page9_analysis_unit_changed(self, _index: int) -> None:
        """Keep the Page9 semantic snapshot aligned with the legacy combo."""

        value = self.analysis_unit_combo.currentData() or self.analysis_unit_combo.currentText()
        # A legacy caller changed the hidden compatibility combo.  Let that
        # explicit change update the visible selector; visible user choices
        # are otherwise the source of truth for dataset dimensions.
        self._page9_builder_unit_touched = False
        visible_value = {
            "CELL_SUMMARY": "RECORDING_FACTOR",
            "EVENT": "EVENT",
            "FRAME": "EVENT",
        }.get(str(value), str(value))
        builder_index = self.page9_builder_unit_combo.findData(visible_value)
        if builder_index >= 0 and builder_index != self.page9_builder_unit_combo.currentIndex():
            self.page9_builder_unit_combo.blockSignals(True)
            self.page9_builder_unit_combo.setCurrentIndex(builder_index)
            self.page9_builder_unit_combo.blockSignals(False)
        self._refresh_page9_analysis_spec()

    def _page9_builder_unit_changed(self, _index: int) -> None:
        self._page9_builder_unit_touched = True
        value = str(self.page9_builder_unit_combo.currentData() or "")
        legacy_value = {
            "SUBJECT_FACTOR_AOI": "CELL_SUMMARY",
            "SUBJECT_FACTOR": "CELL_SUMMARY",
            "RECORDING_FACTOR": "CELL_SUMMARY",
            "EVENT": "EVENT",
        }.get(value, value)
        hidden_index = self.analysis_unit_combo.findData(legacy_value)
        if hidden_index < 0:
            hidden_index = self.analysis_unit_combo.findText(str(legacy_value))
        if hidden_index >= 0 and hidden_index != self.analysis_unit_combo.currentIndex():
            self.analysis_unit_combo.blockSignals(True)
            self.analysis_unit_combo.setCurrentIndex(hidden_index)
            self.analysis_unit_combo.blockSignals(False)
        self._refresh_page9_analysis_spec()
        self._refresh_page9_dataset_spec()

    def _page9_builder_compare_changed(self, _index: int) -> None:
        self._refresh_page9_analysis_spec()
        self._refresh_page9_dataset_spec()

    def _page9_builder_group_changed(self, _index: int) -> None:
        # Compatibility signal only.  The Page9 dataset always contains all
        # factors and levels; this hidden control cannot narrow the export.
        self._page9_builder_group_touched = False
        self._refresh_page9_analysis_spec()
        self._refresh_page9_dataset_spec()

    def _page9_dataset_controls_changed(self, _index: int = -1) -> None:
        self._refresh_page9_metric_grain_policy()
        self._refresh_page9_analysis_spec()
        self._refresh_page9_dataset_spec()
        self._refresh_page9_readiness_summary()

    def _page9_export_target_changed(self, _index: int = -1) -> None:
        """Apply the target's recommended data shape without changing layout.

        The combo still exposes all targets as CSV projections.  SPSS/JASP/
        jamovi default to a repeated-measures Psychology Wide view, whereas
        General/R/Python default to the analysis-ready cell table.  Users can
        always switch to the other explicit representation afterwards.
        """

        self._page9_dataset_controls_changed()

    def _page9_layout_changed(self, source: str) -> None:
        """Keep the builder and Export Center layout selectors in lockstep."""

        if source == "builder":
            value = self.page9_builder_layout_combo.currentData()
            target = self.page9_export_layout_combo
        else:
            value = self.page9_export_layout_combo.currentData()
            target = self.page9_builder_layout_combo
        index = target.findData(value)
        if index >= 0 and index != target.currentIndex():
            target.blockSignals(True)
            target.setCurrentIndex(index)
            target.blockSignals(False)
        self._refresh_page9_dataset_spec()
        self._refresh_page9_readiness_summary()

    def _refresh_page9_builder(self) -> None:
        """Refresh dataset-oriented controls without changing source data."""

        selected_metric_ids = self._selected_page9_metric_ids()
        metric_ids = selected_metric_ids or (
            (str(self.individual_metric_combo.currentData()),)
            if self.individual_metric_combo.currentData()
            else ()
        )
        measures = tuple(
            self._page9_measure_registry[metric_id]
            for metric_id in metric_ids
            if metric_id in self._page9_measure_registry
        )
        if not measures:
            self.page9_builder_measure_value.setText("尚未选择指标")
            self.page9_builder_measure_value.setToolTip("")
            self.page9_builder_aggregation_label.setText("聚合逻辑：选择指标后生成")
            self.page9_builder_recommendation_label.setText("数据集建议：等待指标与因子")
        else:
            measure_labels = tuple(
                f"{measure.name} · {measure.unit}" for measure in measures
            )
            full_measure_text = "；".join(measure_labels)
            visible_measure_text = full_measure_text
            if len(measure_labels) > 2:
                visible_measure_text = (
                    "；".join(measure_labels[:2])
                    + f"；等 {len(measure_labels) - 2} 个"
                )
            self.page9_builder_measure_value.setText(visible_measure_text)
            self.page9_builder_measure_value.setToolTip(
                f"已选指标：{full_measure_text}"
            )
            self.page9_builder_aggregation_label.setText(
                "聚合逻辑："
                + "；".join(
                    f"{measure.name} → {measure.default_aggregation}"
                    for measure in measures
                )
                + "（每个 analysis unit 内聚合）"
            )
            self.page9_builder_recommendation_label.setText(
                "数据集建议：默认以 recording × 全部 factor/level 生成一行一个 condition cell；"
                "需要 AOI 时再按 AOI 分行，只做数据质量检查，不执行推断统计。"
            )

        hidden_unit = str(
            self.analysis_unit_combo.currentData()
            or self.analysis_unit_combo.currentText()
            or "CELL_SUMMARY"
        )
        visible_unit = {
            # The plan's default is one recording × Factor-Level pair. AOI
            # remains an explicit opt-in dimension instead of silently
            # collapsing repeated recordings at subject level.
            "CELL_SUMMARY": "RECORDING_FACTOR",
            "FRAME": "EVENT",
        }.get(hidden_unit, hidden_unit)
        builder_unit_index = self.page9_builder_unit_combo.findData(visible_unit)
        if (
            not self._page9_builder_unit_touched
            and builder_unit_index >= 0
            and builder_unit_index != self.page9_builder_unit_combo.currentIndex()
        ):
            self.page9_builder_unit_combo.blockSignals(True)
            self.page9_builder_unit_combo.setCurrentIndex(builder_unit_index)
            self.page9_builder_unit_combo.blockSignals(False)

        factors = self._page9_visible_factor_definitions()
        if factors:
            factor_scope_parts = []
            for factor in factors:
                active_levels = tuple(
                    level
                    for level in tuple(getattr(factor, "levels", ()) or ())
                    if bool(getattr(level, "active", True))
                )
                level_text = "、".join(
                    str(getattr(level, "display_name", "") or level.level_id)
                    for level in active_levels
                ) or "无可用水平"
                factor_scope_parts.append(
                    f"{getattr(factor, 'display_name', factor.factor_id)}：{level_text}"
                )
            self.page9_builder_factor_scope_value.setText(
                "全部因子 · " + "；".join(factor_scope_parts)
            )
            self.page9_builder_factor_scope_value.setToolTip(
                "导出会保留所有因子和所有已定义水平；此处不再选择单一展开因子。"
            )
        else:
            self.page9_builder_factor_scope_value.setText("暂无已确认的 Epoch 因子")
            self.page9_builder_factor_scope_value.setToolTip(
                "请先在 Label Epoch 页面保存并确认项目实验设计。"
            )

        current_compare = self.page9_builder_compare_combo.currentData()
        self.page9_builder_compare_combo.blockSignals(True)
        self.page9_builder_compare_combo.clear()
        if not factors:
            self.page9_builder_compare_combo.add_colored_item(
                "暂无可用 Epoch 因子", "", "#AAB4C2"
            )
        else:
            inference_by_factor = {
                inference.factor_id: inference
                for inference in self._page9_factor_inferences
            }
            factor_type_labels = {
                "within": "Within-subject",
                "between": "Between-subject",
                "inconsistent": "Inconsistent",
                "unknown": "Unknown structure",
            }
            for factor in factors:
                self.page9_builder_compare_combo.add_colored_item(
                    f"{factor.display_name} · {len(factor.levels)} levels",
                    factor.factor_id,
                    "#8065F4",
                )
                index = self.page9_builder_compare_combo.count() - 1
                inference = inference_by_factor.get(factor.factor_id)
                if inference is not None:
                    self.page9_builder_compare_combo.setItemData(
                        index,
                        f"{factor_type_labels.get(inference.factor_type, inference.factor_type)} · "
                        f"{inference.completeness.subjects_complete}/"
                        f"{inference.completeness.subjects_total} complete",
                        Qt.ItemDataRole.ToolTipRole,
                    )
            compare_index = self.page9_builder_compare_combo.findData(current_compare)
            self.page9_builder_compare_combo.setCurrentIndex(compare_index if compare_index >= 0 else 0)
        self.page9_builder_compare_combo.blockSignals(False)

        # Keep the old group combo populated for compatibility callers, but
        # collapse it to one explicit all-factor state.  There is no valid
        # Page9 operation that drops a factor from the exported dataset.
        self.page9_builder_group_combo.blockSignals(True)
        self.page9_builder_group_combo.clear()
        self.page9_builder_group_combo.add_colored_item(
            "全部因子（全部水平）", "__all_factors__", "#2563EB"
        )
        self.page9_builder_group_combo.setCurrentIndex(0)
        self.page9_builder_group_combo.blockSignals(False)

        selected_sources = tuple(self.source_table.model().selected_sources())
        subject_ids = tuple(
            dict.fromkeys(
                str(getattr(source, "participant_id", "") or "").strip()
                for source in selected_sources
                if str(getattr(source, "participant_id", "") or "").strip()
            )
        )
        self.page9_builder_subject_key_label.setText(
            "Subject key："
            + (
                "subject_id · " + "、".join(subject_ids)
                if subject_ids
                else "缺少 subject_id；不会把 recording_id 当作 subject"
            )
        )
        aoi_count = sum(
            getattr(source, "aoi_mapping", None) is not None
            for source in selected_sources
        )
        self.page9_builder_aoi_label.setText(
            f"AOI：{aoi_count}/{len(selected_sources)} 个 recording 有 mapping snapshot"
            if selected_sources
            else "AOI：等待已验证的 mapping"
        )
        aoi_names = self._page9_selected_aoi_names(selected_sources)
        if aoi_names:
            full_aoi_text = "、".join(aoi_names)
            visible_aoi_text = full_aoi_text
            if len(aoi_names) > 2:
                visible_aoi_text = "、".join(aoi_names[:2]) + f"；等 {len(aoi_names) - 2} 个"
            self.page9_builder_aoi_value.setText(visible_aoi_text)
            self.page9_builder_aoi_value.setToolTip(
                "项目 AOI 定义（只读）：" + full_aoi_text
            )
        elif selected_sources:
            self.page9_builder_aoi_value.setText("未找到 AOI 定义")
            self.page9_builder_aoi_value.setToolTip(
                "当前 source 未返回项目 AOI catalog；请先在 AOI 页面确认已保存的定义。"
            )
        else:
            self.page9_builder_aoi_value.setText("尚未读取")
            self.page9_builder_aoi_value.setToolTip(
                "AOI 名称来自项目中已保存的 AOI 定义与 source catalog；Page9 仅用于检查，不在此处创建或修改 AOI。"
            )

        warnings: list[str] = []
        selected_unit = str(self.page9_builder_unit_combo.currentData() or "")
        if selected_unit == "EVENT":
            warnings.append(
                "Event rows 仅供数据检查；不要将 event 行直接当作独立被试观测（independence 提示）。"
            )
        missing_subject_count = sum(
            not str(getattr(source, "participant_id", "") or "").strip()
            for source in selected_sources
        )
        if missing_subject_count:
            warnings.append(f"{missing_subject_count} 个 recording 缺少 subject_id，无法保证被试级复现。")
        inference_by_factor = {
            inference.factor_id: inference
            for inference in self._page9_factor_inferences
        }
        for factor in factors:
            inference = inference_by_factor.get(factor.factor_id)
            if inference is None:
                continue
            if inference.factor_type == "inconsistent":
                warnings.append(f"{factor.display_name} 的被试 × level 结构不一致，请检查缺失 cell。")
            elif inference.completeness.subjects_incomplete:
                warnings.append(
                    f"{factor.display_name} 缺少 {inference.completeness.subjects_incomplete} 个完整被试 cell。"
                )
        self.page9_builder_warning_label.setText("\n".join(warnings))
        self.page9_builder_warning_label.setVisible(bool(warnings))
        self._refresh_page9_builder_summary()

    def _refresh_page9_builder_summary(self) -> None:
        """Render the derived output structure and current source readiness."""

        unit = self._page9_row_identity()
        row_labels = {
            "RECORDING_WIDE": "每个 Recording（宽表）",
            "RECORDING_FACTOR": "Recording × 全部因子 × 水平",
            "RECORDING_AOI_FACTOR": "Recording × AOI × 全部因子 × 水平",
            "SUBJECT_FACTOR": "Subject × 条件",
            "SUBJECT_FACTOR_AOI": "Subject × 条件 × AOI",
            "EVENT": "逐事件",
        }
        row_label = row_labels.get(unit, "每个 Recording（宽表）")
        self.page9_builder_row_summary_value.setText(row_label)
        self.page9_builder_row_summary_value.setToolTip(
            self._page9_dataset_dimension_text()
        )

        factors = self._page9_visible_factor_definitions()
        factor_count = len(factors)
        condition_count = self._page9_design_condition_count()
        level_count = sum(
            sum(
                bool(getattr(level, "active", True))
                for level in tuple(getattr(factor, "levels", ()) or ())
            )
            for factor in factors
        )
        self.page9_builder_condition_summary_value.setText(
            f"{factor_count} 因子 · {condition_count} 个条件"
            if factors
            else "等待 Epoch 设计"
        )
        self.page9_builder_condition_summary_value.setToolTip(
            f"{factor_count} 个因子，共 {level_count} 个水平，合计 {condition_count} 个因子水平条件。"
            if factors
            else self.page9_builder_factor_scope_value.text()
        )

        metric_ids = self._selected_page9_metric_ids() or tuple(
            self.metric_catalog_widget.selected_metric_ids()
        )
        self.page9_builder_measure_summary_value.setText(
            f"{len(metric_ids)} 项" if metric_ids else "未选择"
        )
        self.page9_builder_measure_summary_value.setToolTip(
            "、".join(self._metric_display_name(metric_id) for metric_id in metric_ids)
        )

        selected_sources = tuple(self.source_table.model().selected_sources())
        mapped_count = sum(
            getattr(source, "aoi_mapping", None) is not None
            for source in selected_sources
        )
        aoi_grain = unit == "RECORDING_AOI_FACTOR"
        self.page9_builder_aoi_summary_value.setText(
            "等待 AOI 来源"
            if aoi_grain and not selected_sources
            else (
                f"事件 AOI · {mapped_count}/{len(selected_sources)} 来源映射就绪"
                if aoi_grain
                else "整体条件（无 AOI 分项）"
                if not selected_sources
                else (
                    f"整体条件 · {mapped_count}/{len(selected_sources)} 映射就绪"
                    if mapped_count
                    else "整体条件"
                )
            )
        )
        self.page9_builder_aoi_summary_value.setToolTip(
            "AOI 粒度按源固定的有效 fixation AOI 归属分配事件；帧展开不会重复计数事件。"
            if aoi_grain
            else "整体条件输出所选 recording 下各 Factor-Level 区间的指标，不拆分 AOI。"
        )
        if hasattr(self, "page9_aoi_source_summary"):
            self.page9_aoi_source_summary.setText(
                self.page9_builder_aoi_summary_value.text()
            )

        if self._page9_preview_pipeline_stage:
            stage_labels = {
                "saving": "正在保存配置…",
                "validating": "正在检查来源…",
                "materializing": "正在生成数据集…",
                "previewing": "正在加载预览…",
            }
            readiness = stage_labels.get(
                self._page9_preview_pipeline_stage, "正在准备预览…"
            )
        elif not selected_sources or not metric_ids:
            readiness = "等待 recording 与指标"
        elif (
            self._active_dataset_id()
            and self._saved
            and self._recipe_sha256
            and self._recipe_sha256 == self._validation_sha256
            and self._validation_error_count == 0
        ):
            readiness = "数据集已生成 · 可查看预览"
        elif self._active_dataset_id():
            readiness = "配置已变更 · 需重新生成"
        else:
            readiness = "配置已就绪 · 生成预览时将检查来源并确定实际输出行数"
        self.page9_builder_readiness_label.setText(readiness)
        if not self._page9_preview_pipeline_stage:
            self.page9_last_run_label.setText(readiness)
        if hasattr(self, "page9_preflight_card"):
            self._refresh_page9_preflight_presentation()

    def _refresh_page9_analysis_spec(self) -> None:
        """Project the current Page9 controls into validated ``AnalysisSpecV1``.

        The existing recipe/computation signals remain unchanged.  This
        snapshot is intentionally local to Page9 until the backend compiler is
        ready to consume it, which lets the semantic contract evolve without
        changing other routes.
        """

        metric_ids = self._selected_page9_metric_ids()
        selected_sources = tuple(self.source_table.model().selected_sources())
        if not metric_ids or not selected_sources:
            self._page9_analysis_spec = None
            self._page9_dataset_spec = None
            self.page9_preview_count.setText("等待选择来源与指标")
            self.page9_generate_preview_button.setEnabled(False)
            self._refresh_page9_builder()
            return
        factor_definitions = self._page9_visible_factor_definitions()
        # The visible two-choice grain is authoritative. Hidden legacy unit
        # controls remain available to old callers but cannot override it.
        unit = self._page9_dataset_dimensions()
        subject_ids = tuple(
            dict.fromkeys(
                str(getattr(source, "participant_id", "") or "").strip()
                for source in selected_sources
                if str(getattr(source, "participant_id", "") or "").strip()
            )
        )
        measure = self._page9_measure_registry.get(metric_ids[0])
        event_to_unit = measure.default_aggregation if measure is not None else "mean"
        # Page9 exports the complete project design.  The former single-group
        # selector remains only as a hidden compatibility widget, so this
        # legacy AnalysisSpec projection must still include every factor.
        group_by = tuple(
            f"factor:{factor.factor_id}"
            for factor in factor_definitions
            if str(getattr(factor, "factor_id", "") or "").strip()
        )
        try:
            self._page9_analysis_spec = build_analysis_spec(
                recording_ids=(
                    str(getattr(source, "recording_id", "")).strip()
                    for source in selected_sources
                    if str(getattr(source, "recording_id", "")).strip()
                ),
                subject_ids=subject_ids,
                measure_id=metric_ids[0],
                unit=unit,
                factor_inferences=self._page9_factor_inferences,
                group_by=group_by,
                event_to_unit=event_to_unit,
            )
        except ValueError:
            # Incomplete UI state remains representable as ``None`` rather
            # than exposing a partially validated spec to a future runner.
            self._page9_analysis_spec = None
        self._refresh_page9_builder()
        self._refresh_page9_dataset_spec()

    def page9_analysis_spec(self) -> AnalysisSpecV1 | None:
        """Return the legacy validated snapshot for old integrations.

        New code should call :meth:`page9_dataset_spec`; this compatibility
        view is never sent by a visible Page9 action to a statistics runner.
        """

        self._refresh_page9_analysis_spec()
        return self._page9_analysis_spec

    def _page9_metric_summary_text(self) -> str:
        metric_ids = self._selected_page9_metric_ids()
        if not metric_ids:
            return "—"
        labels = [
            self._metric_display_name(metric_id)
            for metric_id in metric_ids
        ]
        preview = "、".join(labels[:3])
        return f"{preview} 等 {len(labels)} 个" if len(labels) > 3 else preview

    #: Identity of a new statistics request.  One row per recording keeps a
    #: participant with several recordings as several rows; it is never
    #: inferred from the hidden legacy unit combo.
    PAGE9_DEFAULT_ROW_IDENTITY = "RECORDING_FACTOR"

    def _page9_row_identity(self) -> str:
        """Read the visible two-choice analysis-grain selector."""

        if hasattr(self, "page9_builder_grain_combo"):
            selected = str(self.page9_builder_grain_combo.currentData() or "").strip()
            if selected in {"RECORDING_FACTOR", "RECORDING_AOI_FACTOR"}:
                return selected
        return self.PAGE9_DEFAULT_ROW_IDENTITY

    def _page9_dataset_dimensions(self) -> tuple[str, ...]:
        factors = tuple(
            f"factor:{factor.factor_id}"
            for factor in self._page9_visible_factor_definitions()
        )
        row_identity = self._page9_row_identity()
        if row_identity == "RECORDING_AOI_FACTOR":
            base = ("recording", "aoi", *factors)
        elif row_identity == "SUBJECT_FACTOR":
            base = ("subject", *factors)
        elif row_identity == "SUBJECT_FACTOR_AOI":
            base = ("subject", *factors, "aoi")
        elif row_identity == "EVENT":
            base = ("subject", *factors, "event")
        else:
            # Recording-grain choices keep stable recording identity and all
            # selected factor/level columns.
            base = ("recording", *factors)
        return tuple(dict.fromkeys(base))

    def _page9_dataset_dimension_text(self) -> str:
        labels = {
            "subject": "Subject",
            "recording": "Recording",
            "session": "Session",
            "aoi": "AOI",
            "event": "Event",
        }
        factor_labels = {
            f"factor:{factor.factor_id}": str(factor.display_name)
            for factor in self._page9_visible_factor_definitions()
        }
        dimensions = self._page9_dataset_dimensions()
        if not dimensions:
            return "—"
        return " × ".join(
            labels.get(item, factor_labels.get(item, item.removeprefix("factor:")))
            for item in dimensions
        )

    def _refresh_page9_dataset_spec(self) -> None:
        """Project visible scope controls into the dataset-first V2 contract."""

        metric_ids = self._selected_page9_metric_ids()
        selected_sources = tuple(self.source_table.model().selected_sources())
        if not metric_ids or not selected_sources:
            self._page9_dataset_spec = None
            self.page9_preview_count.setText("等待选择来源与指标")
            # A persisted dataset remains previewable after the draft controls
            # are temporarily empty (for example while catalogs reload during
            # project reopen).  Preview is keyed by the immutable dataset ID,
            # not by the current draft spec.
            has_dataset = bool(self._active_dataset_id())
            self.page9_generate_preview_button.setEnabled(has_dataset)
            self.page9_generate_preview_button.setToolTip(
                "加载已物化 canonical analysis dataset 的有界预览"
                if has_dataset
                else "先生成 immutable analysis dataset"
            )
            return
        recording_ids = tuple(
            str(getattr(source, "recording_id", "")).strip()
            for source in selected_sources
            if str(getattr(source, "recording_id", "")).strip()
        )
        subject_ids = tuple(
            dict.fromkeys(
                str(getattr(source, "participant_id", "") or "").strip()
                for source in selected_sources
                if str(getattr(source, "participant_id", "") or "").strip()
            )
        )
        aggregation = {
            metric_id: self._page9_measure_registry[metric_id].default_aggregation
            for metric_id in metric_ids
            if metric_id in self._page9_measure_registry
        }
        minimum_valid_gaze = self.page9_builder_validity_combo.currentData()
        filters = (
            {"min_valid_gaze_ratio": minimum_valid_gaze}
            if minimum_valid_gaze is not None
            else {}
        )
        export_layout = str(self.page9_export_layout_combo.currentData() or PAGE9_DEFAULT_EXPORT_LAYOUT)
        # Keep the V2 page-spec wire values stable for existing controller and
        # recipe consumers; the visible labels and backend manifest carry the
        # explicit researcher-facing representation names.
        spec_export_layout = {
            "analysis_ready": "long",
            "psychology_wide": "wide",
        }.get(export_layout, export_layout)
        export_target = str(self.page9_export_target_combo.currentData() or "general_csv")
        try:
            self._page9_dataset_spec = build_analysis_dataset_spec(
                recording_ids=recording_ids,
                subject_ids=subject_ids,
                measure_ids=metric_ids,
                dimensions=self._page9_dataset_dimensions(),
                filters=filters,
                aggregation=aggregation,
                export_target=export_target,
                export_layout=spec_export_layout,
            )
        except ValueError:
            self._page9_dataset_spec = None
            self.page9_preview_count.setText("配置尚未满足 Dataset Spec 要求")
            has_dataset = bool(self._active_dataset_id())
            self.page9_generate_preview_button.setEnabled(has_dataset)
            self.page9_generate_preview_button.setToolTip(
                "加载已物化 canonical analysis dataset 的有界预览"
                if has_dataset
                else "先生成 immutable analysis dataset"
            )
            return
        self.page9_preview_count.setText(
            f"{len(metric_ids)} 个指标 · {self._page9_dataset_dimension_text()} · "
            f"{page9_layout_display_name(export_layout)} · 等待编译器"
        )
        # Preview is an operation on an immutable dataset, not on the draft
        # spec.  Keep the existing control in place and enable it only after
        # the backend has committed a dataset that can be read through the
        # bounded preview endpoint.
        has_dataset = bool(self._active_dataset_id())
        self.page9_generate_preview_button.setEnabled(has_dataset)
        self.page9_generate_preview_button.setToolTip(
            "加载已物化 canonical analysis dataset 的有界预览"
            if has_dataset
            else "先生成 immutable analysis dataset"
        )

    def page9_dataset_spec(self) -> AnalysisDatasetSpecV2 | None:
        """Return the validated dataset-only snapshot for future compiler APIs."""

        self._refresh_page9_dataset_spec()
        return self._page9_dataset_spec

    def _page9_preview_page_size(self) -> int:
        """Rows requested per preview page (also the paging step)."""

        return 100

    def _page9_preview_prev_page(self) -> None:
        self._page9_preview_offset = max(
            0, int(getattr(self, "_page9_preview_offset", 0) or 0) - self._page9_preview_page_size()
        )
        self._page9_generate_preview_requested()

    def _page9_preview_next_page(self) -> None:
        self._page9_preview_offset = (
            int(getattr(self, "_page9_preview_offset", 0) or 0) + self._page9_preview_page_size()
        )
        self._page9_generate_preview_requested()

    def _copy_page9_preview_table(self) -> None:
        """Copy the current preview table page (headers + cells) to the clipboard as TSV."""
        table = self.page9_preview_table
        column_count = table.columnCount()
        row_count = table.rowCount()
        if column_count == 0 or row_count == 0:
            return
        headers = [
            table.horizontalHeaderItem(col).text() if table.horizontalHeaderItem(col) is not None else f"Col{col}"
            for col in range(column_count)
        ]
        lines = ["\t".join(headers)]
        for row in range(row_count):
            row_items = []
            for col in range(column_count):
                item = table.item(row, col)
                row_items.append(item.text() if item is not None else "")
            lines.append("\t".join(row_items))
        tsv_text = "\n".join(lines)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(tsv_text)
            self.page9_last_run_label.setText(
                f"✓ 已复制当前页表格数据（{row_count} 行 × {column_count} 列）到剪贴板"
            )

    def _page9_generate_preview_requested(self) -> None:
        """Request a bounded preview for the current immutable dataset."""

        dataset_id = self._active_dataset_id()
        project_id = self._active_dataset_project_id()
        if not dataset_id or not project_id:
            self._page9_fail_preview_pipeline("未找到可预览的数据集；请重新生成")
            return
        self._page9_preview_step_pending = self.page9_step_stack.currentIndex() == 1
        if str(getattr(self, "_page9_preview_dataset_id", "")) != str(dataset_id):
            # A different dataset starts from its first page.
            self._page9_preview_offset = 0
            self._page9_preview_dataset_id = str(dataset_id)
        recipe_row_identity = str(
            getattr(self._current_recipe, "row_identity", "") or ""
        ).strip()
        if recipe_row_identity not in {"RECORDING_FACTOR", "RECORDING_AOI_FACTOR"}:
            recipe_row_identity = self._page9_row_identity()
        selected_metric_ids = set(
            getattr(self._dataset, "metric_ids", ())
            or getattr(self._dataset_summary, "metric_ids", ())
            or self._selected_page9_metric_ids()
        )
        rtgct_only = selected_metric_ids == {"aoi_radial_transition_graph"}
        request = AnalysisDatasetPreviewRequestView(
            project_id=project_id,
            dataset_id=dataset_id,
            offset=int(getattr(self, "_page9_preview_offset", 0) or 0),
            limit=100,
            # P5: the preview describes the same recording-level table the
            # export is built from.  This is preview-only: the export's own
            # column contract is a separate, still-open decision, so nothing
            # about the CSV variables changes here.
            representation=(
                "rtgct"
                if rtgct_only
                else "aoi_analysis_ready"
                if recipe_row_identity == "RECORDING_AOI_FACTOR"
                else "analysis_ready"
            ),
        )
        self.dataset_preview_requested.emit(request)
        self.page9_preview_count.setText("正在加载真实预览…")
        self.page9_last_run_label.setText("正在加载数据预览…")

    def _factor_display_name(self) -> str:
        factors = self._page9_visible_factor_definitions()
        return "、".join(str(getattr(factor, "display_name", "未定义因子")) for factor in factors) if factors else "未定义因子"

    def _active_dataset_id(self) -> str:
        return str(
            getattr(self._dataset, "dataset_id", None)
            or getattr(self._dataset_summary, "dataset_id", "")
            or ""
        )

    def _active_dataset_project_id(self) -> str:
        return str(
            getattr(self._dataset, "project_id", None)
            or getattr(self._dataset_summary, "project_id", None)
            or self._project_id
            or ""
        )

    def _metric_descriptor(self, metric_id: str | None):
        if not metric_id:
            return None
        return next((metric for metric in self._page9_metrics if metric.metric_id == metric_id), None)

    def _measure_definition(self, metric_id: str | None) -> MeasureDefinition | None:
        if not metric_id:
            return None
        return self._page9_measure_registry.get(str(metric_id))

    def _metric_display_name(self, metric_id: str | None) -> str:
        normalized = str(metric_id or "").strip()
        if normalized in self._PAGE9_METRIC_LABELS:
            return self._PAGE9_METRIC_LABELS[normalized]
        measure = self._measure_definition(metric_id)
        if measure is not None:
            return measure.name
        metric = self._metric_descriptor(metric_id)
        return str(getattr(metric, "display_name", metric_id or "—"))

    def _page9_metric_label(self, metric) -> str:
        metric_id = str(getattr(metric, "metric_id", "") or "")
        return self._metric_display_name(metric_id)

    @classmethod
    def _page9_metric_category_label(cls, category: str) -> str:
        value = str(category or "").strip()
        return cls._PAGE9_METRIC_CATEGORIES.get(value.casefold(), value or "其他")

    @classmethod
    def _page9_metric_unit_label(cls, unit: str) -> str:
        value = str(unit or "").strip()
        return cls._PAGE9_METRIC_UNITS.get(value.casefold(), value)

    def _metric_unit(self, metric_id: str | None) -> str:
        measure = self._measure_definition(metric_id)
        if measure is not None:
            return measure.unit
        metric = self._metric_descriptor(metric_id)
        return str(getattr(metric, "unit", "—"))

    @staticmethod
    def _display_value(value) -> str:
        return "—" if value is None or value == "" else str(value)

    @staticmethod
    def _page9_compact_identifier(value: str, *, prefix: int = 9, suffix: int = 7) -> str:
        """Keep long immutable IDs legible in the narrow summary tiles."""

        text = str(value or "")
        limit = prefix + suffix + 1
        if len(text) <= limit:
            return text
        return f"{text[:prefix]}…{text[-suffix:]}"

    @classmethod
    def _format_count(cls, value) -> str:
        if value is None or value == "":
            return "—"
        try:
            return f"{int(value):,}"
        except (TypeError, ValueError):
            return cls._display_value(value)

    @classmethod
    def _format_ratio(cls, value) -> str:
        if value is None or value == "":
            return "—"
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls._display_value(value)
        return f"{numeric * 100:.2f}%" if 0 <= numeric <= 1 else f"{numeric:.2f}%"

    def _source_row_clicked(self, index) -> None:
        recording_id = self.source_table.model().sources()[index.row()].recording_id if index.isValid() else None
        if not recording_id:
            return
        combo_index = self.source_recording_combo.findData(recording_id)
        if combo_index >= 0:
            self.source_recording_combo.setCurrentIndex(combo_index)

    def _refresh_source_row_selectors(self) -> None:
        """Install the shared recording-card source selector in each Page9 row.

        Page9 is table-shaped rather than a left recording-card browser, so
        the Analysis Source column is the equivalent per-recording location.
        The same selector widget and source catalog are used by AOI Define,
        AOI Review, Epoch, and Run Monitor; no native QComboBox styling or
        page-level-only source pin is introduced here.
        """
        for selector in self._source_row_selectors.values():
            selector.deleteLater()
        self._source_row_selectors.clear()
        model = self.source_table.model()
        for row, source in enumerate(model.sources()):
            recording_id = str(getattr(source, "recording_id", "") or "")
            if not recording_id:
                continue
            selector = RecordingAnalysisSourceSelector(
                self.source_table,
                show_label=False,
            )
            selector.setObjectName("statisticsRecordingSourceSelector")
            selector.setMinimumWidth(148)
            selector.set_sources(tuple(getattr(source, "analysis_sources", ()) or ()))
            selector.source_changed.connect(
                lambda source_id, rid=recording_id: self._source_row_analysis_source_changed(
                    rid, source_id
                )
            )
            self._source_row_selectors[recording_id] = selector
            self.source_table.setIndexWidget(model.index(row, 1), selector)

    def _source_row_analysis_source_changed(
        self, recording_id: str, source_id: str
    ) -> None:
        """Keep the row selector and local active-source view in sync.

        Persistence is coordinated by Bootstrap through ``analysis_source_changed``.
        The immutable recipe snapshot remains untouched until the user presses
        Pin, so changing a row selector cannot mutate an existing recipe.
        """
        model = self.source_table.model()
        if not model.set_active_analysis_source(recording_id, source_id):
            return
        combo_index = self.source_recording_combo.findData(recording_id)
        if combo_index >= 0:
            self.source_recording_combo.blockSignals(True)
            self.source_recording_combo.setCurrentIndex(combo_index)
            self.source_recording_combo.blockSignals(False)
            self._source_editor_changed(combo_index)
        self.source_status_label.setText(
            f"Active analysis source selected for {recording_id}; Pin to snapshot it."
        )
        self.analysis_source_changed.emit(str(recording_id), str(source_id))

    def _source_editor_changed(self, _index: int = -1) -> None:
        source_id = self.source_recording_combo.currentData()
        source = next((item for item in self.source_table.model().sources() if item.recording_id == source_id), None)
        self.source_analysis_combo.blockSignals(True)
        self.source_analysis_combo.clear()
        self.source_event_combo.blockSignals(True)
        self.source_event_combo.clear()
        if source is not None:
            analysis_sources = tuple(getattr(source, "analysis_sources", ()) or ())
            for candidate in analysis_sources:
                candidate_id = str(getattr(candidate, "source_id", "") or "")
                if not candidate_id:
                    continue
                display_name = analysis_source_display_name(
                    candidate,
                    original_label="原始视频+原厂事件",
                )
                if not bool(getattr(candidate, "available", True)):
                    display_name = f"{display_name} · unavailable"
                self.source_analysis_combo.addItem(display_name, candidate_id)
                index = self.source_analysis_combo.count() - 1
                self.source_analysis_combo.setItemData(
                    index,
                    analysis_source_tooltip(candidate),
                    Qt.ItemDataRole.ToolTipRole,
                )
                if not bool(getattr(candidate, "available", True)):
                    item = self.source_analysis_combo.model().item(index)
                    if item is not None:
                        item.setEnabled(False)
            active_source_id = str(
                getattr(source, "active_analysis_source_id", "original_scene")
                or "original_scene"
            )
            active_index = self.source_analysis_combo.findData(active_source_id)
            if active_index >= 0:
                self.source_analysis_combo.setCurrentIndex(active_index)
            for candidate in source.event_candidates:
                self.source_event_combo.addItem(candidate.source_id, candidate.source_id)
        self.source_analysis_combo.blockSignals(False)
        self.source_event_combo.blockSignals(False)

    def _pin_source_requested(self) -> None:
        recording_id = self.source_recording_combo.currentData()
        analysis_source_id = self.source_analysis_combo.currentData()
        event_run_id = self.source_event_combo.currentData()
        if recording_id and event_run_id and self.source_table.model().pin_source(
            recording_id,
            event_run_id,
            analysis_source_id=str(analysis_source_id or "original_scene"),
        ):
            self.source_status_label.setText(f"Pinned analysis/Event/AOI/V2 Epoch source snapshot for {recording_id}.")
            self._source_selection_changed()

    def _mark_stale(self) -> None:
        self._saved = False
        self._recipe_sha256 = ""
        self._validation = None
        self._dataset = None
        self._dataset_summary = None
        self._dataset_preview = None
        if self._validation_sha256:
            self._validation_sha256 = "STALE"
            self._validation_error_count = 1
            self.validation_label.setText("STALE · recipe changed after validation; validate again.")
            self._update_create_enabled()
        if hasattr(self, "page9_workflow_summary"):
            self._refresh_selection_summary()
        if hasattr(self, "page9_builder_readiness_label"):
            self._refresh_page9_builder_summary()
        if getattr(self, "page9_step_stack", None) is not None and self.page9_step_stack.currentIndex() >= 2:
            self.page9_footer_status.setText(
                "配置已修改：数据预览已过期，请回到第 2 步重新生成"
            )

    def _save_requested(self) -> None:
        try:
            recipe = self._build_recipe_from_ui()
        except ValueError as error:
            self.validation_label.setText(f"Recipe cannot be saved: {error}")
            if self._page9_preview_pipeline_stage == "saving":
                self._page9_fail_preview_pipeline(str(error))
            return
        if recipe is None:
            self.validation_label.setText("Select at least one READY recording source before saving the recipe.")
            if self._page9_preview_pipeline_stage == "saving":
                self._page9_fail_preview_pipeline(
                    "请先选择至少一个可纳入的数据来源和一项指标"
                )
            return
        self._current_recipe = recipe
        self._saved = True
        self._validation_sha256 = ""
        self._validation_error_count = 0
        if self._page9_preview_pipeline_stage == "saving":
            self._page9_pipeline_recipe_sha256 = str(
                getattr(recipe, "recipe_sha256", "") or ""
            )
        self.validation_label.setText("Saving the immutable recipe revision…")
        self.page9_last_run_label.setText("正在保存配置…")
        self.recipe_save_requested.emit(recipe)
        self._update_create_enabled()

    def _validate_requested(self) -> None:
        if self._current_recipe is None:
            try:
                self._current_recipe = self._build_recipe_from_ui()
            except ValueError as error:
                self.validation_label.setText(f"Recipe cannot be validated: {error}")
                return
        if self._current_recipe is not None:
            self.validation_label.setText("正在验证 pinned source snapshot…")
            self.page9_last_run_label.setText("正在检查来源…")
            self.recipe_validate_requested.emit(self._current_recipe)

    def _create_requested(self) -> None:
        if self._current_recipe is not None and self._validation:
            self.validation_label.setText("正在创建 immutable dataset…")
            self.page9_last_run_label.setText("正在构建数据集…")
            self.dataset_create_requested.emit(self._current_recipe, self._validation.validation_id)

    def _update_create_enabled(self) -> None:
        has_metric = bool(
            self._selected_page9_metric_ids()
            or self.metric_catalog_widget.selected_metric_ids()
        )
        can_save = bool(
            self._project_id
            # Project-level workflow: recordings are selected directly; the
            # participant combo is no longer a prerequisite for saving.
            and self._page9_sources
            and has_metric
            and any(
                source.default_snapshot is not None
                for source in self.source_table.model().selected_sources()
            )
        )
        can_validate = bool(self._current_recipe or can_save)
        can_create = bool(
            self._saved
            and self._recipe_sha256
            and self._recipe_sha256 == self._validation_sha256
            and self._validation_error_count == 0
        )
        self.create_dataset_button.setEnabled(can_create)
        self.page9_save_recipe_button.setEnabled(can_save)
        self.page9_validate_button.setEnabled(can_validate)
        self.page9_create_dataset_button.setEnabled(can_create)

    def _build_recipe_from_ui(self):
        if not self._project_id:
            return None
        selected = self.source_table.model().selected_sources()
        snapshots = tuple(
            source.default_snapshot
            for source in selected
            if source.default_snapshot is not None
        )
        if not snapshots:
            return None
        # Project-level selection: each snapshot keeps its own participant
        # identity.  A single-participant selection keeps the legacy recipe
        # identity; a mixed selection is a project-level recipe.
        participant_ids = tuple(
            dict.fromkeys(
                str(snapshot.participant_id or "").strip()
                for snapshot in snapshots
                if str(snapshot.participant_id or "").strip()
            )
        )
        participant_id = participant_ids[0] if len(participant_ids) == 1 else ""
        recipe_id = (
            f"STATRECIPE_{participant_id}"
            if participant_id
            else f"STATRECIPE_PROJECT_{self._project_id}"
        )
        feature_ids = self._selected_page9_metric_ids() or self.metric_catalog_widget.selected_metric_ids()
        if not feature_ids:
            raise ValueError("Select at least one available metric before saving the recipe.")
        dataset_spec = self.page9_dataset_spec()
        if dataset_spec is None:
            raise ValueError("Complete the dataset dimensions and export settings before saving the recipe.")
        epoch_policy, aoi_policy = self.factor_mapping_editor.policies()
        min_valid_gaze = dataset_spec.filters.get("min_valid_gaze_ratio")
        validity_policy_id = (
            f"gaze_valid_ratio_min_{int(float(min_valid_gaze) * 100)}"
            if min_valid_gaze is not None
            else "default"
        )
        catalog = self._page9_epoch_v2_catalog()
        epoch_design_revision_id = (
            str(getattr(catalog, "design_revision_id", "")) or None
            if catalog is not None
            else None
        )
        return StatisticsDatasetRecipe(
            recipe_id=recipe_id,
            revision_id=f"rev_{uuid4().hex}",
            scope=AnalysisScope.INDIVIDUAL,
            project_id=self._project_id,
            participant_id=str(participant_id),
            recording_ids=tuple(snapshot.recording_id for snapshot in snapshots),
            source_snapshots=snapshots,
            factor_definitions=self.factor_mapping_editor.factor_definitions(),
            label_bindings=self.factor_mapping_editor.label_bindings(),
            epoch_assignment_policy=epoch_policy,
            aoi_assignment_policy=aoi_policy,
            exclusion_rules=(),
            feature_ids=tuple(feature_ids),
            epoch_design_revision_id=epoch_design_revision_id,
            epoch_condition_ids=tuple(
                str(getattr(condition, "condition_id", "") or "")
                for condition in self._page9_epoch_v2_conditions()
                if str(getattr(condition, "condition_id", "") or "").strip()
            ),
            membership_policy="MAX_OVERLAP",
            group_repeated_sections=True,
            # Explicit dataset-shape contract follows the visible grain.
            row_identity=self._page9_row_identity(),
            condition_scope="ALL_DESIGN_COMBINATIONS",
            aoi_scope=(
                "EFFECTIVE_FIXATION_AOI"
                if self._page9_row_identity() == "RECORDING_AOI_FACTOR"
                else "WHOLE_CONDITION"
            ),
            selected_aoi_ids=(),
            recipe_schema_version=RECIPE_SCHEMA_VERSION,
            dimensions=dataset_spec.dimensions,
            filters=dict(dataset_spec.filters),
            aggregation=dict(dataset_spec.aggregation),
            validity_policy_id=validity_policy_id,
        )

    def _individual_compute_requested(self) -> None:
        # Keep the method for old signal wiring, but do not dispatch a result
        # computation from the dataset-only page.
        self.page9_last_run_label.setText(
            "◷ 本应用不执行推断统计；请导出 analysis-ready dataset"
        )

    def _export_requested(self) -> None:
        """Open the existing Page9 export control for dataset-only output."""

        dataset_id = self._active_dataset_id()
        project_id = self._active_dataset_project_id()
        if not dataset_id or not project_id:
            self.page9_export_status.setText("请先生成 immutable analysis dataset")
            if hasattr(self, "page9_export_notice_label"):
                self.page9_export_notice_label.setText("请先生成 immutable analysis dataset")
                self.page9_export_notice_label.setVisible(True)
            return
        if getattr(self, "_page9_legacy_dataset", False):
            message = "旧版 v2 数据集不再支持导出，请先重新生成 v3 分析数据集"
            self.page9_export_status.setText(message)
            if hasattr(self, "page9_export_notice_label"):
                self.page9_export_notice_label.setText(message)
                self.page9_export_notice_label.setVisible(True)
            return
        # The saved default export root preseeds the directory; if a user
        # explicitly configured or changed the directory, that wins.
        output_directory = getattr(self, "_custom_export_dir", None)
        if not output_directory:
            provider = getattr(self, "default_export_root_provider", None)
            preferred_dir = str(provider() or "").strip() if provider is not None else ""
            if preferred_dir:
                output_directory = preferred_dir
            else:
                output_directory = QFileDialog.getExistingDirectory(
                    self,
                    "选择分析数据集导出目录",
                    None,
                )
                if not output_directory:
                    self.page9_export_status.setText("已取消导出；未创建任何目录")
                    if hasattr(self, "page9_export_notice_label"):
                        self.page9_export_notice_label.setText("已取消导出；未创建任何目录")
                        self.page9_export_notice_label.setVisible(True)
                    return
                self._custom_export_dir = output_directory
                if hasattr(self, "page9_export_dir_label"):
                    self.page9_export_dir_label.set_full_text(output_directory)
                    self.page9_export_dir_label.setToolTip(output_directory)

        layout = str(self.page9_export_layout_combo.currentData() or PAGE9_DEFAULT_EXPORT_LAYOUT)
        target_software = str(self.page9_export_target_combo.currentData() or "general_csv")
        file_format = str(self.page9_export_file_format_combo.currentData() or "csv")
        statistical_use = str(self.page9_export_use_combo.currentData() or "descriptive")
        materialized_metric_ids = set(
            getattr(self._dataset, "metric_ids", ())
            or getattr(self._dataset_summary, "metric_ids", ())
            or getattr(self._current_recipe, "feature_ids", ())
            or ()
        )
        include_rtgct_bundle = "aoi_radial_transition_graph" in materialized_metric_ids
        options = StatisticsDatasetExportOptions(
            output_directory=output_directory,
            project_name=getattr(self, "_project_name", None),
            layout=layout,
            target_software="general_csv",
            representation=layout,
            file_format="csv",
            statistical_use="descriptive",
            include_long=False,
            include_wide=False,
            include_dictionary=False,
            include_exclusions=False,
            include_readme=False,
            include_manifest=False,
            include_rtgct_bundle=include_rtgct_bundle,
        )
        self.dataset_export_requested.emit(
            AnalysisDatasetExportRequestView(
                project_id=project_id,
                dataset_id=dataset_id,
                options=options,
            )
        )
        export_description = (
            "分析数据集 CSV + RTGCT 图形与数据包"
            if include_rtgct_bundle
            else "分析数据集 CSV"
        )
        self.page9_export_status.setText(f"正在导出{export_description}…")
        self.page9_last_run_label.setText(f"◷ 正在导出{export_description}…")
        self._page9_export_in_progress = True
        self.page9_export_button.setEnabled(False)
        self.page9_export_button.setToolTip("导出进行中；完成、取消或失败后可再次导出")
        if hasattr(self, "page9_primary_action_button"):
            self.page9_primary_action_button.setEnabled(False)
            self.page9_primary_action_button.setToolTip("导出进行中；完成、取消或失败后可再次导出")
        if hasattr(self, "page9_export_notice_label"):
            self.page9_export_notice_label.setText(f"◷ 正在导出{export_description}…")
            self.page9_export_notice_label.setStyleSheet("color: #475569; font-size: 11px;")
            self.page9_export_notice_label.setVisible(True)
