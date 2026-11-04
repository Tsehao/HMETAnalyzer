"""Interactive Analysis workspace for multi-label Epoch annotation (Page 8)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPalette,
    QPen,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.aoi_segmented_pill_toggle import AoiPillActionButton
from hmet_analyzer.app.epoch_source_catalog import build_epoch_source_choices, epoch_source_choice_key
from hmet_analyzer.application.dto.analysis import NATIVE_EVENT_RUN_ID
from hmet_analyzer.app.pages.analysis.aoi_review_page import _ReviewMappingTimelineCanvas
from hmet_analyzer.app.pages.analysis.analysis_workspace_geometry import (
    golden_workspace_geometry,
)
from hmet_analyzer.app.pages.analysis.playback_shadow_controller import (
    PlaybackShadowController,
)
from hmet_analyzer.app.pages.analysis.event_detection_page import (
    _Page5EventComboBox,
    _Page5SpeedComboBox,
    _Page5TimelineCanvas,
    _Page5TimelineLabels,
    _Page5TimelineRuler,
    _Page5TimelineScrollArea,
)
from hmet_analyzer.app.pages.analysis.timeline_render_cache import TimelineIntervalIndex
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    ANALYSIS_LIGHT_BORDER,
    ANALYSIS_LIGHT_CARD,
    ANALYSIS_LIGHT_MUTED,
    ANALYSIS_LIGHT_SECONDARY,
    ANALYSIS_LIGHT_SHADOW_COLOR,
    ANALYSIS_LIGHT_TEXT,
    AnalysisLightGridContent,
    install_analysis_light_card_shadow,
    is_analysis_light_widget,
    register_analysis_light_grid_host,
    register_analysis_light_page,
)
from hmet_analyzer.app.themes.page5_tokens import (
    PAGE5_CENTER_MIN_WIDTH,
    PAGE5_FONT_TIMELINE_LABEL,
    PAGE5_HEADER_GAP,
    PAGE5_HEIGHT_HEADER,
    EPOCH_WORKSPACE_MIN_HEIGHT,
    PAGE5_INSPECTOR_WIDTH,
    PAGE5_MARGIN_PAGE,
    PAGE5_RECORDINGS_WIDTH,
    PAGE5_SPACING,
    PAGE5_TIMELINE_CANVAS_HEIGHT,
    PAGE5_TIMELINE_GAP,
    PAGE5_TIMELINE_HEIGHT_MIN,
    PAGE5_TIMELINE_LANE_HEIGHT,
)
from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas
from hmet_analyzer.app.widgets.epoch_timeline_card import EpochTimelineCardToolbar
from hmet_analyzer.app.widgets.chevron_combo_box import ChevronComboBox
from hmet_analyzer.app.widgets.recording_list import RecordingListPanel
from hmet_analyzer.app.widgets.recording_batch_run_button import (
    RecordingBatchRunButton,
)
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.time_format import format_time_us
from hmet_analyzer.app.widgets.transport_row import RATE_ITEMS
from hmet_analyzer.app.widgets.unified_video_player_panel import UnifiedVideoPlayerPanel
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.application.dto.epoch import (
    EpochAnnotationRevisionView,
    EpochDesignView,
    EpochFactorAssignmentView,
    EpochFactorView,
    EpochLabelView,
    EpochLevelView,
    EpochSpanView,
    SaveEpochDesignCommand,
    SaveEpochSectionCommand,
)
from hmet_analyzer.application.dto.sync_preview import (
    PlaybackState,
    SceneVideoDescriptorView,
    SyncPreviewSettingsView,
)
from hmet_analyzer.core.video.frame_timeline import VideoFrameTimeline

def _set_epoch_light_palette(widget: QWidget) -> None:
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(ANALYSIS_LIGHT_CARD))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(ANALYSIS_LIGHT_TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(ANALYSIS_LIGHT_CARD))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(ANALYSIS_LIGHT_SECONDARY))
    palette.setColor(QPalette.ColorRole.Text, QColor(ANALYSIS_LIGHT_TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(ANALYSIS_LIGHT_CARD))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(ANALYSIS_LIGHT_TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(59, 130, 246, 34))
    palette.setColor(
        QPalette.ColorRole.HighlightedText,
        QColor(ANALYSIS_LIGHT_ACCENT),
    )
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(ANALYSIS_LIGHT_MUTED))
    palette.setColor(
        QPalette.ColorGroup.Disabled,
        QPalette.ColorRole.Text,
        QColor(ANALYSIS_LIGHT_MUTED),
    )
    widget.setPalette(palette)


def _repolish_epoch_widget(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def _set_epoch_popup_theme(
    combo: QComboBox,
    popup_name: str,
    view_name: str,
) -> QWidget | None:
    """Set the theme on a detached popup, which cannot inherit its page property."""
    light_theme = is_analysis_light_widget(combo)
    view = combo.view()
    view.setObjectName(view_name)
    view.setProperty("analysisLightTheme", light_theme)
    viewport = view.viewport()
    viewport.setProperty("analysisLightTheme", light_theme)
    popup = view.window()
    if popup is not None:
        popup.setObjectName(popup_name)
        popup.setProperty("analysisLightTheme", light_theme)

    if light_theme:
        _set_epoch_light_palette(view)
        _set_epoch_light_palette(viewport)
        if popup is not None:
            _set_epoch_light_palette(popup)
        for widget in (view, viewport, popup):
            if widget is not None:
                _repolish_epoch_widget(widget)
    return popup


class _EpochComboPopupDelegate(QStyledItemDelegate):
    """Paint Factor/Level popup rows in the AOI selector visual language.

    The popup keeps the editor text on the left and reserves a small action
    area on the right.  Drawing the trash icon in the delegate (instead of
    embedding a push button per row) keeps the popup light-weight and makes
    the action stay aligned when the popup width changes.
    """

    # Keep the popup rows in the same compact rhythm as the Page5 Golden
    # selector.  The delete affordance remains page-specific, but the popup
    # surface, row height and hover/selected states are shared visually.
    _ROW_HEIGHT = 38
    _ACTION_SIZE = 20

    def __init__(self, combo: _EditableEpochComboBox, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._combo = combo

    @classmethod
    def delete_rect(cls, row: QRectF) -> QRectF:
        return QRectF(
            row.right() - cls._ACTION_SIZE - 5,
            row.center().y() - cls._ACTION_SIZE / 2,
            cls._ACTION_SIZE,
            cls._ACTION_SIZE,
        )

    def sizeHint(self, option: Any, index: Any) -> QSize:
        hint = super().sizeHint(option, index)
        return QSize(max(hint.width(), 210), max(hint.height(), self._ROW_HEIGHT))

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self._combo)

        row = QRectF(option.rect).adjusted(5, 2, -5, -2)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        current = index.row() == self._combo.currentIndex()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if enabled and (current or hovered):
            if light_theme:
                fill = QColor("#EAF1FD" if current else ANALYSIS_LIGHT_SECONDARY)
            else:
                fill = QColor("#EFF6FF" if current else "#F8FAFC")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(row, 6, 6)

        if light_theme:
            text_color = QColor(
                ANALYSIS_LIGHT_ACCENT
                if current and enabled
                else ANALYSIS_LIGHT_TEXT
                if enabled
                else ANALYSIS_LIGHT_MUTED
            )
        else:
            text_color = QColor(
                "#2563EB" if current and enabled else "#3D3B35" if enabled else "#AAB4C2"
            )
        painter.setPen(text_color)
        text_rect = row.adjusted(12, 0, -42, 0)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        metrics = QFontMetrics(option.font)
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(text_rect.width())))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

        # A small outlined red bin, aligned to the right edge of every row.
        # Keep it disabled-looking for a disabled model item, while normal
        # Factor/Level options always expose the action.
        action = self.delete_rect(row)
        icon_color = QColor("#DC2626" if enabled else "#F0A3AA")
        painter.setPen(
            QPen(
                icon_color,
                1.35,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        hover_fill = "#FFF4F0" if light_theme else "#FFF1F2"
        painter.setBrush(
            QColor(hover_fill if hovered and enabled else Qt.GlobalColor.transparent)
        )
        if hovered and enabled:
            painter.drawRoundedRect(action, 5, 5)
        body = QRectF(action.left() + 6, action.top() + 7, action.width() - 12, action.height() - 5)
        painter.drawRoundedRect(body, 2, 2)
        painter.drawLine(
            QPointF(action.left() + 4, action.top() + 6),
            QPointF(action.right() - 4, action.top() + 6),
        )
        painter.drawLine(
            QPointF(action.left() + 8, action.top() + 4),
            QPointF(action.right() - 8, action.top() + 4),
        )
        painter.drawLine(
            QPointF(action.left() + 9, action.top() + 10),
            QPointF(action.left() + 9, action.bottom() - 4),
        )
        painter.drawLine(
            QPointF(action.center().x(), action.top() + 10),
            QPointF(action.center().x(), action.bottom() - 4),
        )
        painter.drawLine(
            QPointF(action.right() - 9, action.top() + 10),
            QPointF(action.right() - 9, action.bottom() - 4),
        )
        painter.restore()


class _EpochComboPopupView(QListView):
    """AOI-style popup view with a row-level delete hit target."""

    delete_requested = Signal(str)

    def __init__(self, combo: _EditableEpochComboBox, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._combo = combo
        self._delegate = _EpochComboPopupDelegate(combo, self)
        self.setObjectName("epochComboPopupView")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setSpacing(1)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(self._delegate)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            index = self.indexAt(point)
            if index.isValid():
                row = QRectF(self.visualRect(index)).adjusted(5, 2, -5, -2)
                if self._delegate.delete_rect(row).contains(point):
                    text = str(index.data(Qt.ItemDataRole.DisplayRole) or "").strip()
                    self._combo.hidePopup()
                    if text:
                        self.delete_requested.emit(text)
                    event.accept()
                    return
        super().mousePressEvent(event)


class _EditableEpochComboBox(QComboBox):
    """Editable Factor/Level combo with an AOI-style popup and delete action."""

    delete_option_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(28)
        self.setMaximumHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMaxVisibleItems(8)
        self.setMouseTracking(True)
        view = _EpochComboPopupView(self, self)
        view.delete_requested.connect(self.delete_option_requested)
        self.setView(view)

    def showPopup(self) -> None:
        font_metrics = QFontMetrics(self.font())
        popup_width = max(self.width(), 210)
        for index in range(self.count()):
            popup_width = max(popup_width, font_metrics.horizontalAdvance(self.itemText(index)) + 82)
        self.view().setMinimumWidth(min(max(popup_width, 240), 480))

        popup = _set_epoch_popup_theme(
            self,
            "epochComboPopup",
            "epochComboPopupView",
        )
        if popup is not None:
            if popup.graphicsEffect() is None:
                shadow = QGraphicsDropShadowEffect(popup)
                shadow.setBlurRadius(18)
                shadow.setOffset(0, 4 if is_analysis_light_widget(self) else 5)
                shadow.setColor(
                    ANALYSIS_LIGHT_SHADOW_COLOR
                    if is_analysis_light_widget(self)
                    else QColor(24, 48, 84, 46)
                )
                popup.setGraphicsEffect(shadow)
        super().showPopup()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = ANALYSIS_LIGHT_MUTED if is_analysis_light_widget(self) else "#64748B"
        painter.setPen(QPen(QColor(color), 1.6))
        center_x = self.width() - 12
        center_y = self.height() // 2 - 1
        painter.drawLine(center_x - 4, center_y - 2, center_x, center_y + 2)
        painter.drawLine(center_x, center_y + 2, center_x + 4, center_y - 2)
        painter.end()


class _EpochLabelSelectionComboBox(QComboBox):
    """Internal picker for timeline projections of saved V2 sections.

    Its selection keys are section ids carried by the in-memory
    ``EpochSpanView`` projection. This state filters timeline/cards only and
    is never sent to the persistence port.
    """

    selection_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochLabelSelectionCombo")
        self.setMinimumHeight(28)
        self.setMaximumHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setEditable(True)
        self.lineEdit().setReadOnly(True)
        self.lineEdit().setPlaceholderText("选择已保存 Label Epoch")
        self.setMaxVisibleItems(8)
        self.setMouseTracking(True)
        self._model = QStandardItemModel(self)
        self.setModel(self._model)
        view = QListView(self)
        view.setObjectName("epochLabelSelectionPopupView")
        view.setMouseTracking(True)
        view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        view.setUniformItemSizes(True)
        view.setSpacing(1)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setView(view)
        view.pressed.connect(self._toggle_item)
        self._option_ids: tuple[str, ...] = ()

    @staticmethod
    def _display_text(item: QStandardItem) -> str:
        return str(item.data(Qt.ItemDataRole.DisplayRole) or "").strip()

    def set_options(
        self,
        options: Sequence[tuple[str, str]],
        selected_ids: Sequence[str] | None = None,
        *,
        emit: bool = False,
    ) -> None:
        requested = {str(value) for value in tuple(selected_ids or ()) if str(value)}
        self.blockSignals(True)
        self._model.clear()
        option_ids: list[str] = []
        for option_id, text in options:
            normalized_id = str(option_id or "").strip()
            if not normalized_id or normalized_id in option_ids:
                continue
            item = QStandardItem(str(text or normalized_id))
            item.setData(normalized_id, Qt.ItemDataRole.UserRole)
            item.setCheckable(True)
            item.setCheckState(
                Qt.CheckState.Checked
                if normalized_id in requested
                else Qt.CheckState.Unchecked
            )
            self._model.appendRow(item)
            option_ids.append(normalized_id)
        self._option_ids = tuple(option_ids)
        self.setCurrentIndex(-1)
        self._update_summary()
        self.setEnabled(bool(self._option_ids))
        self.blockSignals(False)
        if emit:
            self.selection_changed.emit(self.selected_ids())

    def selected_ids(self) -> tuple[str, ...]:
        values: list[str] = []
        for row in range(self._model.rowCount()):
            item = self._model.item(row)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                value = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
                if value:
                    values.append(value)
        return tuple(values)

    def set_selected_ids(self, selected_ids: Sequence[str], *, emit: bool = False) -> None:
        selected = {str(value) for value in tuple(selected_ids or ()) if str(value)}
        self.blockSignals(True)
        for row in range(self._model.rowCount()):
            item = self._model.item(row)
            if item is None:
                continue
            item.setCheckState(
                Qt.CheckState.Checked
                if str(item.data(Qt.ItemDataRole.UserRole) or "") in selected
                else Qt.CheckState.Unchecked
            )
        self._update_summary()
        self.blockSignals(False)
        if emit:
            self.selection_changed.emit(self.selected_ids())

    def _toggle_item(self, index) -> None:
        item = self._model.itemFromIndex(index)
        if item is None:
            return
        next_state = (
            Qt.CheckState.Unchecked
            if item.checkState() == Qt.CheckState.Checked
            else Qt.CheckState.Checked
        )
        item.setCheckState(next_state)
        self._update_summary()
        self.selection_changed.emit(self.selected_ids())

    def _update_summary(self) -> None:
        selected = self.selected_ids()
        if not selected:
            summary = "未选择 Label Epoch"
        elif len(selected) == self._model.rowCount():
            summary = f"全部 Label Epoch（{len(selected)}）"
        else:
            names = []
            for row in range(self._model.rowCount()):
                item = self._model.item(row)
                if item is not None and str(item.data(Qt.ItemDataRole.UserRole) or "") in selected:
                    names.append(self._display_text(item))
            summary = "、".join(names[:2])
            if len(names) > 2:
                summary += f" 等 {len(names)} 个"
        self.lineEdit().setText(summary)

    def showPopup(self) -> None:
        font_metrics = QFontMetrics(self.font())
        popup_width = max(self.width(), 240)
        for index in range(self._model.rowCount()):
            item = self._model.item(index)
            if item is not None:
                popup_width = max(
                    popup_width,
                    font_metrics.horizontalAdvance(self._display_text(item)) + 58,
                )
        self.view().setMinimumWidth(min(max(popup_width, 240), 560))
        popup = _set_epoch_popup_theme(
            self,
            "epochLabelSelectionPopup",
            "epochLabelSelectionPopupView",
        )
        if popup is not None:
            if popup.graphicsEffect() is None:
                shadow = QGraphicsDropShadowEffect(popup)
                shadow.setBlurRadius(18)
                shadow.setOffset(0, 4 if is_analysis_light_widget(self) else 5)
                shadow.setColor(
                    ANALYSIS_LIGHT_SHADOW_COLOR
                    if is_analysis_light_widget(self)
                    else QColor(24, 48, 84, 46)
                )
                popup.setGraphicsEffect(shadow)
        super().showPopup()


class _EpochSavedConditionComboBox(ChevronComboBox):
    """Golden Page Factor/Level picker used for saved-condition filtering."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(28)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        self.setPlaceholderText("")
        self.setMaxVisibleItems(8)
        popup_view = self.view()
        popup_view.setObjectName("epochSavedConditionPopupView")
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setSpacing(2)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        _set_epoch_popup_theme(
            self,
            "epochSavedConditionPopup",
            "epochSavedConditionPopupView",
        )
        super().showPopup()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#64748B" if self.isEnabled() else "#94A3B8"), 1.5))
        x = self.width() - 16
        y = self.height() // 2 - 2
        painter.drawLine(x, y, x + 4, y + 4)
        painter.drawLine(x + 4, y + 4, x + 8, y)
        painter.end()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = ANALYSIS_LIGHT_MUTED if is_analysis_light_widget(self) else "#64748B"
        painter.setPen(QPen(QColor(color), 1.6))
        center_x = self.width() - 12
        center_y = self.height() // 2 - 1
        painter.drawLine(center_x - 4, center_y - 2, center_x, center_y + 2)
        painter.drawLine(center_x, center_y + 2, center_x + 4, center_y - 2)
        painter.end()


class _FrameStepperSpinBox(QSpinBox):
    """Three-part minus/value/plus input matching the Label Epoch reference."""

    #: Emitted whenever the user interacts with this input (mouse press on any
    #: of the three parts, or keyboard focus entering it).  The Epoch draft
    #: uses it to pick the timeline-click sync target.
    sync_target_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def mousePressEvent(self, event) -> None:
        # A press on any part — including the − / + zones — counts as
        # interacting with this input.
        self.sync_target_requested.emit(self)
        third = self.width() / 3.0
        if event.position().x() < third:
            self.stepDown()
            event.accept()
            return
        if event.position().x() > third * 2:
            self.stepUp()
            event.accept()
            return
        super().mousePressEvent(event)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().focusInEvent(event)
        self.sync_target_requested.emit(self)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self)
        painter.setPen(
            QPen(QColor(ANALYSIS_LIGHT_BORDER if light_theme else "#D8E1EE"), 1)
        )
        third = self.width() / 3.0
        painter.drawLine(int(third), 1, int(third), self.height() - 2)
        painter.drawLine(int(third * 2), 1, int(third * 2), self.height() - 2)
        painter.setPen(QColor(ANALYSIS_LIGHT_TEXT if light_theme else "#475569"))
        painter.drawText(0, 0, int(third), self.height(), Qt.AlignmentFlag.AlignCenter, "−")
        painter.drawText(int(third * 2), 0, self.width() - int(third * 2), self.height(), Qt.AlignmentFlag.AlignCenter, "+")
        painter.end()


class _EpochSourceItemDelegate(QStyledItemDelegate):
    """Render Epoch data-source popup rows with Golden Page styling and disabled state."""

    ROW_HEIGHT = 34

    def sizeHint(self, option: Any, index: Any) -> QSize:
        base = super().sizeHint(option, index)
        width = max(int(option.rect.width()), int(base.width()), 160)
        return QSize(width, self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        combo = self.parent()
        light_theme = isinstance(combo, QWidget) and is_analysis_light_widget(combo)

        row = option.rect.adjusted(4, 2, -4, -2)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if enabled and selected:
            fill = QColor("#EAF1FD" if light_theme else "#EFF6FF")
        elif enabled and hovered:
            fill = QColor(ANALYSIS_LIGHT_SECONDARY if light_theme else "#F8FAFC")
        else:
            fill = QColor(ANALYSIS_LIGHT_CARD if light_theme else "#FFFFFF")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(row, 6, 6)

        if not enabled:
            text_color = QColor(ANALYSIS_LIGHT_MUTED if light_theme else "#AAB4C2")
        elif selected:
            text_color = QColor(ANALYSIS_LIGHT_ACCENT if light_theme else "#2563EB")
        else:
            text_color = QColor(ANALYSIS_LIGHT_TEXT if light_theme else "#3D3B35")
        painter.setPen(text_color)
        font = painter.font()
        font.setPixelSize(13)
        painter.setFont(font)
        text_rect = row.adjusted(10, 0, -36, 0)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        elided = QFontMetrics(font).elidedText(
            text,
            Qt.TextElideMode.ElideRight,
            max(1, int(text_rect.width())),
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided,
        )

        if combo is not None and combo.currentIndex() == index.row() and enabled:
            painter.setPen(QColor(ANALYSIS_LIGHT_ACCENT if light_theme else "#2563EB"))
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


class _EpochSourceComboBox(_Page5EventComboBox):
    """Epoch data-source selector matching AOI Define / Event Detection header trigger."""

    POPUP_FRAME_OBJECT_NAME = "epochSourcePopup"
    POPUP_VIEW_OBJECT_NAME = "epochSourcePopupView"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochSourceCombo")
        self.setFixedHeight(28)
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        popup_view = self.view()
        popup_view.setObjectName("epochSourcePopupView")
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setSpacing(2)
        self.setItemDelegate(_EpochSourceItemDelegate(self))

    def showPopup(self) -> None:
        _set_epoch_popup_theme(
            self,
            self.POPUP_FRAME_OBJECT_NAME,
            self.POPUP_VIEW_OBJECT_NAME,
        )
        super().showPopup()
        # The Page5 base applies its compatibility property during popup
        # creation; set the detached popup's Epoch theme after it is shown.
        _set_epoch_popup_theme(
            self,
            self.POPUP_FRAME_OBJECT_NAME,
            self.POPUP_VIEW_OBJECT_NAME,
        )


class _EpochRateComboBox(_Page5SpeedComboBox):
    """Playback rate selector with an Epoch-owned warm popup surface."""

    POPUP_FRAME_OBJECT_NAME = "epochRatePopup"
    POPUP_VIEW_OBJECT_NAME = "epochRatePopupView"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, dark_palette=False)
        self.setObjectName("epochRateCombo")

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        popup = _set_epoch_popup_theme(
            self,
            self.POPUP_FRAME_OBJECT_NAME,
            self.POPUP_VIEW_OBJECT_NAME,
        )
        if popup is not None:
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # The shared Page5 implementation assigns its own popup identity as
        # it opens. Restore Epoch's list, viewport, and frame styling after
        # Qt has shown the detached window.
        super().showPopup()
        popup = _set_epoch_popup_theme(
            self,
            self.POPUP_FRAME_OBJECT_NAME,
            self.POPUP_VIEW_OBJECT_NAME,
        )
        if popup is not None:
            popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)


class _EpochDesignDialog(QDialog):
    """Project-scoped editor for any number of factors and levels.

    Each row keeps factor identity separate from its editable display name;
    levels are entered as comma/newline separated names only as a compact
    editing affordance.  The page converts the rows to structured DTOs before
    they cross the controller boundary.
    """

    def __init__(self, design: EpochDesignView | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochDesignDialog")
        self.setProperty("analysisLightTheme", is_analysis_light_widget(parent))
        self.setWindowTitle("定义实验因子与水平")
        self.setModal(True)
        if is_analysis_light_widget(self):
            _set_epoch_light_palette(self)
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        title = QLabel("项目实验设计")
        title.setObjectName("epochDialogTitle")
        layout.addWidget(title)
        hint = QLabel("因子和水平只需定义一次，保存后可在所有 recording 中复用。每行一个因子，水平用逗号分隔。")
        hint.setObjectName("epochMutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.rows_container = QWidget()
        self.rows_container.setObjectName("epochDesignDialogRowsContainer")
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        scroll = QScrollArea()
        scroll.setObjectName("epochDesignDialogScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        if is_analysis_light_widget(self):
            _set_epoch_light_palette(scroll.viewport())
        scroll.setWidget(self.rows_container)
        layout.addWidget(scroll, 1)
        add_button = QPushButton("添加因子")
        add_button.setObjectName("epochDesignAddFactorButton")
        add_button.clicked.connect(lambda: self._add_row())
        layout.addWidget(add_button)
        self.error_label = QLabel()
        self.error_label.setObjectName("epochDialogError")
        self.error_label.setVisible(False)
        layout.addWidget(self.error_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save, parent=self)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_button is not None:
            save_button.setObjectName("epochDesignSaveButton")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._rows: list[tuple[str, QLineEdit, QLineEdit]] = []
        for factor in (design.factors if design is not None else ()):
            self._add_row(factor)
        if not self._rows:
            self._add_row()

    def _add_row(self, factor: EpochFactorView | None = None) -> None:
        row = QFrame()
        row.setObjectName("epochDesignFactorEditorRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 6, 8, 6)
        row_layout.setSpacing(8)
        factor_edit = QLineEdit()
        factor_edit.setObjectName("epochDesignFactorNameEdit")
        factor_edit.setPlaceholderText("因子名称，例如：任务难度")
        factor_edit.setText(factor.display_name if factor else "")
        level_edit = QLineEdit()
        level_edit.setObjectName("epochDesignLevelNamesEdit")
        level_edit.setPlaceholderText("水平，例如：简单, 困难")
        level_edit.setText(", ".join(level.display_name for level in factor.levels) if factor else "")
        remove_button = QPushButton("删除")
        remove_button.setObjectName("epochDesignRemoveFactorButton")
        identity = factor.factor_id if factor else ""
        row_layout.addWidget(factor_edit, 1)
        row_layout.addWidget(level_edit, 2)
        row_layout.addWidget(remove_button, 0)
        self.rows_layout.addWidget(row)
        self._rows.append((identity, factor_edit, level_edit))
        remove_button.clicked.connect(lambda: self._remove_row(row, identity, factor_edit, level_edit))

    def _remove_row(self, row: QWidget, identity: str, factor_edit: QLineEdit, level_edit: QLineEdit) -> None:
        if len(self._rows) <= 1:
            return
        self._rows = [item for item in self._rows if item[1] is not factor_edit]
        row.deleteLater()

    def values(self) -> tuple[EpochFactorView, ...]:
        result: list[EpochFactorView] = []
        for index, (factor_id, factor_edit, level_edit) in enumerate(self._rows):
            name = factor_edit.text().strip()
            raw_levels = [value.strip() for value in level_edit.text().replace("\n", ",").split(",") if value.strip()]
            previous = next((item for item in (self.parent()._design.factors if getattr(self.parent(), "_design", None) else ()) if item.factor_id == factor_id), None)
            levels: list[EpochLevelView] = []
            for level_index, value in enumerate(dict.fromkeys(raw_levels)):
                old = next((item for item in (previous.levels if previous else ()) if item.display_name.casefold() == value.casefold()), None)
                levels.append(EpochLevelView(old.level_id if old else f"level_{index + 1}_{level_index + 1}", value, level_index, True))
            result.append(EpochFactorView(factor_id or f"factor_{index + 1}", name, index, True, tuple(levels)))
        return tuple(result)

    def _validate_and_accept(self) -> None:
        values = self.values()
        if not values or any(not factor.display_name or not factor.levels for factor in values):
            self.error_label.setText("每个因子都需要填写名称和至少一个水平。")
            self.error_label.setVisible(True)
            return
        factor_names = [factor.display_name.casefold() for factor in values]
        if len(factor_names) != len(set(factor_names)):
            self.error_label.setText("因子名称不能重复。")
            self.error_label.setVisible(True)
            return
        self.accept()


class _EpochFrameCanvas(AoiFrameCanvas):
    """Epoch video canvas that overlays active Epoch label badges on the current frame."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochFrameCanvas")
        self._show_epoch_overlay = True
        self._epoch_spans: tuple[EpochSpanView, ...] = ()
        self._epoch_labels_by_id: dict[str, EpochLabelView] = {}
        self._label_badge_meta: dict[str, tuple[str, str]] = {}
        self._indexed_spans: tuple[tuple[int, int, str, str, EpochSpanView], ...] = ()
        self._cached_badge_frame: int | None = None
        self._cached_badges: tuple[tuple[str, str, EpochSpanView], ...] = ()
        self._active_fixation_samples: tuple[Any, ...] = ()

    def present_frame(self, presentation: Any) -> None:
        self._active_fixation_samples = tuple(
            getattr(presentation, "active_fixation_samples", ()) or ()
        )
        super().present_frame(presentation)

    def _clear_overlay_state(self) -> None:
        super()._clear_overlay_state()
        self._active_fixation_samples = ()

    def _draw_semantic_annotations(self, painter: QPainter) -> None:
        painter.setPen(QColor("#F8FAFC"))
        for annotation in self._semantic_annotations:
            value = self._overlay_value
            semantic = value(annotation, "semantic_label") or value(
                annotation, "observed_label"
            )
            aoi_id = value(annotation, "aoi_id")
            aoi_name = value(annotation, "aoi_name")
            aoi_label = aoi_name or aoi_id
            if aoi_name and aoi_id and str(aoi_id) not in str(aoi_name):
                aoi_label = f"{aoi_name} ({aoi_id})"
            label_parts = [str(item) for item in (aoi_label, semantic) if item]
            label = " · ".join(dict.fromkeys(label_parts))
            x_px: float | None = None
            y_px: float | None = None
            if self._gaze_overlay is not None:
                x_px, y_px = self._gaze_overlay[0], self._gaze_overlay[1]
            else:
                for active_sample in self._active_fixation_samples:
                    sx = getattr(active_sample, "gaze_x", None)
                    sy = getattr(active_sample, "gaze_y", None)
                    if sx is not None and sy is not None:
                        x_px, y_px = float(sx), float(sy)
                        break
                if x_px is None or y_px is None:
                    raw_x, raw_y = value(annotation, "x_px"), value(annotation, "y_px")
                    if raw_x is not None and raw_y is not None:
                        x_px, y_px = float(raw_x), float(raw_y)
            if not label or x_px is None or y_px is None:
                continue
            point = self._to_widget(
                float(x_px),
                float(y_px),
                use_source_geometry=True,
            )
            painter.drawText(point + QPointF(8, -8), str(label))

    def set_show_epoch_overlay(self, visible: bool) -> None:
        next_visible = bool(visible)
        if next_visible != self._show_epoch_overlay:
            self._show_epoch_overlay = next_visible
            self.update()

    def set_epoch_annotations(
        self,
        spans: Sequence[EpochSpanView],
        labels: Sequence[EpochLabelView],
    ) -> None:
        self._epoch_spans = tuple(spans or ())
        self._epoch_labels_by_id = {
            str(label.label_id): label
            for label in tuple(labels or ())
            if str(getattr(label, "label_id", "") or "").strip()
        }
        self._label_badge_meta = {
            label_id: (
                self._format_label_badge_text(label, label_id),
                str(getattr(label, "color_hex", "") or "#7658F5").strip() or "#7658F5",
            )
            for label_id, label in self._epoch_labels_by_id.items()
        }
        sorted_spans = sorted(
            self._epoch_spans,
            key=lambda s: (
                int(getattr(s, "start_frame_idx", 0)),
                int(getattr(s, "end_frame_idx", 0)),
                str(getattr(s, "epoch_id", "")),
            ),
        )
        indexed: list[tuple[int, int, str, str, EpochSpanView]] = []
        for span in sorted_spans:
            start_idx = int(getattr(span, "start_frame_idx", 0))
            end_idx = int(getattr(span, "end_frame_idx", -1))
            label_id = str(getattr(span, "label_id", "") or "")
            meta = self._label_badge_meta.get(label_id)
            if meta is None:
                text = self._format_label_badge_text(None, label_id)
                color_hex = "#7658F5"
            else:
                text, color_hex = meta
            indexed.append((start_idx, end_idx, text, color_hex, span))
        self._indexed_spans = tuple(indexed)
        self._cached_badge_frame = None
        self._cached_badges = ()
        self.update()

    @staticmethod
    def _format_label_badge_text(label: EpochLabelView | None, fallback_id: str) -> str:
        if label is None:
            return fallback_id
        try:
            metadata = json.loads(label.description or "")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        factor = str(metadata.get("factor", "") or "").strip()
        level = str(metadata.get("level", "") or "").strip()
        if factor and level:
            return f"{factor}({level})" if factor != level else factor
        name = str(label.name or "").strip()
        if " → " in name:
            left, right = name.split(" → ", 1)
            return f"{left.strip()}({right.strip()})"
        return name or fallback_id

    def active_epoch_badges(
        self,
        frame_index: int | None = None,
    ) -> tuple[tuple[str, str, EpochSpanView], ...]:
        if frame_index is None:
            if self.current_frame is None:
                return ()
            frame_index = int(self.current_frame.frame_index)
        idx = int(frame_index)
        if self._cached_badge_frame == idx:
            return self._cached_badges
        badges: list[tuple[str, str, EpochSpanView]] = []
        for start_idx, end_idx, text, color_hex, span in self._indexed_spans:
            if start_idx > idx:
                break
            if idx <= end_idx:
                badges.append((text, color_hex, span))
        result = tuple(badges)
        self._cached_badge_frame = idx
        self._cached_badges = result
        return result

    def epoch_badge_rects(
        self,
        frame_index: int | None = None,
    ) -> tuple[tuple[QRectF, str, str, EpochSpanView], ...]:
        if not self._show_epoch_overlay:
            return ()
        badges = self.active_epoch_badges(frame_index)
        if not badges:
            return ()
        target_rect = self.image_rect if self.image_rect is not None else QRectF(self.rect())
        if target_rect.width() <= 0 or target_rect.height() <= 0:
            return ()
        font = self.font()
        font.setPixelSize(11)
        font.setBold(True)
        metrics = QFontMetrics(font)
        top_offset = 28.0 if (self._show_events and self._event_overlay) else 10.0
        x0 = float(target_rect.left()) + 10.0
        y = float(target_rect.top()) + top_offset
        badge_h = 22.0
        gap = 4.0
        max_w = max(48.0, float(target_rect.width()) - 20.0)
        results: list[tuple[QRectF, str, str, EpochSpanView]] = []
        for text, color_hex, span in badges:
            if y + badge_h > float(target_rect.bottom()) - 4.0 and results:
                break
            badge_w = min(max_w, max(54.0, float(metrics.horizontalAdvance(text) + 18)))
            rect = QRectF(x0, y, badge_w, badge_h)
            results.append((rect, text, color_hex, span))
            y += badge_h + gap
        return tuple(results)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if (
            not self._show_epoch_overlay
            or not self._indexed_spans
            or self.current_frame is None
            or self.image_rect is None
        ):
            return
        badge_items = self.epoch_badge_rects(int(self.current_frame.frame_index))
        if not badge_items:
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = painter.font()
            font.setPixelSize(11)
            font.setBold(True)
            painter.setFont(font)
            metrics = QFontMetrics(font)
            for rect, text, color_hex, _span in badge_items:
                fill = QColor(color_hex)
                if not fill.isValid():
                    fill = QColor("#7658F5")
                painter.setPen(QPen(fill.darker(125), 1.0))
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, 5.0, 5.0)
                elided = metrics.elidedText(
                    text,
                    Qt.TextElideMode.ElideRight,
                    max(1, int(rect.width() - 12)),
                )
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(
                    rect.adjusted(6.0, 0.0, -6.0, 0.0),
                    Qt.AlignmentFlag.AlignCenter,
                    elided,
                )
        finally:
            painter.end()


class _EpochTimelineCanvas(_ReviewMappingTimelineCanvas):
    """Three-lane Label Epoch timeline ('注视', 'AOI', 'Epoch') with overlap sublayers."""

    LANES = ("注视", "AOI", "Epoch")
    LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
    LANE_EVENT_BAR_HEIGHT = 13
    # Epoch keeps event-category colors when using the Page5 warm painter
    # surface; neutralizing this map would erase fixation's existing meaning.
    _PAGE5_EVENT_COLORS = {
        event_type: QColor(color)
        for event_type, color in _Page5TimelineCanvas._EVENT_COLORS.items()
    }
    _EPOCH_LANE = 2
    CANVAS_HEIGHT = PAGE5_TIMELINE_CANVAS_HEIGHT

    epoch_span_clicked = Signal(object)
    end_frame_candidate_changed = Signal(int)
    end_frame_capture_committed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochTimelineCanvas")
        self.setProperty("epochTimeline", True)
        # The shared Page5 painter uses this opt-in for its warm surface and
        # true-empty hatch. Keep it on this Epoch canvas only; the source
        # selector retains its own independent Page5 compatibility setting.
        self.setProperty("page5Theme", True)
        # Reuse Golden's measured visible ticks and viewport-clamped playhead
        # tag while retaining Epoch's own lane geometry and category palette.
        self.setProperty("page5Golden", True)
        self.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.LANE_EVENT_BAR_HEIGHT = 13
        self.setFixedHeight(self.CANVAS_HEIGHT)
        self.setMinimumHeight(self.CANVAS_HEIGHT)
        self.setMaximumHeight(self.CANVAS_HEIGHT)
        self.setMouseTracking(True)
        self._selected_epoch_id: str | None = None
        self._zoom_value: int = 25
        self._zoom_multiplier: float = 1.0
        self._end_frame_capture_active = False
        self._end_frame_dragging = False
        self._end_frame_candidate: int | None = None
        # The AOI assignment lane depends on the loaded fixation/AOI data, not
        # the moving playhead. Keep its merged geometry between paints and
        # invalidate it only when one of those inputs changes.
        self._paired_track_values_cache: tuple | None = None
        self._epoch_layout_records: tuple | None = None
        self._epoch_frame_index: TimelineIntervalIndex[tuple] = TimelineIntervalIndex()

    def _lane_background_color(self, _index: int) -> QColor:
        if is_analysis_light_widget(self):
            return QColor(ANALYSIS_LIGHT_SECONDARY)
        return super()._lane_background_color(_index)

    def _invalidate_paired_track_values(self) -> None:
        self._paired_track_values_cache = None

    def set_aois(self, aois) -> None:
        self._invalidate_paired_track_values()
        super().set_aois(aois)

    def set_fixations(self, fixations) -> None:
        self._invalidate_paired_track_values()
        super().set_fixations(fixations)

    def set_current_recording(self, recording_id: str | None) -> None:
        self._invalidate_paired_track_values()
        super().set_current_recording(recording_id)

    def set_source(self, source) -> None:
        self._invalidate_epoch_layout()
        self._invalidate_paired_track_values()
        super().set_source(source)

    def set_epoch_labels(self, labels) -> None:
        self._invalidate_epoch_layout()
        super().set_epoch_labels(labels)

    def set_epoch_spans(self, spans) -> None:
        self._invalidate_epoch_layout()
        super().set_epoch_spans(spans)

    def _invalidate_epoch_layout(self) -> None:
        self._epoch_layout_records = None
        self._epoch_frame_index = TimelineIntervalIndex()
        if hasattr(self, "_timeline_static_cache"):
            self._invalidate_timeline_static_layer()

    def _paired_track_values(self):
        if self._paired_track_values_cache is None:
            self._paired_track_values_cache = super()._paired_track_values()
        return self._paired_track_values_cache

    def set_end_frame_capture_active(self, active: bool) -> None:
        """Enable the Epoch-only end-frame drag mode."""
        self._end_frame_capture_active = bool(active)
        self._end_frame_dragging = False
        if not self._end_frame_capture_active:
            self._end_frame_candidate = None
        self.update()

    def set_end_frame_candidate(self, frame_index: int | None) -> None:
        previous = self._end_frame_candidate
        if frame_index is None or self._total_frames <= 0:
            self._end_frame_candidate = None
        else:
            self._end_frame_candidate = max(
                0,
                min(int(frame_index), self._total_frames - 1),
            )
        if previous == self._end_frame_candidate:
            return
        plot_width = max(20.0, float(self.width() - 10))
        denominator = max(1, self._total_frames - 1)
        for candidate in (previous, self._end_frame_candidate):
            if candidate is not None:
                marker_x = plot_width * candidate / denominator
                self.update(
                    QRectF(marker_x - 3.0, 0.0, 6.0, float(self.height()))
                    .toAlignedRect()
                )

    def _frame_from_x(self, x: float) -> int:
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        fraction = max(0.0, min(1.0, (float(x) - left) / max(1.0, right - left)))
        return round(fraction * max(0, self._total_frames - 1))

    @property
    def selected_epoch_id(self) -> str | None:
        return self._selected_epoch_id

    def set_selected_epoch_id(self, epoch_id: str | None) -> None:
        normalized = str(epoch_id or "").strip() or None
        if normalized != self._selected_epoch_id:
            self._selected_epoch_id = normalized
            self._invalidate_timeline_static_layer()
            self.update()

    def set_zoom_value(self, value: int) -> None:
        val = max(0, min(100, int(value)))
        self._zoom_value = val
        if val <= 25:
            self._zoom_multiplier = 1.0
            viewport_us = max(
                1_000_000,
                round(12_000_000 - (val / 25.0) * 6_000_000),
            )
        else:
            self._zoom_multiplier = 1.0 + ((val - 25) / 75.0) * 3.0
            viewport_us = max(
                500_000,
                round(6_000_000 - ((val - 25) / 75.0) * 5_000_000),
            )
        self.DEFAULT_VIEWPORT_US = viewport_us
        self.set_viewport_us(viewport_us)
        self.update()

    def _update_canvas_width(self) -> None:
        if self._viewport_width <= 0:
            return
        duration_us = max(1, self._end_us - self._start_us)
        time_based_width = round(
            self._viewport_width * duration_us / max(1, self._viewport_us)
        )
        width = max(self._viewport_width, time_based_width)
        if self.width() != width:
            self.setFixedWidth(width)
            self.width_changed.emit(width)

    def epoch_lane_layout(
        self,
        *,
        left: float | None = None,
        plot_width: float | None = None,
        top: float = 4.0,
        row_height: float = float(PAGE5_TIMELINE_LANE_HEIGHT),
        frame_range: tuple[int, int] | None = None,
    ) -> tuple[tuple[EpochSpanView, QRectF, str, str, int, int], ...]:
        """Return ``(span, rect, label_name, color_hex, sublayer, sublayer_count)`` for Lane 2."""
        records = self._ensure_epoch_layout_records()
        if not records:
            return ()
        if left is None or plot_width is None:
            left = 0.0
            right = max(left + 20.0, float(self.width() - 10))
            plot_width = right - left
        denominator = max(1, self._total_frames - 1)
        lane_base_y = top + self._EPOCH_LANE * row_height
        items: list[tuple[EpochSpanView, QRectF, str, str, int, int]] = []
        selected_records = (
            records
            if frame_range is None
            else self._epoch_frame_index.query(frame_range[0], frame_range[1])
        )
        for _ordinal, span, s_idx, e_idx, label_name, color_hex, layer, sub_count in selected_records:
            x1 = left + plot_width * s_idx / denominator
            x2 = left + plot_width * e_idx / denominator
            width = max(6.0, x2 - x1)
            if sub_count > 1:
                # Two complete Golden-height bars occupy the lane's 26 px
                # band without clipping or covering one another.
                bar_y = lane_base_y + layer * self.LANE_EVENT_BAR_HEIGHT
                bar_h = 13.0
            else:
                bar_y = lane_base_y + (row_height - self.LANE_EVENT_BAR_HEIGHT) / 2.0
                bar_h = float(self.LANE_EVENT_BAR_HEIGHT)
            items.append(
                (
                    span,
                    QRectF(x1, bar_y, width, bar_h),
                    label_name,
                    color_hex,
                    layer,
                    sub_count,
                )
            )
        return tuple(items)

    def _ensure_epoch_layout_records(self) -> tuple:
        if self._epoch_layout_records is not None:
            return self._epoch_layout_records
        if not self._epoch_spans or self._total_frames <= 0:
            self._epoch_layout_records = ()
            self._epoch_frame_index = TimelineIntervalIndex()
            return self._epoch_layout_records

        denominator = max(1, self._total_frames - 1)
        ordered = sorted(
            self._epoch_spans,
            key=lambda span: (
                int(getattr(span, "start_frame_idx", 0)),
                int(getattr(span, "end_frame_idx", 0)),
                str(getattr(span, "epoch_id", "")),
            ),
        )
        normalized = []
        for span in ordered:
            start = max(0, min(int(getattr(span, "start_frame_idx", 0)), denominator))
            end = max(start, min(int(getattr(span, "end_frame_idx", start)), denominator))
            normalized.append((start, end))

        prefix_max_end: list[int] = []
        latest_end = -1
        for _start, end in normalized:
            latest_end = max(latest_end, end)
            prefix_max_end.append(latest_end)
        overlaps = [
            (index > 0 and prefix_max_end[index - 1] >= start)
            or (index + 1 < len(ordered) and normalized[index + 1][0] <= end)
            for index, (start, end) in enumerate(normalized)
        ]

        layer_ends = [-1, -1]
        layers: list[int] = []
        for start, end in normalized:
            if start > layer_ends[0]:
                layer = 0
                layer_ends[0] = end
            elif start > layer_ends[1]:
                layer = 1
                layer_ends[1] = end
            else:
                layer = 0 if layer_ends[0] <= layer_ends[1] else 1
                layer_ends[layer] = max(layer_ends[layer], end)
            layers.append(layer)

        records = []
        entries = []
        for ordinal, (span, (start, end), has_overlap, layer) in enumerate(
            zip(ordered, normalized, overlaps, layers)
        ):
            label_id = str(getattr(span, "label_id", "") or "")
            label_name = self._epoch_label_names.get(label_id) or label_id
            color_hex = self._epoch_label_colors.get(label_id) or "#7658F5"
            record = (
                ordinal,
                span,
                start,
                end,
                label_name,
                color_hex,
                layer,
                2 if has_overlap else 1,
            )
            records.append(record)
            entries.append((start, end + 1, record))
        self._epoch_layout_records = tuple(records)
        self._epoch_frame_index = TimelineIntervalIndex(entries)
        return self._epoch_layout_records

    def _lane_rect(self, lane_index: int) -> QRectF:
        row_height = int(self.LANE_ROW_HEIGHT)
        top = 4.0 + int(lane_index) * row_height
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        return QRectF(left, top, right - left, row_height)

    def _epoch_span_rects(
        self, _lane_rect: QRectF | None = None
    ) -> tuple[tuple[str, QRectF], ...]:
        return tuple(
            (str(getattr(span, "epoch_id", "")), rect)
            for span, rect, _name, _color, _layer, _count in self.epoch_lane_layout()
        )

    def _epoch_tooltip(self, span: EpochSpanView, label_name: str) -> str:
        start_idx = int(getattr(span, "start_frame_idx", 0))
        end_idx = int(getattr(span, "end_frame_idx", start_idx))
        start_us = self._frame_to_time_us(start_idx) or 0
        end_us = self._frame_to_time_us(end_idx) or 0
        return (
            f"{label_name} · 帧 {start_idx:06d}–{end_idx:06d} "
            f"({self._format_tick(start_us)} – {self._format_tick(end_us)})"
        )

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if (
            self._end_frame_capture_active
            and self._end_frame_dragging
            and bool(event.buttons() & Qt.MouseButton.LeftButton)
        ):
            frame = self._frame_from_x(event.position().x())
            self.set_playhead(frame)
            self.set_end_frame_candidate(frame)
            self.end_frame_candidate_changed.emit(frame)
            event.accept()
            return
        pos = event.position()
        hovered_tips: list[str] = []
        frame = self._frame_from_x(pos.x())
        visible_layout = self.epoch_lane_layout(frame_range=(frame, frame + 1))
        for span, rect, label_name, _color_hex, _layer, _count in visible_layout:
            if rect.contains(pos):
                hovered_tips.append(self._epoch_tooltip(span, label_name))
        if not hovered_tips:
            for span, _rect, label_name, _color_hex, _layer, _count in visible_layout:
                hovered_tips.append(self._epoch_tooltip(span, label_name))
        self.setToolTip("\n".join(hovered_tips))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._end_frame_capture_active:
                self._end_frame_dragging = True
                frame = self._frame_from_x(event.position().x())
                self.set_playhead(frame)
                self.set_end_frame_candidate(frame)
                self.end_frame_candidate_changed.emit(frame)
                event.accept()
                return
            pos = event.position()
            clicked_span: EpochSpanView | None = None
            frame = self._frame_from_x(pos.x())
            for span, rect, _label_name, _color_hex, _layer, _count in self.epoch_lane_layout(
                frame_range=(frame, frame + 1)
            ):
                if rect.contains(pos):
                    clicked_span = span
                    break
            super().mousePressEvent(event)
            if clicked_span is None and self._epoch_spans:
                matches = self._epoch_frame_index.query(
                    self._playhead, self._playhead + 1
                )
                if matches:
                    clicked_span = matches[0][1]
            self.set_selected_epoch_id(
                str(clicked_span.epoch_id) if clicked_span is not None else None
            )
            self.epoch_span_clicked.emit(clicked_span)
            self.update()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._end_frame_capture_active
            and self._end_frame_dragging
        ):
            frame = self._frame_from_x(event.position().x())
            self.set_playhead(frame)
            self.set_end_frame_candidate(frame)
            self._end_frame_dragging = False
            self.end_frame_candidate_changed.emit(frame)
            self.end_frame_capture_committed.emit(frame)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _paint_additional_lane_items(
        self,
        painter: QPainter,
        left: float,
        right: float,
        top: float,
        row_height: float,
        plot_width: float,
        span: int,
        tile_rect: QRectF | None = None,
    ) -> None:
        super()._paint_additional_lane_items(
            painter, left, right, top, row_height, plot_width, span, tile_rect
        )
        if self._total_frames <= 0 and span <= 0:
            return
        self._paint_epoch_lane_spans(
            painter, left, plot_width, top, row_height, tile_rect
        )

    def _paint_epoch_lane_spans(
        self,
        painter: QPainter,
        left: float,
        plot_width: float,
        top: float,
        row_height: float,
        tile_rect: QRectF | None = None,
    ) -> None:
        """Paint Epoch label bars on ``_EPOCH_LANE``; shared with GPS Epoch."""
        frame_range = (
            None if tile_rect is None else self._visible_frame_bounds(tile_rect)
        )
        layout_items = self.epoch_lane_layout(
            left=left,
            plot_width=plot_width,
            top=top,
            row_height=row_height,
            frame_range=frame_range,
        )
        for epoch_span, rect, label_name, color_hex, _layer, sub_count in layout_items:
            fill = QColor(color_hex)
            if not fill.isValid():
                fill = QColor("#7658F5")
            is_selected = (
                self._selected_epoch_id is not None
                and str(getattr(epoch_span, "epoch_id", "")) == self._selected_epoch_id
            )
            if is_selected:
                painter.setPen(QPen(fill.darker(150), 1.6))
            else:
                painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            radius = 3.0 if sub_count > 1 else 4.0
            painter.drawRoundedRect(rect, radius, radius)

            if rect.width() >= 22.0 and rect.height() >= 12.0:
                painter.save()
                font = painter.font()
                font.setPixelSize(10)
                font.setBold(True)
                painter.setFont(font)
                elided = painter.fontMetrics().elidedText(
                    label_name,
                    Qt.TextElideMode.ElideRight,
                    max(1, int(rect.width() - 6)),
                )
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(
                    rect.adjusted(3.0, 0.0, -3.0, 0.0),
                    Qt.AlignmentFlag.AlignCenter,
                    elided,
                )
                painter.restore()

    def _paint_dynamic_lane_items(
        self,
        painter: QPainter,
        left: float,
        _right: float,
        top: float,
        row_height: float,
        plot_width: float,
        _span: int,
    ) -> None:
        super()._paint_dynamic_lane_items(
            painter, left, _right, top, row_height, plot_width, _span
        )
        if not self._end_frame_capture_active or self._end_frame_candidate is None:
            return
        denominator = max(1, self._total_frames - 1)
        marker_x = left + plot_width * self._end_frame_candidate / denominator
        painter.save()
        painter.setPen(QPen(QColor("#F59E0B"), 1.5, Qt.PenStyle.DashLine))
        painter.drawLine(
            QPointF(marker_x, top),
            QPointF(marker_x, top + row_height * len(self.LANES)),
        )
        painter.restore()


class _EpochTimelineRuler(_Page5TimelineRuler):
    """Golden-sized time ruler paired with the 112 px 3-lane Epoch canvas."""

    RULER_HEIGHT = 26

    def __init__(self, board: _Page5TimelineCanvas, parent: QWidget | None = None) -> None:
        super().__init__(board, parent)
        self.setObjectName("epochTimelineRuler")
        self.setFixedHeight(self.RULER_HEIGHT)
        self.setProperty("page5Golden", True)

    def paintEvent(self, _event) -> None:
        # The base painter uses the board's measured visible_tick_layout,
        # measured labels, and viewport-aware playhead cursor when opted in.
        super().paintEvent(_event)


class _EpochTimelineLabels(_Page5TimelineLabels):
    """Fixed left 3-lane label column ('注视', 'AOI', 'Epoch') aligned with _EpochTimelineCanvas."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, labels=_EpochTimelineCanvas.LANES)
        self.setObjectName("epochTimelineLabels")
        self.setAutoFillBackground(False)
        self.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.setFixedSize(
            _EpochTimelineCanvas.TRACK_LABEL_WIDTH,
            _EpochTimelineCanvas.CANVAS_HEIGHT,
        )

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_theme = is_analysis_light_widget(self)
        painter.fillRect(
            self.rect(),
            QColor("#FFFEFA" if light_theme else "#FFFFFF"),
        )
        # Same label font, text color and lane fill as the Golden Page labels.
        label_font = painter.font()
        label_font.setPixelSize(PAGE5_FONT_TIMELINE_LABEL)
        painter.setFont(label_font)
        top = 4
        row_height = self.LANE_ROW_HEIGHT
        for index, label in enumerate(self._labels):
            y = top + index * row_height
            lane_rect = QRectF(0, y - 2, self.width(), row_height - 2)
            painter.setPen(Qt.PenStyle.NoPen)
            lane_color = (
                _Page5TimelineCanvas._PAGE5_LANE_BACKGROUND_COLOR
                if light_theme
                else _EpochTimelineCanvas._LANE_BACKGROUND_COLOR
            )
            painter.setBrush(QColor(lane_color))
            painter.drawRoundedRect(lane_rect, 4, 4)
            painter.setPen(
                QColor("#4A4942" if light_theme else "#475569")
            )
            painter.drawText(
                lane_rect.adjusted(6, 0, -6, 0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )


class _EpochTimelineContent(QWidget):
    """Keep the 26 px ruler and 112 px 3-lane Epoch board synchronized at 138 px."""

    def __init__(self, board: _EpochTimelineCanvas, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochTimelineContent")
        self.setAutoFillBackground(False)
        self.board = board
        self.ruler = _EpochTimelineRuler(board, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.ruler)
        layout.addWidget(board)
        self.setFixedHeight(self.ruler.height() + board.height())

    def sync_width(self, width: int | None = None) -> None:
        target_width = self.board.width() if width is None else int(width)
        self.ruler.setFixedWidth(target_width)
        self.setFixedWidth(target_width)
        self.ruler.update()


class _EpochNestedScrollArea(QScrollArea):
    """QScrollArea that forwards wheel events to ancestor QScrollArea when bounds are reached."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewport().installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched == self.viewport() and event.type() == QEvent.Type.Wheel:
            delta = event.angleDelta().y()
            vbar = self.verticalScrollBar()
            can_scroll_up = delta > 0 and vbar.value() > vbar.minimum()
            can_scroll_down = delta < 0 and vbar.value() < vbar.maximum()
            if not (can_scroll_up or can_scroll_down):
                event.ignore()
                p = self.parentWidget()
                target_outer = None
                while p is not None:
                    if isinstance(p, QScrollArea) and p != self:
                        target_outer = p
                        break
                    p = p.parentWidget()
                if target_outer is not None:
                    QApplication.sendEvent(target_outer.viewport(), event)
                return True
        return super().eventFilter(watched, event)


class EpochLabelingPage(QWidget):
    """Frame-indexed Epoch labeling page using the shared Analysis shell."""

    draft_state_changed = Signal(bool)
    recording_selected = Signal(str)
    analysis_source_changed = Signal(str, str)
    event_source_selected = Signal(str, str, str)
    revision_selected = Signal(object)
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    seek_and_play_requested = Signal(int)
    step_frames_requested = Signal(int)
    save_design_requested = Signal(object)
    save_section_requested = Signal(object)
    delete_section_requested = Signal(str)
    finalize_sections_requested = Signal()
    reopen_sections_requested = Signal()
    export_sections_requested = Signal()
    event_run_selected = Signal(object)
    overlay_options_changed = Signal(object)
    mapping_overlay_options_changed = Signal(bool, bool)
    playback_rate_changed = Signal(float)
    page_deactivated = Signal()
    statistics_navigation_requested = Signal()
    # GPS Epoch entry: emitted from the header button once a saved V2 design
    # with at least one active factor exists.
    gps_entry_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("epochLabelingPage")
        self._playback_shadow_controller = PlaybackShadowController(self)
        self.setAutoFillBackground(False)
        register_analysis_light_page(self)
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_epoch_viewport_metrics,
        )
        self._start_frame = 0
        self._end_frame = 0
        self._total_frames = 0
        self._labels: tuple[EpochLabelView, ...] = ()
        self._gps_entry_available: bool = False
        self._gps_entry_unavailable_reason: str = ""
        # Deleting a Factor/Level from the editable selector is intentionally
        # a local choice-list action.  Label definitions and saved spans stay
        # in the existing backend contract and remain visible in Library.
        self._hidden_factor_options: set[str] = set()
        self._hidden_level_options: set[tuple[str, str]] = set()
        self._label_option_project_id: str | None = None
        self._source: SceneVideoDescriptorView | None = None
        self._frame_timeline: VideoFrameTimeline | None = None
        self._revision: EpochAnnotationRevisionView | None = None
        self._design: EpochDesignView | None = None
        self._section_revision = None
        self._factor_level_combos: dict[str, QComboBox] = {}
        self._selected_assignments: dict[str, str] = {}
        self._annotation_context_ready = False
        self._raw_recordings: tuple[Any, ...] = ()
        self._analysis_sources_by_recording: dict[str, tuple[Any, ...]] = {}
        self._selected_source_by_recording: dict[str, str] = {}
        self._source_combo_updating = False
        self._event_run_options_by_recording: dict[str, tuple[Any, ...]] = {}
        self._event_run_catalog_errors: set[str] = set()
        self._event_source_by_recording: dict[str, str] = {}
        self._event_catalog_project_id: str | None = None
        self._epoch_source_choices = {}
        self._playback_state = PlaybackState.EMPTY
        # The controller is the canonical playback state.  Keep the pending
        # button intent separately so a second click can cancel an in-flight
        # play request before the asynchronous state signal arrives.
        self._playback_request_pending: str | None = None
        self._save_state = "IDLE"
        # The footer action is a recording-level confirmation layered on top
        # of the immutable span revision.  Keep that small piece of UI state
        # local to the page; the persisted presence of spans remains the
        # source of truth for the recording-list marker after re-entry.
        self._recording_confirmation_pending = False
        self._confirmed_recording_ids: set[str] = set()
        self._draft_edited_section_id: str | None = None
        self._draft_label_id: str | None = None
        self._pending_delete_section_id: str | None = None
        self._draft_dirty = False
        self._suppress_draft_dirty = False
        self._draft_snapshot: tuple[int, int, str, str, str | None] | None = None
        self._draft_assignment_snapshot: dict[str, str] | None = None
        # Historical V2 conditions may contain more than one factor/level.
        # Keep those immutable revisions visible, but never infer which single
        # pair the user meant when editing one; require an explicit reselection.
        self._require_explicit_condition_selection = False
        self._draft_range_locked = False
        # End-frame capture is deliberately page-local.  While active, the
        # timeline/progress slider only updates this candidate; one release
        # commits it and sends the existing asynchronous seek request.
        self._end_frame_capture_active = False
        self._end_frame_capture_candidate: int | None = None
        self._end_frame_capture_snapshot: int | None = None
        # While a draft is open, clicking the timeline keeps the video seek
        # behaviour and additionally writes the clicked frame into the sync
        # target input.  The target defaults to the end frame; focusing one of
        # the draft frame inputs retargets it.
        self._draft_timeline_sync_target: str = "end"
        self._selected_projected_section_ids: tuple[str, ...] = ()
        self._epoch_selection_initialized = False
        self._last_projected_section_ids: tuple[str, ...] = ()
        # The visible saved-condition filter is intentionally separate from
        # the hidden timeline projection picker. A Factor/Level pair identifies
        # a condition, while that condition may own several sections.
        self._saved_condition_factor_id = ""
        self._saved_condition_level_id = ""
        self._time_mode = True
        self._current_frame_time_us: int | None = None
        self._settings = SyncPreviewSettingsView()
        self._event_runs = ()
        self._resume_after_slider_seek = False
        self._epoch_viewport_update_pending = False
        self._build_ui()

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 12)
        root_layout.setSpacing(0)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("epochScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setObjectName("epochViewport")
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.viewport().installEventFilter(self)

        content = AnalysisLightGridContent()
        content.setObjectName("epochContent")
        content.setAutoFillBackground(False)
        register_analysis_light_grid_host(self, content, self.scroll)
        content_layout = QVBoxLayout(content)
        # Match the Golden surface's top inset, right gutter, and bottom
        # shadow reserve so all shared card origins are measured identically.
        content_layout.setContentsMargins(0, PAGE5_MARGIN_PAGE, PAGE5_MARGIN_PAGE, 0)
        content_layout.setSpacing(0)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._epoch_content_layout = content_layout

        body = QWidget()
        body.setObjectName("epochWorkspace")
        body.setMinimumWidth(
            PAGE5_RECORDINGS_WIDTH
            + PAGE5_SPACING
            + PAGE5_CENTER_MIN_WIDTH
            + PAGE5_SPACING
            + PAGE5_INSPECTOR_WIDTH
        )
        body.setMaximumWidth(16777215)
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._epoch_workspace = body
        body_layout = QGridLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setHorizontalSpacing(PAGE5_SPACING)
        body_layout.setVerticalSpacing(PAGE5_TIMELINE_GAP)
        self._epoch_body_grid = body_layout

        recordings = self._build_recordings_panel()

        # The center header and video card share Golden's compact top row.
        main_column = QWidget()
        main_column.setObjectName("epochMainWorkspace")
        main_column.setMinimumWidth(PAGE5_CENTER_MIN_WIDTH)
        main_column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._epoch_main_column = main_column
        main_column_layout = QVBoxLayout(main_column)
        main_column_layout.setContentsMargins(0, 0, 0, 0)
        main_column_layout.setSpacing(0)
        main_column_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._epoch_main_column_layout = main_column_layout

        header = QWidget()
        header.setObjectName("epochHeader")
        header.setFixedHeight(PAGE5_HEIGHT_HEADER)
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._epoch_header = header
        header_layout = QHBoxLayout(header)
        # 4 px top inset puts the title at the Golden title line (y=80).
        header_layout.setContentsMargins(0, 4, 0, 0)
        header_layout.setSpacing(8)
        title = QLabel("Label Epoch")
        title.setObjectName("epochTitle")
        header_layout.addWidget(title)
        header_layout.addStretch(1)
        self.meta_badge = QLabel("未选择记录")
        self.meta_badge.setObjectName("epochMetaBadge")
        self.meta_badge.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.meta_badge.setMaximumWidth(180)
        header_layout.addWidget(self.meta_badge)
        self.error_banner = QLabel()
        self.error_banner.setObjectName("epochErrorBanner")
        self.error_banner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.error_banner.setMaximumWidth(220)
        self.error_banner.setVisible(False)
        header_layout.addWidget(self.error_banner)
        # GPS Epoch entry button.  Disabled until the project has a saved V2
        # experiment design with an active factor; factor/level management
        # stays on this page by design.
        self.gps_entry_button = AoiPillActionButton("GPS Epoch")
        self.gps_entry_button.setObjectName("epochGpsEntryButton")
        self.gps_entry_button.setEnabled(True)
        self.gps_entry_button.setToolTip("进入 GPS Epoch 标注页")
        self.gps_entry_button.clicked.connect(self._on_gps_entry_clicked)
        header_layout.addWidget(self.gps_entry_button)
        main_column_layout.addWidget(header)

        self._epoch_header_gap = QWidget()
        self._epoch_header_gap.setFixedHeight(PAGE5_HEADER_GAP)
        main_column_layout.addWidget(self._epoch_header_gap)
        video_column = self._build_video_column()
        main_column_layout.addWidget(video_column, 1)

        timeline_card = self._build_timeline_card()
        inspector = self._build_right_panel()
        body_layout.addWidget(recordings, 0, 0)
        body_layout.addWidget(main_column, 0, 1)
        # Same grid as the Golden (Event) page: top row stretches, timeline
        # row stays at its fixed height.
        body_layout.addWidget(timeline_card, 1, 0, 1, 2)
        body_layout.addWidget(inspector, 0, 2, 2, 1)
        body_layout.setAlignment(inspector, Qt.AlignmentFlag.AlignTop)
        body_layout.setColumnStretch(0, 0)
        body_layout.setColumnStretch(1, 1)
        body_layout.setColumnStretch(2, 0)
        body_layout.setRowStretch(0, 1)
        body_layout.setRowStretch(1, 0)
        content_layout.addWidget(body, 0)

        # Import is reserved by the current contract.  Keep compatibility
        # objects, but do not put an unusable footer in the workspace.
        self.importer_card = QFrame()
        self.importer_card.setObjectName("epochImporterCard")
        install_analysis_light_card_shadow(self.importer_card)
        importer_layout = QHBoxLayout(self.importer_card)
        self.importer_status = QLabel("Import labels — Reserved: no importer is configured yet")
        importer_layout.addWidget(self.importer_status)
        self.importer_action = QPushButton("Import")
        self.importer_action.setEnabled(False)
        importer_layout.addWidget(self.importer_action)
        self.importer_card.setVisible(False)

        self.scroll.setWidget(content)
        root_layout.addWidget(self.scroll)

        self._update_save_enabled()

    def _build_recordings_panel(self) -> QWidget:
        self.recording_browser = RecordingListPanel(
            self,
            show_analysis_source_selector=False,
            panel_mode="epoch",
            enable_shadow=False,
            golden_geometry=True,
            event_style=True,
        )
        # Opt into the exact compact Golden row/container geometry.
        self.recording_browser.setObjectName("eventPage5RecordingsCard")
        self.recording_browser.recording_selected.connect(self._on_recording_selected)
        self.recording_browser.analysis_source_changed.connect(
            self.analysis_source_changed
        )
        self.recording_list = self.recording_browser.list_widget
        self.page8_recording_list = self.recording_list
        self.recording_search = self.recording_browser.search
        self.list_footer_lbl = self.recording_browser.page_label
        return self.recording_browser

    def set_analysis_sources_by_recording(
        self,
        sources_by_recording,
        selected_by_recording: dict[str, str] | None = None,
    ) -> None:
        """Store and render the backend-provided source catalog for the active recording."""
        normalized: dict[str, tuple[Any, ...]] = {}
        for rec_id, sources in dict(sources_by_recording or {}).items():
            key = str(rec_id or "").strip()
            if key:
                normalized[key] = tuple(sources or ())
        self._analysis_sources_by_recording = normalized
        for rec_id, src_id in dict(selected_by_recording or {}).items():
            key = str(rec_id or "").strip()
            val = str(src_id or "").strip()
            if key and val:
                self._selected_source_by_recording[key] = val
        self.recording_browser.set_analysis_sources_by_recording(
            sources_by_recording
        )
        self._sync_source_combo_options()

    def _active_recording_id(self) -> str:
        if self._source is not None:
            rec_id = str(getattr(self._source, "recording_id", "") or "").strip()
            if rec_id:
                return rec_id
        browser_rec = str(self.recording_browser.current_recording_id() or "").strip()
        if browser_rec:
            return browser_rec
        if self._raw_recordings:
            first = self._raw_recordings[0]
            if isinstance(first, str):
                return first.strip()
            return str(getattr(first, "recording_id", "") or "").strip()
        return ""

    def _sync_recording_confirmation_button(self) -> None:
        """Render the footer action for the active recording's state."""
        button = getattr(self, "save_recording_epochs_button", None)
        if button is None:
            return
        recording_id = self._active_recording_id()
        confirmed = bool(
            recording_id and recording_id in self._confirmed_recording_ids
        )
        if self._section_revision is not None:
            confirmed = str(getattr(self._section_revision, "status", "")) == "FINALIZED"
        button.setText("重新标记记录" if confirmed else "确认本记录完成")
        button.setAccessibleName(
            "重新标记当前 recording 的 Label Epoch"
            if confirmed
            else "确认当前 recording 的 Label Epoch"
        )
        button.setToolTip(
            "重新打开当前 recording 的 Epoch 标注"
            if confirmed
            else "确认当前 recording 的 source 和 Epoch revision 已核对完成"
        )
        button.setProperty("recordingConfirmed", confirmed)
        style = button.style()
        style.unpolish(button)
        style.polish(button)
        button.update()

    def set_event_run_options_for_recording(
        self, project_id: str, recording_id: str, runs, preferred_run_id=None,
    ) -> None:
        if self._event_catalog_project_id not in {None, str(project_id)}:
            return
        self._event_catalog_project_id = str(project_id)
        self._event_run_options_by_recording[str(recording_id)] = tuple(runs or ())
        self._event_run_catalog_errors.discard(str(recording_id))
        if preferred_run_id and str(recording_id) not in self._event_source_by_recording:
            self._event_source_by_recording[str(recording_id)] = str(preferred_run_id)
        if str(recording_id) == self._active_recording_id():
            self._sync_source_combo_options()

    def set_event_run_catalog_error(self, project_id: str, recording_id: str, error) -> None:
        if self._event_catalog_project_id not in {None, str(project_id)}:
            return
        self._event_catalog_project_id = str(project_id)
        self._event_run_catalog_errors.add(str(recording_id))
        if str(recording_id) == self._active_recording_id():
            self._sync_source_combo_options()

    def clear_event_run_catalog(self) -> None:
        self._event_catalog_project_id = None
        self._event_run_options_by_recording.clear()
        self._event_run_catalog_errors.clear()
        self._event_source_by_recording.clear()
        self._sync_source_combo_options()

    def _sync_source_combo_options(self) -> None:
        if not hasattr(self, "source_combo"):
            return
        combo = self.source_combo
        self._source_combo_updating = True
        combo.blockSignals(True)
        combo.clear()
        rec_id = self._active_recording_id()
        if not rec_id:
            combo.addItem("请先选择记录", "")
            combo.setEnabled(False)
            combo.blockSignals(False)
            self._source_combo_updating = False
            return
        choices = build_epoch_source_choices(
            rec_id,
            self._analysis_sources_by_recording.get(rec_id, ()),
            self._event_run_options_by_recording.get(rec_id, ()),
            rec_id in self._event_run_catalog_errors,
        )
        self._epoch_source_choices = {choice.key: choice for choice in choices}
        for choice in choices:
            combo.addItem(choice.label, choice.key)
            index = combo.count() - 1
            combo.setItemData(index, choice.tooltip, Qt.ItemDataRole.ToolTipRole)
            if not choice.available:
                combo.model().item(index).setEnabled(False)
        preferred_source = self._selected_source_by_recording.get(rec_id)
        if not preferred_source:
            preferred_source = next((str(getattr(source, "source_id", ""))
                for source in self._analysis_sources_by_recording.get(rec_id, ())
                if getattr(source, "selected", False)), "original_scene")
        event_run_id = self._event_source_by_recording.get(rec_id, NATIVE_EVENT_RUN_ID)
        key = epoch_source_choice_key(preferred_source, event_run_id)
        target = combo.findData(key)
        if target < 0 or not self._epoch_source_choices[key].available:
            target = combo.findData("original_scene")
        combo.setCurrentIndex(target)
        combo.setEnabled(True)
        self._update_source_combo_tooltip(target)
        combo.blockSignals(False)
        self._source_combo_updating = False

    def _update_source_combo_tooltip(self, index: int | None = None) -> None:
        combo = getattr(self, "source_combo", None)
        if combo is None:
            return
        resolved_index = combo.currentIndex() if index is None else index
        tooltip = combo.itemData(resolved_index, Qt.ItemDataRole.ToolTipRole)
        combo.setToolTip(str(tooltip or combo.itemText(resolved_index)))

    def _on_source_combo_changed(self, index: int) -> None:
        if self._source_combo_updating or index < 0:
            return
        rec_id = self._active_recording_id()
        choice = self._epoch_source_choices.get(str(self.source_combo.itemData(index) or ""))
        if not rec_id or choice is None:
            return
        if not choice.available:
            self._sync_source_combo_options()
            return
        current_source = str(self._selected_source_by_recording.get(rec_id)
            or getattr(self._source, "analysis_source_id", "") or "original_scene")
        current_event = self._event_source_by_recording.get(rec_id, NATIVE_EVENT_RUN_ID)
        if choice.key == epoch_source_choice_key(current_source, current_event):
            return
        if self._draft_dirty or self._draft_range_locked or self.draft_form_widget.isVisible():
            self._sync_source_combo_options()
            self.set_error("当前 Epoch 草稿尚未保存，请先保存或放弃草稿后再切换数据源。")
            return
        self._selected_source_by_recording[rec_id] = choice.source_id
        self._event_source_by_recording[rec_id] = choice.event_run_id
        self._update_source_combo_tooltip(index)
        if choice.source_id != current_source:
            self.analysis_source_changed.emit(rec_id, choice.source_id)
        self.event_source_selected.emit(rec_id, choice.source_id, choice.event_run_id)

    def _build_video_column(self) -> QWidget:
        column = QWidget()
        column.setObjectName("epochCenterColumn")
        column.setMinimumWidth(0)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._epoch_video_column = column
        column_layout = QVBoxLayout(column)
        column_layout.setContentsMargins(0, 0, 0, 0)
        column_layout.setSpacing(0)

        self.video_player_panel = UnifiedVideoPlayerPanel("Scene video · epoch labeling")
        self.video_player_panel.setProperty("epochVideoCard", True)
        install_analysis_light_card_shadow(self.video_player_panel)
        self.video_card = self.video_player_panel
        self.video_player_panel.setMinimumWidth(PAGE5_CENTER_MIN_WIDTH)
        player_root = self.video_player_panel.layout()
        if player_root is not None:
            player_root.setContentsMargins(8, 8, 8, 6)
            player_root.setSpacing(4)
            self._epoch_player_root = player_root
        header_widget = self.video_player_panel.findChild(
            QWidget, "unifiedVideoPlayerHeader"
        )
        if header_widget is not None:
            header_widget.setVisible(False)

        # Keep the source selector, gaze status and Golden-position gaze
        # toggles together in one 40 px toolbar. Epoch-specific toggles remain
        # real controls, but live in the inspector so the shared video geometry
        # stays clear.
        self.video_top_controls = QWidget(self.video_player_panel)
        self.video_top_controls.setObjectName("epochVideoTopControls")
        self.video_top_controls.setFixedHeight(40)
        top_controls = QHBoxLayout(self.video_top_controls)
        top_controls.setContentsMargins(0, 0, 0, 0)
        top_controls.setSpacing(6)
        source_label = QLabel("数据源：", objectName="epochMutedLabel")
        source_label.setFixedHeight(30)
        top_controls.addWidget(source_label)
        self.source_combo = _EpochSourceComboBox(self.video_top_controls)
        self.source_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.source_combo.setMaximumWidth(198)
        self.source_combo.setToolTip("选择当前记录的查看与标注数据源")
        self.source_combo.currentIndexChanged.connect(self._on_source_combo_changed)
        top_controls.addWidget(self.source_combo, 1)
        self.gaze_status = QLabel("Gaze Event: —", objectName="epochMutedLabel")
        self.gaze_status.setFixedWidth(96)
        self.gaze_status.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.gaze_status.setToolTip("当前数据源的 Gaze Event 状态")
        top_controls.addWidget(self.gaze_status)
        toolbar_divider = QFrame(self.video_top_controls)
        toolbar_divider.setObjectName("eventPage5ControlDivider")
        toolbar_divider.setFrameShape(QFrame.Shape.VLine)
        toolbar_divider.setFixedHeight(22)
        top_controls.addWidget(toolbar_divider)
        self.current_frame_lbl = QLabel("当前帧 000000")
        self.current_frame_lbl.setObjectName("epochFrameLabel")
        self.current_frame_lbl.setToolTip("当前播放帧")
        self.current_frame_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.video_top_controls.setObjectName("epochOverlayRow")
        self.overlay_row_widget = self.video_top_controls

        # Compatibility event-run combo retained for controller signal wiring.
        self.event_run_combo = _Page5EventComboBox(self.video_top_controls)
        self.event_run_combo.setObjectName("epochEventRunCombo")
        self.event_run_combo.setToolTip("事件来源来自已完成的真实事件运行")
        self.event_run_combo.currentIndexChanged.connect(self._on_event_run_changed)
        self.event_run_combo.setVisible(False)

        self.show_gaze_btn = QToolButton(self.video_top_controls)
        self.show_gaze_btn.setObjectName("epochOverlayButton")
        self.show_gaze_btn.setText("显示注视")
        self.show_gaze_btn.setFixedHeight(30)
        self.show_gaze_btn.setCheckable(True)
        self.show_gaze_btn.setChecked(True)
        self.show_gaze_btn.setVisible(False)
        self.show_gaze_btn.toggled.connect(self._on_overlay_toggled)
        self.show_gaze_btn.setToolTip("切换当前帧上的注视点")
        self.show_gaze_trail_btn = QToolButton(self.video_top_controls)
        self.show_gaze_trail_btn.setObjectName("epochOverlayButton")
        self.show_gaze_trail_btn.setText("注视拖尾")
        self.show_gaze_trail_btn.setFixedHeight(30)
        self.show_gaze_trail_btn.setCheckable(True)
        self.show_gaze_trail_btn.setChecked(True)
        self.show_gaze_trail_btn.setVisible(False)
        self.show_gaze_trail_btn.toggled.connect(self._on_overlay_toggled)
        self.show_gaze_trail_btn.setToolTip("切换注视点拖尾")
        top_controls.addStretch(1)
        self.show_event_btn = QToolButton()
        self.show_event_btn.setObjectName("epochOverlayButton")
        self.show_event_btn.setText("显示 Fixation")
        self.show_event_btn.setFixedHeight(30)
        self.show_event_btn.setCheckable(True)
        self.show_event_btn.setChecked(True)
        self.show_event_btn.toggled.connect(self._on_overlay_toggled)
        self.show_mask_btn = QToolButton()
        self.show_mask_btn.setObjectName("epochOverlayButton")
        self.show_mask_btn.setText("显示 Mapping")
        self.show_mask_btn.setFixedHeight(30)
        self.show_mask_btn.setCheckable(True)
        self.show_mask_btn.toggled.connect(self._on_mapping_overlay_toggled)
        self.show_semantic_btn = QToolButton()
        self.show_semantic_btn.setObjectName("epochOverlayButton")
        self.show_semantic_btn.setText("显示语义注释")
        self.show_semantic_btn.setFixedHeight(30)
        self.show_semantic_btn.setCheckable(True)
        self.show_semantic_btn.toggled.connect(self._on_mapping_overlay_toggled)
        self.show_epoch_btn = QToolButton()
        self.show_epoch_btn.setObjectName("epochOverlayButton")
        self.show_epoch_btn.setText("显示 Epoch 注释")
        self.show_epoch_btn.setFixedHeight(30)
        self.show_epoch_btn.setCheckable(True)
        self.show_epoch_btn.setChecked(True)
        self.show_epoch_btn.toggled.connect(self._on_epoch_overlay_toggled)
        self.overlay_menu_btn = QToolButton(self)
        self.overlay_menu_btn.setObjectName("epochOverlayMenuButton")
        self.overlay_menu_btn.setText("叠加设置 ▾")
        self.overlay_menu_btn.setFixedHeight(30)
        self.overlay_menu_btn.setVisible(False)
        self.overlay_menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        overlay_menu = QMenu(self.overlay_menu_btn)
        overlay_menu.setObjectName("epochOverlayMenu")
        self._overlay_actions: dict[str, Any] = {}
        for key, button in (
            ("fixation", self.show_event_btn),
            ("mapping", self.show_mask_btn),
            ("semantic", self.show_semantic_btn),
            ("epoch", self.show_epoch_btn),
        ):
            action = overlay_menu.addAction(button.text())
            action.setCheckable(True)
            action.setChecked(button.isChecked())
            action.toggled.connect(button.setChecked)
            button.toggled.connect(action.setChecked)
            self._overlay_actions[key] = action
        self.overlay_menu_btn.setMenu(overlay_menu)
        self.gaze_source_status = QLabel("真实样本", objectName="epochMutedLabel")
        self.gaze_source_status.setToolTip("当前视频的注视样本来源状态")

        if player_root is not None:
            viewport_index = player_root.indexOf(self.video_player_panel._viewport_host)
            player_root.insertWidget(max(0, viewport_index), self.video_top_controls, 0)

        self.canvas = _EpochFrameCanvas()
        self.canvas.setObjectName("epochFrameCanvas")
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.canvas.set_placeholder_text("请在左侧选择被试/记录以加载场景视频")
        self.video_canvas = self.canvas
        self.video_player_panel.set_viewport(self.canvas)

        self.video_controls = QWidget()
        self.video_controls.setObjectName("epochVideoControls")
        self.video_controls.setFixedHeight(40)
        transport_grid = QGridLayout(self.video_controls)
        transport_grid.setContentsMargins(0, 0, 0, 0)
        transport_grid.setHorizontalSpacing(8)
        transport_grid.setVerticalSpacing(0)
        self._epoch_transport_grid = transport_grid

        # Recording selection is owned by the shared left browser.  Keep this
        # hidden handle for old integrations that introspect the page.
        self.recording_combo = QComboBox()
        self.recording_combo.setObjectName("epochRecordingCombo")
        self.recording_combo.setVisible(False)

        # (4) 播放进度条行
        self.current_time_lbl = QLabel("时间不可用", objectName="epochTimeLabel")
        self.current_time_lbl.setFixedWidth(92)
        self.current_time_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setObjectName("epochSeekSlider")
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setMinimumWidth(0)
        self.seek_slider.sliderMoved.connect(self._on_slider_moved)
        self.seek_slider.sliderPressed.connect(self._on_seek_slider_pressed)
        self.seek_slider.sliderReleased.connect(self._on_seek_slider_released)
        self.duration_lbl = QLabel("时间不可用", objectName="epochTimeLabel")
        self.duration_lbl.setFixedWidth(92)
        self.duration_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # (5) 播放控制行
        self.transport_controls = QWidget(self.video_controls)
        self.transport_controls.setObjectName("epochTransportControls")
        action_row = QHBoxLayout(self.transport_controls)
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(6)
        for icon_role, tip, action, attr in (
            ("first_frame", "跳到开头", lambda: self.seek_frame_requested.emit(0), "jump_start_btn"),
            ("previous_frame", "上一帧", lambda: self.step_frames_requested.emit(-1), "step_back_btn"),
        ):
            button = QToolButton()
            button.setObjectName("epochPlaybackTool")
            set_playback_icon(button, icon_role)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.setFixedSize(32, 30)
            button.clicked.connect(action)
            action_row.addWidget(button)
            setattr(self, attr, button)
        self.play_btn = QToolButton()
        self.play_btn.setObjectName("epochPlaybackTool")
        self.play_btn.setProperty("playbackRole", "play")
        set_playback_icon(self.play_btn, "play", primary=True)
        self.play_btn.setToolTip("播放")
        self.play_btn.setFixedSize(32, 30)
        self.play_btn.setCheckable(True)
        self.play_btn.clicked.connect(self._on_play_button_clicked)
        action_row.addWidget(self.play_btn)
        for icon_role, tip, action, attr in (
            ("next_frame", "下一帧", lambda: self.step_frames_requested.emit(1), "step_forward_btn"),
            (
                "last_frame",
                "跳到结尾",
                lambda: self.seek_frame_requested.emit(max(0, self.seek_slider.maximum())),
                "jump_end_btn",
            ),
        ):
            button = QToolButton()
            button.setObjectName("epochPlaybackTool")
            set_playback_icon(button, icon_role)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.setFixedSize(32, 30)
            button.clicked.connect(action)
            action_row.addWidget(button)
            setattr(self, attr, button)
        self.rate_combo = _EpochRateComboBox()
        self.rate_combo.addItems(RATE_ITEMS)
        self.rate_combo.setCurrentText("1.0×")
        self.rate_combo.setToolTip("播放速度：0.1×、0.2×、0.5×、1×、2×、5×、10×")
        self.rate_combo.currentTextChanged.connect(self._on_rate_changed)
        action_row.addWidget(self.rate_combo)
        self.time_frame_btn = QToolButton()
        self.time_frame_btn.setObjectName("epochUtilityButton")
        self.time_frame_btn.setText("时间")
        self.time_frame_btn.setToolTip("在时间显示与帧号显示之间切换")
        self.time_frame_btn.setFixedHeight(30)
        self.time_frame_btn.setCheckable(True)
        self.time_frame_btn.setMinimumWidth(
            max(
                QFontMetrics(self.time_frame_btn.font()).horizontalAdvance(text)
                for text in ("时间", "帧数")
            )
            + 20
        )
        self.time_frame_btn.clicked.connect(self._toggle_time_mode)
        action_row.addWidget(self.time_frame_btn)
        action_row.addStretch(1)
        self.camera_btn = QToolButton()
        self.fullscreen_btn = QToolButton()
        for button in (self.camera_btn, self.fullscreen_btn):
            button.setEnabled(False)
            button.setVisible(False)
        self.transport_divider = QFrame(self.video_controls)
        self.transport_divider.setObjectName("eventPage5ControlDivider")
        self.transport_divider.setFrameShape(QFrame.Shape.VLine)
        self.transport_divider.setFixedHeight(24)
        self._epoch_timecodes_stacked = False
        self._arrange_epoch_transport_row(stacked=False)

        # The interval editor lives in the right annotation card. Keep the
        # hidden duplicate row out of the video card to focus on playback.
        range_row_widget = QWidget(self.video_controls)
        range_row_widget.setObjectName("epochLegacyRangeRow")
        range_row_widget.setVisible(False)
        range_row = QHBoxLayout(range_row_widget)
        range_row.setContentsMargins(0, 0, 0, 0)
        range_row.setSpacing(6)
        range_row.addWidget(QLabel("区间帧范围", objectName="epochSectionTitle"))
        in_button = QToolButton()
        in_button.setObjectName("epochRangeTool")
        in_button.setText("[ In")
        in_button.setFixedHeight(26)
        in_button.setToolTip("将当前帧设为起始帧")
        in_button.clicked.connect(self._set_in_to_current)
        range_row.addWidget(in_button)
        self.start_spin = QSpinBox()
        self.start_spin.setObjectName("epochRangeSpin")
        self.start_spin.setRange(0, 0)
        self.start_spin.valueChanged.connect(self._on_range_spin_changed)
        range_row.addWidget(self.start_spin)
        range_row.addWidget(QLabel("~"))
        out_button = QToolButton()
        out_button.setObjectName("epochRangeTool")
        out_button.setText("Out ]")
        out_button.setFixedHeight(26)
        out_button.setToolTip("将当前帧设为结束帧")
        out_button.clicked.connect(self._set_out_to_current)
        range_row.addWidget(out_button)
        self.end_spin = QSpinBox()
        self.end_spin.setObjectName("epochRangeSpin")
        self.end_spin.setRange(0, 0)
        self.end_spin.valueChanged.connect(self._on_range_spin_changed)
        range_row.addWidget(self.end_spin)
        range_row.addStretch(1)
        self.start_frame_badge = QLabel("起始帧 000000", objectName="epochFrameBadge")
        self.end_frame_badge = QLabel("结束帧 000000", objectName="epochFrameBadge")
        range_row.addWidget(self.start_frame_badge)
        range_row.addWidget(self.end_frame_badge)
        self.legacy_range_row_widget = range_row_widget

        self.video_player_panel.set_controls_widget(self.video_controls)
        column_layout.addWidget(self.video_player_panel, 1)
        self._sync_source_combo_options()
        return column

    def _arrange_epoch_transport_row(self, *, stacked: bool) -> None:
        """Place the current/duration timecodes in one slot at narrow width."""
        grid = getattr(self, "_epoch_transport_grid", None)
        if grid is None:
            return
        for widget in (
            self.current_time_lbl,
            self.seek_slider,
            self.duration_lbl,
            self.transport_divider,
            self.transport_controls,
        ):
            grid.removeWidget(widget)
        if stacked:
            grid.addWidget(self.current_time_lbl, 0, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.duration_lbl, 1, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.seek_slider, 0, 1, 2, 1)
            grid.addWidget(self.transport_divider, 0, 2, 2, 1)
            grid.addWidget(self.transport_controls, 0, 3, 2, 1)
            grid.setRowStretch(0, 1)
            grid.setRowStretch(1, 1)
            grid.setColumnStretch(1, 1)
        else:
            grid.addWidget(self.current_time_lbl, 0, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.seek_slider, 0, 1)
            grid.addWidget(self.duration_lbl, 0, 2, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.transport_divider, 0, 3, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(self.transport_controls, 0, 4)
            grid.setRowStretch(0, 1)
            grid.setRowStretch(1, 0)
            grid.setColumnStretch(1, 1)
        grid.invalidate()
        grid.activate()
        self._epoch_timecodes_stacked = bool(stacked)

    def _update_epoch_timecode_layout(self) -> None:
        panel = getattr(self, "video_player_panel", None)
        if panel is not None:
            self._arrange_epoch_transport_row(stacked=panel.width() <= 640)

    def _build_timeline_card(self) -> QWidget:
        """Build the Epoch-specific lanes on the shared Golden card geometry."""
        timeline_card = QFrame()
        timeline_card.setObjectName("epochTimelineCard")
        timeline_card.setProperty("epochTimeline", True)
        install_analysis_light_card_shadow(timeline_card)
        timeline_card.setFixedHeight(PAGE5_TIMELINE_HEIGHT_MIN)
        self.timeline_card = timeline_card
        timeline_layout = QVBoxLayout(timeline_card)
        timeline_layout.setContentsMargins(12, 4, 12, 4)
        timeline_layout.setSpacing(2)
        timeline_toolbar = EpochTimelineCardToolbar(
            toolbar_object_name="epochTimelineToolbar",
            title_object_name="epochTimelineTitle",
            slider_object_name="epochTimelineZoomSlider",
            parent=timeline_card,
        )
        self._timeline_toolbar = timeline_toolbar
        self.timeline_zoom_in_btn = timeline_toolbar.zoom_in_btn
        self.timeline_zoom_out_btn = timeline_toolbar.zoom_out_btn
        self.timeline_fit_btn = timeline_toolbar.fit_btn
        self.timeline_zoom = timeline_toolbar.zoom_slider
        self.timeline_current_lbl = timeline_toolbar.current_lbl
        self.timeline_range_lbl = timeline_toolbar.range_lbl
        self.timeline_visible_lbl = timeline_toolbar.visible_lbl
        timeline_toolbar.zoom_value_changed.connect(self._on_timeline_zoom_changed)
        timeline_toolbar.zoom_out_requested.connect(
            lambda: self._zoom_epoch_timeline(1.5)
        )
        timeline_toolbar.zoom_in_requested.connect(
            lambda: self._zoom_epoch_timeline(1.0 / 1.5)
        )
        timeline_toolbar.fit_requested.connect(self._on_epoch_timeline_fit)
        timeline_layout.addWidget(timeline_toolbar)

        self.timeline = _EpochTimelineCanvas()
        self.timeline_canvas = self.timeline
        self.timeline.seek_requested.connect(self._on_timeline_seek)
        self.timeline.epoch_span_clicked.connect(self._on_timeline_epoch_span_clicked)
        self.timeline.end_frame_candidate_changed.connect(
            self._on_end_frame_candidate_changed
        )
        self.timeline.end_frame_capture_committed.connect(
            self._on_end_frame_capture_committed
        )

        self.timeline_content = _EpochTimelineContent(self.timeline)
        self.timeline_content.sync_width()
        self.timeline_scroll = _Page5TimelineScrollArea()
        self.timeline_scroll.setObjectName("epochTimelineScrollArea")
        self.timeline_scroll.setWidget(self.timeline_content)
        self.timeline_scroll.viewport_width_changed.connect(
            self.timeline.set_viewport_width
        )
        self.timeline_scroll.viewport_width_changed.connect(
            self._sync_timeline_visible_window
        )
        self.timeline_scroll.horizontalScrollBar().valueChanged.connect(
            self._sync_timeline_visible_window
        )
        self.timeline.width_changed.connect(self.timeline_content.sync_width)
        self.timeline.width_changed.connect(self._sync_timeline_visible_window)
        self.timeline.time_range_changed.connect(self._sync_timeline_visible_window)
        self.timeline.viewport_us_changed.connect(self._sync_timeline_visible_window)
        self.timeline.playhead_timestamp_changed.connect(
            self._sync_timeline_visible_window
        )

        timeline_body = QWidget()
        timeline_body.setObjectName("epochTimelineBody")
        timeline_body.setFixedHeight(self.timeline_content.height())
        timeline_body_layout = QHBoxLayout(timeline_body)
        timeline_body_layout.setContentsMargins(0, 0, 0, 0)
        timeline_body_layout.setSpacing(0)
        timeline_label_column = QWidget()
        timeline_label_column.setObjectName("epochTimelineLabelColumn")
        timeline_label_column.setFixedSize(
            _EpochTimelineCanvas.TRACK_LABEL_WIDTH,
            self.timeline_content.height(),
        )
        timeline_label_layout = QVBoxLayout(timeline_label_column)
        timeline_label_layout.setContentsMargins(0, 0, 0, 0)
        timeline_label_layout.setSpacing(0)
        timeline_label_layout.addSpacing(self.timeline_content.ruler.height())
        self.timeline_labels = _EpochTimelineLabels()
        timeline_label_layout.addWidget(self.timeline_labels)
        timeline_body_layout.addWidget(timeline_label_column)
        timeline_body_layout.addWidget(self.timeline_scroll, 1)
        self.timeline_label_column = timeline_label_column
        self.timeline_body = timeline_body
        timeline_layout.addWidget(timeline_body)
        timeline_layout.addStretch(1)
        self._sync_timeline_visible_window()
        return timeline_card

    def _sync_timeline_visible_window(self, *_args: Any) -> None:
        """Keep the Epoch board and its ruler aligned with the scroll viewport."""
        scroll_area = getattr(self, "timeline_scroll", None)
        timeline = getattr(self, "timeline", None)
        content = getattr(self, "timeline_content", None)
        if scroll_area is None or timeline is None or content is None:
            return
        scroll_x = int(scroll_area.horizontalScrollBar().value())
        viewport_width = max(0, int(scroll_area.viewport().width()))
        timeline.set_visible_window(scroll_x, viewport_width)
        content.ruler.set_visible_window(scroll_x, viewport_width)
        content.ruler.update_playhead(timeline.playhead_us)
        if hasattr(self, "timeline_current_lbl"):
            playhead = timeline.playhead_us
            current_text = (
                "当前 —"
                if playhead is None
                else f"当前 {_Page5TimelineCanvas._format_tick(playhead)}"
            )
            duration_us = max(0, int(timeline._end_us) - int(timeline._start_us))
            duration_text = (
                "总长 —"
                if duration_us <= 1
                else f"总长 {_Page5TimelineCanvas._format_tick(duration_us)}"
            )
            visible_text = f"可视 {max(0, timeline._viewport_us) / 1_000_000.0:.1f} s"
            self._timeline_toolbar.set_readouts(
                current_text, duration_text, visible_text
            )

    def _build_right_panel(self) -> QWidget:
        panel = QScrollArea(self)
        panel.setObjectName("epochInspectorScroll")
        panel.setWidgetResizable(True)
        panel.setFrameShape(QFrame.Shape.NoFrame)
        panel.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        panel.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        panel.setFixedWidth(PAGE5_INSPECTOR_WIDTH)
        panel.viewport().setAutoFillBackground(False)
        self._epoch_inspector_scroll = panel
        self._epoch_right_panel = panel
        content = QWidget()
        content.setObjectName("epochRightPanel")
        content.setMinimumWidth(0)
        content.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Minimum,
        )
        self._epoch_inspector_content = content
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self._epoch_inspector_layout = layout
        panel.setWidget(content)

        display_card = QFrame(content)
        display_card.setObjectName("epochDisplayControlCard")
        self._epoch_display_card = display_card
        install_analysis_light_card_shadow(display_card)
        display_layout = QVBoxLayout(display_card)
        display_layout.setContentsMargins(12, 10, 12, 10)
        display_layout.setSpacing(6)
        self._epoch_display_layout = display_layout
        display_layout.addWidget(
            QLabel("画面显示与状态", objectName="epochSectionTitle")
        )
        overlay_grid = QGridLayout()
        overlay_grid.setContentsMargins(0, 0, 0, 0)
        overlay_grid.setHorizontalSpacing(6)
        overlay_grid.setVerticalSpacing(6)
        for index, button in enumerate(
            (
                self.show_event_btn,
                self.show_mask_btn,
                self.show_semantic_btn,
                self.show_epoch_btn,
            )
        ):
            button.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
            overlay_grid.addWidget(button, index // 2, index % 2)
        display_layout.addLayout(overlay_grid)
        self.current_frame_lbl.setParent(display_card)
        self.current_frame_lbl.setVisible(False)
        self.current_frame_lbl.setWordWrap(True)
        self.gaze_source_status.setWordWrap(True)
        for status in (
            self.gaze_source_status,
        ):
            status.setMinimumWidth(0)
            status.setSizePolicy(
                QSizePolicy.Policy.Ignored,
                QSizePolicy.Policy.Preferred,
            )
            display_layout.addWidget(status)
        self.save_state_lbl = QLabel("", content)
        self.save_state_lbl.setObjectName("epochMutedLabel")
        self.save_state_lbl.setWordWrap(True)
        self.save_state_lbl.setMinimumWidth(0)
        self.save_state_lbl.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.save_state_lbl.setVisible(False)
        self.save_state_lbl.setAccessibleName("Epoch 保存状态")
        display_layout.addWidget(self.save_state_lbl)
        layout.addWidget(display_card)

        design_card = QFrame()
        design_card.setObjectName("epochDesignCard")
        design_card.setMinimumWidth(0)
        design_card.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        install_analysis_light_card_shadow(design_card)
        self._epoch_design_card = design_card
        design_layout = QVBoxLayout(design_card)
        design_layout.setContentsMargins(12, 10, 12, 10)
        design_layout.setSpacing(8)
        self._epoch_design_layout = design_layout
        design_header = QHBoxLayout()
        design_header.addWidget(QLabel("实验设计", objectName="epochSectionTitle"))
        design_header.addStretch(1)
        design_header.addWidget(QLabel("项目共用", objectName="epochMutedLabel"))
        design_layout.addLayout(design_header)
        self.manage_design_button = QPushButton("管理因子与水平")
        self.manage_design_button.setObjectName("epochDesignManageButton")
        self.manage_design_button.setToolTip("为所有 recording 定义实际的因子名称和水平")
        self.manage_design_button.clicked.connect(self._open_factor_level_manager)
        design_layout.addWidget(self.manage_design_button)
        self.design_summary = QLabel("尚未定义因子和水平")
        self.design_summary.setObjectName("epochDesignSummary")
        self.design_summary.setWordWrap(True)
        self.design_summary.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.design_summary_scroll = QScrollArea(design_card)
        self.design_summary_scroll.setObjectName("epochDesignSummaryScroll")
        self.design_summary_scroll.setWidgetResizable(True)
        self.design_summary_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.design_summary_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.design_summary_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.design_summary_scroll.setMinimumHeight(0)
        self.design_summary_scroll.setWidget(self.design_summary)
        self._epoch_design_summary_size_policy = (
            self.design_summary_scroll.sizePolicy()
        )
        design_layout.addWidget(self.design_summary_scroll, 1)
        self.design_count_label = QLabel("0 个可用条件", objectName="epochMutedLabel")
        design_layout.addWidget(self.design_count_label)
        layout.addWidget(design_card)

        card = QFrame()
        card.setObjectName("epochAnnotationCard")
        card.setMinimumWidth(0)
        card.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )
        install_analysis_light_card_shadow(card)
        # Compatibility alias retained for existing page tests and callers.
        self._epoch_label_library = card
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(12, 10, 12, 10)
        card_layout.setSpacing(7)
        self._epoch_annotation_layout = card_layout
        header = QHBoxLayout()
        header.addWidget(QLabel("区间标注", objectName="epochSectionTitle"))
        header.addStretch(1)
        self.right_rec_badge = QLabel("—", objectName="epochMutedLabel")
        self.right_rec_badge.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.right_rec_badge.setMaximumWidth(96)
        header.addWidget(self.right_rec_badge)
        card_layout.addLayout(header)

        header_actions = QHBoxLayout()
        header_actions.setContentsMargins(0, 0, 0, 0)
        header_actions.setSpacing(6)
        self.export_sections_button = QPushButton("导出区间")
        self.export_sections_button.setObjectName("epochExportButton")
        self.export_sections_button.setToolTip("导出当前已确认的 Epoch 区间和因子水平")
        self.export_sections_button.clicked.connect(self.export_sections_requested)
        self.export_sections_button.setVisible(False)
        header_actions.addWidget(self.export_sections_button)
        # Marker-driven segmentation entry.  The button stays disabled until
        self.marker_generate_button = RecordingBatchRunButton(
            "按标记生成",
            fixed_height=28,
            border_radius=6,
            object_name="epochMarkerEntryButton",
            parent=self,
        )
        self.marker_generate_button.setAccessibleName("为所选录制按标记生成 Epoch")
        self.marker_generate_button.setToolTip("从实验标记自动生成区间：载入标记、定义起止规则、预览并批量保存")
        self.marker_generate_button.right_button.setToolTip("打开标记生成窗口：为所选 recording 批量配置起止规则、预览并提交")
        self.marker_generate_button.setRunEnabled(False, "等待标记服务绑定。")
        self.marker_generate_button.clicked.connect(self._open_marker_dialog)
        header_actions.addWidget(self.marker_generate_button, 1)
        card_layout.addLayout(header_actions)
        self.marker_entry_status = QLabel("", objectName="epochMarkerEntryStatus")
        self.marker_entry_status.setWordWrap(True)
        self.marker_entry_status.setMinimumWidth(0)
        self.marker_entry_status.setVisible(False)
        card_layout.addWidget(self.marker_entry_status)

        condition_row = QHBoxLayout()
        condition_row.addWidget(QLabel("当前条件", objectName="epochMutedLabel"))
        self.condition_combo = _Page5EventComboBox(card)
        self.condition_combo.setObjectName("epochConditionCombo")
        self.condition_combo.setMinimumWidth(0)
        self.condition_combo.setToolTip("选择要标注到当前视频区间的项目条件")
        self.condition_combo.currentIndexChanged.connect(self._on_condition_combo_changed)
        condition_row.addWidget(self.condition_combo, 1)
        # This projected condition id is hidden; assignments and editing
        # controls are sourced from the project V2 design.
        self.condition_combo.setVisible(False)
        card_layout.addLayout(condition_row)

        self.factor_selector_scroll = QScrollArea(card)
        self.factor_selector_scroll.setObjectName("epochFactorSelectorScroll")
        self.factor_selector_scroll.setWidgetResizable(True)
        self.factor_selector_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.factor_selector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.factor_selector_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.factor_selector_container = QWidget()
        self.factor_selector_container.setObjectName("epochFactorSelectorContainer")
        self.factor_selector_layout = QVBoxLayout(self.factor_selector_container)
        self.factor_selector_layout.setContentsMargins(0, 0, 0, 0)
        self.factor_selector_layout.setSpacing(6)
        self.factor_selector_scroll.setWidget(self.factor_selector_container)
        self.factor_selector_scroll.setMaximumHeight(118)
        self.factor_selector_scroll.setVisible(False)
        card_layout.addWidget(self.factor_selector_scroll, 0)
        self.condition_summary_label = QLabel("当前条件：未选择")
        self.condition_summary_label.setObjectName("epochConditionSummary")
        self.condition_summary_label.setWordWrap(True)
        self.condition_summary_label.setVisible(False)
        card_layout.addWidget(self.condition_summary_label, 0)

        self.label_epoch_selection_combo = _EpochLabelSelectionComboBox(card)
        self.label_epoch_selection_combo.setAccessibleName("时间轴显示条件")
        self.label_epoch_selection_combo.setToolTip("选择时间轴中要显示的已保存区间；默认显示全部")
        self.label_epoch_selection_combo.selection_changed.connect(
            self._on_epoch_selection_changed
        )
        # Keep the projected-section selection model available internally;
        # showing individual ranges here would confuse section instances with
        # the visible Factor/Level condition controls below.
        self.label_epoch_selection_combo.setVisible(False)
        card_layout.addWidget(self.label_epoch_selection_combo)

        saved_condition_filter = QWidget(card)
        saved_condition_filter.setObjectName("epochSavedConditionFilter")
        saved_condition_filter_layout = QHBoxLayout(saved_condition_filter)
        saved_condition_filter_layout.setContentsMargins(0, 0, 0, 0)
        saved_condition_filter_layout.setSpacing(7)
        self.saved_condition_factor_combo = _EpochSavedConditionComboBox(saved_condition_filter)
        self.saved_condition_factor_combo.setObjectName("epochSavedFactorCombo")
        self.saved_condition_factor_combo.setAccessibleName("已保存区间因子")
        self.saved_condition_factor_combo.setToolTip("按已定义的 Factor 筛选所有对应区间")
        self.saved_condition_factor_combo.setEnabled(False)
        self.saved_condition_factor_combo.currentIndexChanged.connect(
            self._on_saved_condition_factor_changed
        )
        self.saved_condition_level_combo = _EpochSavedConditionComboBox(saved_condition_filter)
        self.saved_condition_level_combo.setObjectName("epochSavedLevelCombo")
        self.saved_condition_level_combo.setAccessibleName("已保存区间水平")
        self.saved_condition_level_combo.setToolTip("按所选 Factor 的 Level 筛选所有对应区间")
        self.saved_condition_level_combo.setEnabled(False)
        self.saved_condition_level_combo.currentIndexChanged.connect(
            self._on_saved_condition_level_changed
        )
        saved_condition_filter_layout.addWidget(self.saved_condition_factor_combo, 1)
        saved_condition_filter_layout.addWidget(self.saved_condition_level_combo, 1)
        card_layout.addWidget(saved_condition_filter)
        self.add_label_btn = QPushButton("开始标注当前区间")
        self.add_label_btn.setObjectName("epochAddButton")
        self.add_label_btn.setToolTip("选择条件并在视频中设置起点和终点")
        self.add_label_btn.clicked.connect(self.begin_add_label)
        card_layout.addWidget(self.add_label_btn)

        self.draft_form_widget = QWidget()
        self.draft_form_widget.setObjectName("epochDraftForm")
        form = QVBoxLayout(self.draft_form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        # Row 1 — frame interval.  These inputs are deliberately local to
        # the Label Epoch card; the player controls above remain untouched.
        frame_labels = QHBoxLayout()
        frame_labels.addWidget(QLabel("起始帧", objectName="epochMutedLabel"), 1)
        frame_labels.addWidget(QLabel("结束帧", objectName="epochMutedLabel"), 1)
        form.addLayout(frame_labels)
        frame_row = QHBoxLayout()
        self.draft_start_spin = _FrameStepperSpinBox()
        self.draft_start_spin.setObjectName("epochDraftStartFrame")
        self.draft_end_spin = _FrameStepperSpinBox()
        self.draft_end_spin.setObjectName("epochDraftEndFrame")
        self.draft_start_spin.setToolTip("起始帧。点击或聚焦此输入框后，标注期间点击时间轴将同步到起始帧")
        self.draft_end_spin.setToolTip("结束帧。标注期间点击时间轴会直接同步到此输入框；点击此输入框可切回结束帧同步")
        self.draft_start_spin.sync_target_requested.connect(
            self._on_draft_frame_spin_activated
        )
        self.draft_end_spin.sync_target_requested.connect(
            self._on_draft_frame_spin_activated
        )
        for spin in (self.draft_start_spin, self.draft_end_spin):
            spin.setRange(0, 0)
            frame_row.addWidget(spin, 1)
        self.end_frame_capture_button = QToolButton()
        self.end_frame_capture_button.setObjectName("epochEndFrameCaptureButton")
        self.end_frame_capture_button.setText("选择")
        self.end_frame_capture_button.setToolTip("点击后拖动时间轴或进度条选择结束帧")
        self.end_frame_capture_button.setFixedHeight(32)
        self.end_frame_capture_button.setMinimumWidth(58)
        self.end_frame_capture_button.clicked.connect(self._toggle_end_frame_capture)
        frame_row.addWidget(self.end_frame_capture_button, 0)
        self.draft_start_spin.valueChanged.connect(self._on_draft_frame_input_changed)
        self.draft_end_spin.valueChanged.connect(self._on_draft_frame_input_changed)
        form.addLayout(frame_row)

        # Row 2 — hidden text controls retained for the timeline's compact
        # condition preview. Saved assignments come from the V2 design above.
        factor_labels = QHBoxLayout()
        factor_labels.addWidget(QLabel("因子 (Factor)", objectName="epochMutedLabel"), 1)
        factor_labels.addWidget(QLabel("水平 (Level)", objectName="epochMutedLabel"), 1)
        form.addLayout(factor_labels)
        factor_row = QHBoxLayout()
        self.factor_combo = _EditableEpochComboBox()
        self.factor_combo.setObjectName("epochFactorCombo")
        self.factor_combo.setEditable(True)
        self.level_combo = _EditableEpochComboBox()
        self.level_combo.setObjectName("epochLevelCombo")
        self.level_combo.setEditable(True)
        # Keep the alias for local preview helpers; V2 section persistence
        # uses factor/level assignments from the structured design.
        self.label_combo = self.level_combo
        factor_row.addWidget(self.factor_combo, 1)
        factor_row.addWidget(self.level_combo, 1)
        self.factor_combo.currentTextChanged.connect(self._on_factor_changed)
        self.factor_combo.lineEdit().editingFinished.connect(self._on_factor_changed)
        self.factor_combo.delete_option_requested.connect(self._on_factor_option_deleted)
        self.level_combo.currentTextChanged.connect(self._on_draft_metadata_changed)
        self.level_combo.lineEdit().editingFinished.connect(self._on_draft_metadata_changed)
        self.level_combo.delete_option_requested.connect(self._on_level_option_deleted)
        form.addLayout(factor_row)
        # The visible saved-condition controls above are the V2 entry point.
        # These single-pair widgets remain hidden as in-memory display helpers.
        for legacy_layout in (factor_labels, factor_row):
            for index in range(legacy_layout.count()):
                widget = legacy_layout.itemAt(index).widget()
                if widget is not None:
                    widget.setVisible(False)

        # Row 3 — a compact calculated preview.
        self.draft_preview = QFrame()
        self.draft_preview.setObjectName("epochDraftPreview")
        preview_layout = QHBoxLayout(self.draft_preview)
        preview_layout.setContentsMargins(10, 8, 10, 8)
        self.preview_range_lbl = QLabel("—", objectName="epochPreviewRange")
        self.preview_mapping_lbl = QLabel("—", objectName="epochPreviewMapping")
        for label in (self.preview_range_lbl, self.preview_mapping_lbl):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_mapping_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        preview_layout.addWidget(self.preview_range_lbl, 1)
        preview_layout.addWidget(self.preview_mapping_lbl, 1)
        form.addWidget(self.draft_preview)

        # Row 4 — only the actions required to commit or abandon a draft.
        draft_actions = QHBoxLayout()
        self.cancel_draft_button = QPushButton("取消")
        self.cancel_draft_button.setObjectName("epochUtilityButton")
        self.cancel_draft_button.clicked.connect(self._cancel_draft)
        draft_actions.addWidget(self.cancel_draft_button)
        self.save_epoch_button = QPushButton("保存 Epoch")
        self.save_epoch_button.setObjectName("epochSaveButton")
        self.save_epoch_button.clicked.connect(self._on_save_clicked)
        draft_actions.addWidget(self.save_epoch_button)
        form.addLayout(draft_actions)
        self.draft_form_widget.setVisible(False)

        # Keep the card header and the recording-level confirmation action
        # fixed.  The draft form and saved interval list share one body scroll
        # region so opening a draft can never push the list/footer into the
        # same geometry on a compact window.
        annotation_body_scroll = _EpochNestedScrollArea()
        annotation_body_scroll.setObjectName("epochLabelLibraryScroll")
        annotation_body_scroll.setWidgetResizable(True)
        annotation_body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        annotation_body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        annotation_body_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        annotation_body_scroll.setMinimumHeight(0)
        self._epoch_annotation_body_size_policy = annotation_body_scroll.sizePolicy()
        annotation_body = QWidget()
        annotation_body.setObjectName("epochAnnotationBody")
        annotation_body.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        annotation_body_layout = QVBoxLayout(annotation_body)
        annotation_body_layout.setContentsMargins(0, 0, 0, 0)
        annotation_body_layout.setSpacing(8)
        annotation_body_layout.addWidget(self.draft_form_widget, 0)
        library_header = QLabel("本记录已标注区间", objectName="epochLibraryTitle")
        annotation_body_layout.addWidget(library_header, 0)
        cards_container = QWidget()
        cards_container.setObjectName("epochLabelCardsContainer")
        cards_container.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.page8_label_cards_layout = QVBoxLayout(cards_container)
        self.page8_label_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.page8_label_cards_layout.setSpacing(7)
        annotation_body_layout.addWidget(cards_container, 0)
        annotation_body_layout.addStretch(1)
        annotation_body_scroll.setWidget(annotation_body)
        self.epoch_annotation_body_scroll = annotation_body_scroll
        card_layout.addWidget(annotation_body_scroll, 1)
        self.save_recording_epochs_button = QPushButton("确认本记录完成")
        self.save_recording_epochs_button.setObjectName("epochConfirmRecordingButton")
        self.save_recording_epochs_button.setAccessibleName("确认本记录的 Epoch 区间")
        self.save_recording_epochs_button.setToolTip(
            "确认当前 recording 的 source 和 Epoch revision 已核对完成"
        )
        self.save_recording_epochs_button.clicked.connect(self._on_save_recording_epochs_clicked)
        self.statistics_export_button = QPushButton("进入统计导出")
        self.statistics_export_button.setObjectName("epochStatisticsExportButton")
        self.statistics_export_button.setAccessibleName("进入统计导出")
        self.statistics_export_button.setToolTip(
            "打开 Statistics 页面并刷新当前项目的 recording 来源状态"
        )
        self.statistics_export_button.clicked.connect(
            self.statistics_navigation_requested.emit
        )
        self.recording_actions_layout = QVBoxLayout()
        self.recording_actions_layout.setContentsMargins(0, 0, 0, 0)
        self.recording_actions_layout.setSpacing(6)
        self.recording_actions_layout.addWidget(self.save_recording_epochs_button)
        self.recording_actions_layout.addWidget(self.statistics_export_button)
        card_layout.addLayout(self.recording_actions_layout)
        # Let the functional annotation card absorb spare height. Its painted
        # bottom then meets the timeline card, while the outer inspector scroll
        # remains available when the cards genuinely exceed the workspace.
        layout.addWidget(card, 1)
        self._render_cards_from_revision()
        self._refresh_epoch_annotation_layout()
        return panel

    def _open_factor_level_manager(self) -> None:
        """Edit the project-wide structured factor/level design."""
        dialog = _EpochDesignDialog(self._design, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        project_id = str(getattr(self._source, "project_id", "") or self._label_option_project_id or "")
        if not project_id:
            self._set_save_state_text("请先选择项目")
            return
        self.save_design_requested.emit(
            SaveEpochDesignCommand(
                project_id=project_id,
                expected_design_revision_id=self._design.design_revision_id if self._design else None,
                factors=dialog.values(),
            )
        )
        self._set_save_state_text("正在保存实验设计…")

    # ------------------------------------------------------------------
    # Marker-driven segmentation (Epoch V2)
    # ------------------------------------------------------------------
    def bind_marker_controller(self, controller) -> None:
        """Bind the marker workflow to the real Epoch controller.

        Until this is called the entry button stays truthfully disabled; the
        dialog only ever acts through the controller, never through files.
        """

        self._marker_controller = controller
        self.marker_generate_button.setRunEnabled(True)
        self.marker_generate_button.setEnabled(True)
        controller.markers_loaded.connect(self._on_controller_markers)
        controller.marker_candidates_loaded.connect(self._on_controller_candidates)
        controller.marker_rules_loaded.connect(self._on_controller_rules)
        controller.segmentation_preview_loaded.connect(self._on_controller_preview)
        controller.segmentation_saved.connect(self._on_controller_segmentation_saved)
        controller.marker_error_occurred.connect(self._on_controller_marker_error)

    def _live_marker_dialog(self):
        dialog = getattr(self, "_marker_dialog", None)
        if dialog is None:
            return None
        try:
            if dialog.isVisible():
                return dialog
        except RuntimeError:
            self._marker_dialog = None
        return None

    def _open_marker_dialog(self) -> None:
        from hmet_analyzer.app.widgets.epoch_marker_dialog import EpochMarkerDialog

        controller = getattr(self, "_marker_controller", None)
        if controller is None:
            return
        existing = self._live_marker_dialog()
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        dialog = EpochMarkerDialog(
            self,
            controller=controller,
            design=self._design,
            current_frame_provider=lambda: int(self.seek_slider.value()),
            draft_active_provider=lambda: bool(getattr(self, "_draft_dirty", False)),
            generation_token=str(controller.generation),
            target_recording_ids=self.selected_recording_ids(),
        )
        self._marker_dialog = dialog
        dialog.show()
        # Initial loads: markers, source-dir candidates and the project's
        # reusable rules for the active design revision.
        controller.load_markers()
        controller.discover_marker_candidates()
        design_id = str(getattr(self._design, "design_revision_id", "") or "")
        if design_id:
            controller.load_marker_rules(design_id)

    def selected_recording_ids(self) -> tuple[str, ...]:
        """Return the current multi-recording selection for Epoch Marker Generation."""
        if (
            hasattr(self, "marker_generate_button")
            and isinstance(self.marker_generate_button, RecordingBatchRunButton)
        ):
            selected = self.marker_generate_button.selected_recording_ids()
            if selected:
                return tuple(selected)
        active_id = self._active_recording_id()
        if active_id:
            return (active_id,)
        return ()

    def set_selected_recording_ids(
        self,
        recording_ids: Sequence[str],
        *,
        emit_signal: bool = False,
    ) -> None:
        """Programmatically set the checked recording IDs for batch marker generation."""
        if (
            hasattr(self, "marker_generate_button")
            and isinstance(self.marker_generate_button, RecordingBatchRunButton)
        ):
            self.marker_generate_button.set_selected_recording_ids(
                recording_ids,
                emit_signal=emit_signal,
            )

    def _on_controller_markers(self, revision) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_markers(revision)
        availability = str(getattr(revision, "availability", "ABSENT"))
        count = int(getattr(revision, "row_count", 0) or 0)
        texts = {
            "ABSENT": "无标记",
            "EMPTY": "标记为空",
            "INVALID": "标记不可用",
        }
        status_text = texts.get(availability, f"{count} 个标记")
        self.marker_entry_status.setText(status_text)
        self.marker_entry_status.setVisible(bool(status_text.strip()))

    def _on_controller_candidates(self, candidates) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_candidates(candidates)

    def _on_controller_rules(self, rule_set) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_rules(rule_set)

    def _on_controller_preview(self, preview) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_preview(preview)

    def _on_controller_segmentation_saved(self, receipt) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_saved(receipt)

    def _on_controller_marker_error(self, error) -> None:
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.set_error(error)

    def set_gps_entry_available(self, available: bool, reason: str = "") -> None:
        """Gate the GPS Epoch entry on a usable V2 experiment design."""
        self._gps_entry_available = bool(available)
        self._gps_entry_unavailable_reason = reason or "需要先进行因子水平的定义才可以进入 GPS Epoch。\n请先在当前页面的右侧面板添加并保存因子与水平设计。"
        self.gps_entry_button.setEnabled(True)
        self.gps_entry_button.setToolTip(
            "进入 GPS Epoch 标注页"
            if self._gps_entry_available
            else (reason or "进入 GPS Epoch 标注页（需先定义因子与水平设计）")
        )

    def _show_gps_entry_guard_prompt(self, reason: str) -> None:
        """Display an informational dialog explaining that factor design is required."""
        import os
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return
        QMessageBox.information(
            self,
            "需要定义因子水平",
            reason,
        )

    def _on_gps_entry_clicked(self) -> None:
        """Handle GPS Epoch button click: enter if design exists, else prompt."""
        if getattr(self, "_gps_entry_available", False):
            self.gps_entry_requested.emit()
            return
        reason = getattr(
            self,
            "_gps_entry_unavailable_reason",
            "需要先进行因子水平的定义才可以进入 GPS Epoch。\n请先在当前页面的右侧面板添加并保存因子与水平设计。",
        )
        self._show_gps_entry_guard_prompt(reason)

    def set_experiment_design(self, design: EpochDesignView | None) -> None:
        """Render the backend-confirmed project design in the right card."""
        self._design = design
        dialog = self._live_marker_dialog()
        if dialog is not None:
            dialog.on_design_changed(design)
        self._factor_level_combos.clear()
        while self.factor_selector_layout.count():
            item = self.factor_selector_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        active_factors = tuple(
            factor
            for factor in (design.factors if design is not None else ())
            if factor.active
        )
        if design is None or not active_factors:
            self._require_explicit_condition_selection = False
            self.factor_selector_scroll.setVisible(False)
            self.condition_summary_label.setVisible(False)
            self._selected_assignments.clear()
            self._sync_saved_condition_filter_options()
            self._update_design_summary()
            self._update_save_enabled()
            return
        # The project design is edited in the card above.  The interval card
        # exposes one compact Factor/Level pair below; the former one-row-per-
        # factor editors remain populated off-screen only as compatibility
        # handles for edit/save code and are no longer rendered twice.
        self.factor_selector_scroll.setVisible(False)
        self.condition_summary_label.setVisible(True)
        active_factors_by_id = {factor.factor_id: factor for factor in active_factors}
        selected_factor_id = self._saved_condition_factor_id
        if selected_factor_id not in active_factors_by_id:
            selected_factor_id = "" if self._require_explicit_condition_selection else active_factors[0].factor_id
        selected_factor = active_factors_by_id.get(selected_factor_id)
        selected_level_id = self._selected_assignments.get(selected_factor_id, "")
        if selected_factor is not None:
            active_level_ids = tuple(
                level.level_id
                for level in sorted(
                    (item for item in selected_factor.levels if item.active),
                    key=lambda item: (item.order, item.level_id),
                )
            )
            if selected_level_id not in active_level_ids:
                selected_level_id = "" if self._require_explicit_condition_selection else (active_level_ids[0] if active_level_ids else "")
        normalized_assignments = (
            {selected_factor_id: selected_level_id}
            if selected_factor_id and selected_level_id
            else {}
        )
        self._saved_condition_factor_id = selected_factor_id
        self._saved_condition_level_id = selected_level_id
        for factor in sorted(active_factors, key=lambda item: (item.order, item.factor_id)):
            row = QWidget(self.factor_selector_container)
            row.setObjectName("epochFactorRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(7)
            name = QLabel(factor.display_name)
            name.setObjectName("epochFactorName")
            name.setToolTip(factor.display_name)
            name.setMinimumWidth(88)
            name.setWordWrap(True)
            combo = QComboBox(row)
            combo.setObjectName("epochLevelSelector")
            combo.setAccessibleName(f"{factor.display_name} 水平")
            combo.setToolTip(f"选择 {factor.display_name} 的水平")
            for level in sorted(factor.levels, key=lambda item: (item.order, item.level_id)):
                if level.active:
                    combo.addItem(level.display_name, level.level_id)
            active_levels = tuple(
                level.level_id
                for level in sorted(factor.levels, key=lambda item: (item.order, item.level_id))
                if level.active
            )
            selected = selected_level_id if factor.factor_id == selected_factor_id else ""
            if selected not in active_levels:
                selected = ""
            if selected:
                normalized_assignments[factor.factor_id] = selected
                index = combo.findData(selected)
                if index >= 0:
                    combo.setCurrentIndex(index)
            combo.currentIndexChanged.connect(lambda _index, fid=factor.factor_id: self._on_factor_selector_changed(fid))
            row_layout.addWidget(name, 1)
            row_layout.addWidget(combo, 2)
            self.factor_selector_layout.addWidget(row)
            self._factor_level_combos[factor.factor_id] = combo
        self._selected_assignments = normalized_assignments
        self.factor_selector_layout.addStretch(1)
        self._update_design_summary()
        self._sync_saved_condition_filter_options()
        self._update_save_enabled()

    def set_section_revision(self, revision) -> None:
        """Receive the V2 revision and keep the existing timeline projection."""
        self._section_revision = revision
        if revision is not None and getattr(revision, "design", None) is not None:
            self.set_experiment_design(revision.design)
        self._sync_saved_condition_filter_options()
        if hasattr(self, "export_sections_button"):
            self.export_sections_button.setVisible(revision is not None and str(getattr(revision, "status", "")) == "FINALIZED")
        self._render_cards_from_revision()
        self._update_save_enabled()

    def set_export_result(self, result) -> None:
        if result is None:
            return
        self._set_save_state_text(f"已导出：{getattr(result, 'export_dir', '')}")

    def _on_factor_selector_changed(self, factor_id: str) -> None:
        combo = self._factor_level_combos.get(factor_id)
        if combo is None:
            return
        value = str(combo.currentData() or "")
        self._saved_condition_factor_id = factor_id
        self._saved_condition_level_id = value
        self._selected_assignments = {factor_id: value} if value else {}
        self._sync_saved_condition_filter_options()
        self._sync_condition_summary()
        self._update_save_enabled()

    def _sync_condition_summary(self) -> None:
        if self._design is None:
            return
        factor = next(
            (
                item for item in self._design.factors
                if item.active and item.factor_id == self._saved_condition_factor_id
            ),
            None,
        )
        level = next(
            (
                item for item in (factor.levels if factor is not None else ())
                if item.active and item.level_id == self._saved_condition_level_id
            ),
            None,
        )
        if factor is None or level is None:
            text = "请选择一个因子和一个水平"
        else:
            text = f"{factor.display_name} {level.display_name}"
        self.condition_summary_label.setText("当前条件：" + text)

    def _update_design_summary(self) -> None:
        if self._design is not None and self._design.design_revision_id:
            active_factors = [factor for factor in self._design.factors if factor.active]
            lines = []
            condition_count = 0
            for factor in sorted(active_factors, key=lambda item: (item.order, item.factor_id)):
                levels = [level.display_name for level in factor.levels if level.active]
                condition_count += len(levels)
                lines.append(f"{factor.display_name}：{'、'.join(levels) if levels else '暂无水平'}")
            self.design_summary.setText("\n".join(lines) if lines else "尚未定义因子和水平")
            self.design_count_label.setText(
                f"{len(active_factors)} 个因子 · {condition_count} 个因子水平条件"
            )
            self._sync_condition_summary()
            return
        self.design_summary.setText("尚未定义因子和水平")
        self.design_count_label.setText("0 个可用条件")

    def _sync_condition_combo(self) -> None:
        current = str(self._draft_label_id or self.condition_combo.currentData() or "")
        self.condition_combo.blockSignals(True)
        self.condition_combo.clear()
        for label in self._labels:
            label_id = str(getattr(label, "label_id", "") or "")
            if not label_id:
                continue
            self.condition_combo.addItem(self._label_display_text(label_id), label_id)
        index = self.condition_combo.findData(current)
        if index < 0 and self.condition_combo.count():
            index = 0
        self.condition_combo.setCurrentIndex(index)
        self.condition_combo.setEnabled(self.condition_combo.count() > 0)
        self.condition_combo.blockSignals(False)
        if index >= 0:
            self._on_condition_combo_changed(index)

    def _select_condition_label(self, label_id: str | None) -> None:
        """Select a condition without allowing the compatibility editor to win."""
        value = str(label_id or "")
        index = self.condition_combo.findData(value) if value else -1
        if index < 0:
            return
        self.condition_combo.setCurrentIndex(index)
        self._draft_label_id = value

    def _on_condition_combo_changed(self, index: int) -> None:
        if index < 0:
            return
        label_id = str(self.condition_combo.itemData(index) or "")
        if not label_id:
            self._draft_label_id = None
            self._update_save_enabled()
            return
        # The visible condition selector is the authoritative identity for a
        # new span.  The hidden Factor/Level controls remain a compatibility
        # display only and must never replace this id.
        self._draft_label_id = label_id
        factor, level = self._declared_factor_level_for_label_id(label_id)
        if not factor or not level:
            factor, level = self._factor_level_for_label_id(label_id)
        if not factor or not level:
            return
        self._set_factor_level(factor, level)
        if self.draft_form_widget.isVisible() and not self._suppress_draft_dirty:
            self._mark_draft_dirty()
        self._update_draft_preview()
        self._update_save_enabled()

    def _render_cards_from_revision(self) -> None:
        while self.page8_label_cards_layout.count():
            item = self.page8_label_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        spans = self._visible_epoch_spans()
        if not spans:
            empty = QLabel("暂无已保存的条件区间")
            empty.setObjectName("epochEmptyState")
            empty.setWordWrap(True)
            self.page8_label_cards_layout.addWidget(empty)
        else:
            label_map = {label.label_id: label for label in self._labels}
            for span in sorted(spans, key=lambda value: (value.start_frame_idx, value.end_frame_idx)):
                label = label_map.get(span.label_id)
                name = self._label_display_text(span.label_id)
                color = label.color_hex if label else "#64748B"
                self.page8_label_cards_layout.addWidget(self._create_card_widget(name, color, span))
        self.page8_label_cards_layout.addStretch(1)

    def _create_card_widget(self, name: str, color: str, span: EpochSpanView) -> QFrame:
        card = QFrame()
        card.setObjectName("epochSpanCard")
        card.setProperty("labelColor", color)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(4)
        top = QHBoxLayout()
        color_dot = QLabel("●")
        color_dot.setObjectName("epochSpanColorDot")
        color_dot.setStyleSheet(f"color: {color};")
        color_dot.setAccessibleName("Epoch 区间颜色")
        top.addWidget(color_dot)
        title = QLabel(name)
        title.setObjectName("epochSpanTitle")
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(QLabel(f"{span.start_frame_idx:06d} – {span.end_frame_idx:06d}", objectName="epochMutedLabel"))
        layout.addLayout(top)
        duration = span.end_frame_idx - span.start_frame_idx + 1
        note = f"{duration} 帧"
        if span.note:
            note += f" · {span.note}"
        layout.addWidget(QLabel(note, objectName="epochMutedLabel"))
        buttons = QHBoxLayout()
        edit = QPushButton("编辑")
        edit.setObjectName("epochUtilityButton")
        edit.setProperty("epochAnnotationAction", True)
        is_v2_section = self._is_v2_section(span.epoch_id)
        edit.setProperty("epochSectionId", span.epoch_id)
        edit.setEnabled(is_v2_section)
        if not is_v2_section:
            edit.setToolTip("该区间不属于当前 V2 修订，无法编辑")
        edit.clicked.connect(lambda _checked=False, value=span: self._begin_edit_span(value))
        buttons.addWidget(edit)
        delete = QPushButton("删除")
        delete.setObjectName("epochDeleteButton")
        delete.setProperty("epochAnnotationAction", True)
        delete.setProperty("epochSectionId", span.epoch_id)
        delete.setEnabled(is_v2_section)
        if not is_v2_section:
            delete.setToolTip("该区间不属于当前 V2 修订，无法删除")
        delete.clicked.connect(
            lambda _checked=False, value=span, button=delete: self._request_delete_span(value, button)
        )
        buttons.addWidget(delete)
        layout.addLayout(buttons)
        return card

    def _request_delete_span(self, span: EpochSpanView, button: QPushButton) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能删除")
            return
        if self._pending_delete_section_id != span.epoch_id:
            self._pending_delete_section_id = span.epoch_id
            button.setText("确认删除")
            self._set_save_state_text("再次点击确认删除")
            return
        self._pending_delete_section_id = None
        if self._is_v2_section(span.epoch_id):
            self.delete_section_requested.emit(span.epoch_id)
        else:
            self._set_save_state_text("该区间不属于当前 V2 修订，无法删除")

    def _is_v2_section(self, section_id: str) -> bool:
        return bool(
            self._section_revision is not None
            and any(
                str(getattr(section, "section_id", "")) == str(section_id)
                for section in tuple(getattr(self._section_revision, "sections", ()) or ())
            )
        )

    def _begin_edit_span(self, span: EpochSpanView) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能编辑")
            return
        if not self._is_v2_section(span.epoch_id):
            self._set_save_state_text("该区间不属于当前 V2 修订，无法编辑")
            return
        self._draft_edited_section_id = span.epoch_id
        self._draft_label_id = str(span.label_id or "") or None
        self._draft_range_locked = True
        self.timeline.set_selected_epoch_id(span.epoch_id)
        factor, level = self._factor_level_for_label_id(span.label_id)
        legacy_composite = False
        if self._design is not None and self._section_revision is not None:
            section = next((item for item in self._section_revision.sections if item.section_id == span.epoch_id), None)
            if section is not None:
                condition = next((item for item in self._section_revision.conditions if item.condition_id == section.condition_id), None)
                if condition is not None:
                    assignments = tuple(condition.assignments)
                    legacy_composite = len(assignments) != 1
                    self._require_explicit_condition_selection = legacy_composite
                    if legacy_composite:
                        # The immutable legacy condition does not identify a
                        # surviving pair. Keep it intact until the user chooses
                        # one factor and level explicitly in this edit session.
                        self._selected_assignments = {}
                        self._saved_condition_factor_id = ""
                        self._saved_condition_level_id = ""
                        factor, level = "", ""
                    else:
                        assignment = assignments[0]
                        self._selected_assignments = {
                            str(assignment.factor_id): str(assignment.level_id)
                        }
                        self._saved_condition_factor_id = str(assignment.factor_id)
                        self._saved_condition_level_id = str(assignment.level_id)
                        factor, level = self._factor_level_names(
                            self._saved_condition_factor_id,
                            self._saved_condition_level_id,
                        )
                    for factor_id, combo in self._factor_level_combos.items():
                        combo.blockSignals(True)
                        index = combo.findData(self._selected_assignments.get(factor_id))
                        combo.setCurrentIndex(index)
                        combo.blockSignals(False)
                    self._sync_condition_summary()
                    self._sync_saved_condition_filter_options()
        self._draft_snapshot = (
            span.start_frame_idx,
            span.end_frame_idx,
            factor,
            level,
            span.epoch_id,
        )
        self._draft_assignment_snapshot = dict(self._selected_assignments) if self._design is not None else None
        self.draft_form_widget.setVisible(True)
        self._reset_draft_timeline_sync_target()
        self._suppress_draft_dirty = True
        self.set_draft_range(span.start_frame_idx, span.end_frame_idx)
        self._set_factor_level(factor, level)
        self._select_condition_label(self._draft_label_id)
        self._suppress_draft_dirty = False
        self._set_draft_dirty(False)
        if legacy_composite:
            self._set_save_state_text(
                "此历史区间包含多个因子水平，原修订已保留。请重新选择一个因子和一个水平后保存。"
            )
        self.timeline_scroll.follow_x(self.timeline.x_for_frame(span.start_frame_idx))
        self.seek_frame_requested.emit(span.start_frame_idx)
        self._refresh_epoch_annotation_layout()

    def _on_recording_selected(self, recording_id: str) -> None:
        current_id = str(self._source.recording_id) if self._source else ""
        if self._draft_dirty and current_id and str(recording_id) != current_id:
            self.recording_browser.set_current_recording(current_id)
            self.set_error(
                "当前 Epoch 草稿尚未保存，请先保存或放弃草稿后再切换记录。"
            )
            return
        self.recording_selected.emit(str(recording_id))

    def _on_event_run_changed(self, index: int) -> None:
        if index < 0:
            return
        value = self.event_run_combo.itemData(index)
        self.event_run_selected.emit(value if value else None)

    def _on_overlay_toggled(self, _checked: bool) -> None:
        settings = SyncPreviewSettingsView(
            external_camera_enabled=self._settings.external_camera_enabled,
            gaze_overlay_enabled=self.show_gaze_btn.isChecked(),
            gaze_trail_enabled=self.show_gaze_trail_btn.isChecked(),
            invalid_samples_enabled=self._settings.invalid_samples_enabled,
            event_overlay_enabled=self.show_event_btn.isChecked(),
            trail_duration_ms=self._settings.trail_duration_ms,
            selected_event_run_id=self._settings.selected_event_run_id,
        )
        self._settings = settings
        self.overlay_options_changed.emit(settings)
        self._apply_canvas_overlay_options()

    def _on_mapping_overlay_toggled(self, _checked: bool) -> None:
        self._apply_canvas_overlay_options()
        self.mapping_overlay_options_changed.emit(
            self.show_mask_btn.isChecked(), self.show_semantic_btn.isChecked()
        )

    def _on_epoch_overlay_toggled(self, _checked: bool) -> None:
        self._apply_canvas_overlay_options()

    def _apply_canvas_overlay_options(self) -> None:
        for key, button in (
            ("fixation", self.show_event_btn),
            ("mapping", self.show_mask_btn),
            ("semantic", self.show_semantic_btn),
            ("epoch", self.show_epoch_btn),
        ):
            action = getattr(self, "_overlay_actions", {}).get(key)
            if action is not None and action.isChecked() != button.isChecked():
                action.blockSignals(True)
                action.setChecked(button.isChecked())
                action.blockSignals(False)
        self.canvas.set_overlay_options(
            show_mapping_mask=self.show_mask_btn.isChecked(),
            show_aoi_labels=False,
            show_gaze=self.show_gaze_btn.isChecked(),
            show_events=self.show_event_btn.isChecked(),
            mask_opacity=0.45,
        )
        self.canvas.set_show_gaze_trail(self.show_gaze_trail_btn.isChecked())
        self.canvas.set_show_semantic_overlay(self.show_semantic_btn.isChecked())
        self.canvas.set_show_epoch_overlay(self.show_epoch_btn.isChecked())

    def _on_timeline_zoom_changed(self, value: int) -> None:
        self.timeline.set_zoom_value(int(value))
        self.timeline_content.sync_width()
        self._sync_timeline_visible_window()
        self.timeline_scroll.follow_x(
            self.timeline.x_for_frame(self.seek_slider.value())
        )

    def _sync_epoch_zoom_slider(self) -> None:
        """Reflect the closest slider preset without applying a second zoom."""
        slider = getattr(self, "timeline_zoom", None)
        timeline = getattr(self, "timeline", None)
        if slider is None or timeline is None:
            return
        viewport_us = max(1, int(timeline._viewport_us))
        if viewport_us >= 6_000_000:
            value = round(
                (12_000_000 - min(12_000_000, viewport_us)) / 240_000
            )
        else:
            value = 25 + round(
                (6_000_000 - max(1_000_000, viewport_us))
                / (5_000_000 / 75)
            )
        self._timeline_toolbar.set_zoom_value_silent(value)

    def _zoom_epoch_timeline(self, factor: float) -> None:
        if not self.timeline.zoom_viewport(float(factor)):
            return
        self._sync_epoch_zoom_slider()
        self.timeline_content.sync_width()
        playhead = self.timeline.playhead_us
        if playhead is not None:
            self.timeline_scroll.follow_x(self.timeline.x_for_timestamp(playhead))
        self._sync_timeline_visible_window()

    def _on_epoch_timeline_fit(self) -> None:
        if not self.timeline.fit_viewport():
            self._sync_timeline_visible_window()
            return
        self._sync_epoch_zoom_slider()
        self.timeline_content.sync_width()
        self.timeline_scroll.horizontalScrollBar().setValue(0)
        self._sync_timeline_visible_window()

    def _on_timeline_epoch_span_clicked(self, span_or_id: Any) -> None:
        epoch_id = getattr(span_or_id, "epoch_id", span_or_id)
        self.timeline.set_selected_epoch_id(str(epoch_id or "") or None)

    def _on_rate_changed(self, text: str) -> None:
        try:
            self.playback_rate_changed.emit(float(str(text).rstrip("x×")))
        except ValueError:
            return

    def _toggle_time_mode(self) -> None:
        self._time_mode = not self._time_mode
        self.time_frame_btn.blockSignals(True)
        self.time_frame_btn.setChecked(not self._time_mode)
        self.time_frame_btn.setText("时间" if self._time_mode else "帧数")
        self.time_frame_btn.blockSignals(False)
        self._refresh_progress_labels()

    def _refresh_progress_labels(
        self,
        frame_index: int | None = None,
        frame_time_us: int | None = None,
    ) -> None:
        available = bool(
            self._source is not None
            and self._source.video_available
            and self._total_frames > 0
        )
        if not available:
            cur_text = "时间不可用" if self._time_mode else "000000"
            dur_text = "时间不可用" if self._time_mode else "000000"
            if self.current_time_lbl.text() != cur_text:
                self.current_time_lbl.setText(cur_text)
            if self.duration_lbl.text() != dur_text:
                self.duration_lbl.setText(dur_text)
            return
        idx = max(
            0,
            int(self.seek_slider.value() if frame_index is None else frame_index),
        )
        if self._time_mode:
            t_us = self._current_frame_time_us if frame_time_us is None else frame_time_us
            if t_us is None and self._frame_timeline is not None:
                t_us = self._frame_timeline.time_for_frame(idx)
            if t_us is None and self._source is not None:
                fps = float(getattr(self._source, "fps", 0.0) or 0.0)
                safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
                t_us = round(idx / safe_fps * 1_000_000)
            cur_text = self._format_time_us(t_us)
            dur_us = (
                int(self._frame_timeline.duration_us)
                if self._frame_timeline is not None and self._frame_timeline.duration_us > 0
                else int(self._source.duration_us)
                if self._source is not None and self._source.duration_us > 0
                else None
            )
            dur_text = self._format_time_us(dur_us)
        else:
            cur_text = f"{idx:06d}"
            dur_text = f"{max(0, int(self._total_frames) - 1):06d}"
        if self.current_time_lbl.text() != cur_text:
            self.current_time_lbl.setText(cur_text)
        if self.duration_lbl.text() != dur_text:
            self.duration_lbl.setText(dur_text)

    def _set_in_to_current(self) -> None:
        self.start_spin.setValue(self.seek_slider.value())

    def _set_out_to_current(self) -> None:
        self.end_spin.setValue(self.seek_slider.value())

    def _on_range_spin_changed(self, _value: int = 0) -> None:
        start = min(self.start_spin.value(), self.end_spin.value())
        end = max(self.start_spin.value(), self.end_spin.value())
        self._start_frame, self._end_frame = start, end
        self._mark_draft_dirty()
        self.start_frame_badge.setText(f"起始帧 {start:06d}")
        self.end_frame_badge.setText(f"结束帧 {end:06d}")
        # The shared Review timeline is an inspector: Epoch's In/Out values
        # remain the source of truth for editing and saving label spans.
        if hasattr(self, "draft_start_spin"):
            self._sync_draft_frame_inputs()

    def _sync_end_frame_capture_button(self) -> None:
        button = getattr(self, "end_frame_capture_button", None)
        if button is None:
            return
        active = bool(self._end_frame_capture_active)
        button.setText("正在选" if active else "选择")
        button.setToolTip(
            "拖动时间轴或进度条选择结束帧；释放鼠标确认，按 Esc 取消"
            if active
            else "点击后拖动时间轴或进度条选择结束帧"
        )
        button.setProperty("captureActive", active)
        style = button.style()
        style.unpolish(button)
        style.polish(button)
        button.update()

    def _set_end_frame_candidate(
        self,
        frame_index: int,
        *,
        mark_dirty: bool = True,
    ) -> int:
        upper = max(0, self._total_frames - 1)
        start = max(0, min(self.draft_start_spin.value(), upper))
        if upper > start:
            frame = max(start + 1, min(int(frame_index), upper))
        else:
            frame = upper
        self._end_frame_capture_candidate = frame
        self.draft_end_spin.blockSignals(True)
        self.draft_end_spin.setValue(frame)
        self.draft_end_spin.blockSignals(False)
        self.timeline.set_end_frame_candidate(frame)
        if mark_dirty:
            self._on_draft_frame_input_changed()
        else:
            self._update_draft_preview()
            self._update_save_enabled()
        return frame

    def _toggle_end_frame_capture(self) -> None:
        if not self._draft_range_locked or self._source is None:
            return
        if self._end_frame_capture_active:
            self._commit_end_frame_capture(emit_seek=True)
            return
        self._end_frame_capture_active = True
        self._end_frame_capture_snapshot = self.draft_end_spin.value()
        self._set_end_frame_candidate(
            self.draft_end_spin.value(),
            mark_dirty=False,
        )
        self.timeline.set_end_frame_capture_active(True)
        self.timeline.set_end_frame_candidate(self._end_frame_capture_candidate)
        self._sync_end_frame_capture_button()
        self._update_save_enabled()

    def _commit_end_frame_capture(
        self,
        frame_index: int | None = None,
        *,
        emit_seek: bool = True,
    ) -> None:
        if not self._end_frame_capture_active:
            return
        target = (
            self._end_frame_capture_candidate
            if frame_index is None
            else int(frame_index)
        )
        frame = self._set_end_frame_candidate(
            target if target is not None else self.draft_end_spin.value()
        )
        self._end_frame_capture_active = False
        self._end_frame_capture_snapshot = None
        self.timeline.set_end_frame_capture_active(False)
        self.timeline.set_end_frame_candidate(frame)
        self.seek_slider.blockSignals(True)
        self.seek_slider.setValue(frame)
        self.seek_slider.blockSignals(False)
        self.current_frame_lbl.setText(f"当前帧 {frame:06d}")
        self._current_frame_time_us = None
        self._refresh_progress_labels(frame_index=frame)
        self.timeline.set_playhead(frame)
        self.timeline_scroll.follow_x(self.timeline.x_for_frame(frame))
        self._sync_end_frame_capture_button()
        self._update_save_enabled()
        if emit_seek:
            self.seek_frame_requested.emit(frame)

    def _cancel_end_frame_capture(self, *, restore: bool = True) -> None:
        if (
            not self._end_frame_capture_active
            and self._end_frame_capture_snapshot is None
        ):
            return
        snapshot = self._end_frame_capture_snapshot
        self._end_frame_capture_active = False
        self._end_frame_capture_snapshot = None
        self.timeline.set_end_frame_capture_active(False)
        if restore and snapshot is not None:
            self._set_end_frame_candidate(snapshot, mark_dirty=False)
        else:
            self._end_frame_capture_candidate = None
            self.timeline.set_end_frame_candidate(None)
        self._sync_end_frame_capture_button()
        self._update_save_enabled()

    def _on_end_frame_candidate_changed(self, frame_index: int) -> None:
        if self._end_frame_capture_active:
            self._set_end_frame_candidate(int(frame_index))

    def _on_end_frame_capture_committed(self, frame_index: int) -> None:
        self._commit_end_frame_capture(int(frame_index), emit_seek=True)

    def _on_slider_moved(self, value: int) -> None:
        idx = max(0, int(value))
        self.current_frame_lbl.setText(f"当前帧 {idx:06d}")
        self._refresh_progress_labels(frame_index=idx)
        if self._end_frame_capture_active:
            self._set_end_frame_candidate(idx)

    def _on_seek_slider_pressed(self) -> None:
        self._resume_after_slider_seek = self._playback_state == PlaybackState.PLAYING

    def _on_seek_slider_released(self) -> None:
        if self._end_frame_capture_active:
            self._commit_end_frame_capture(
                int(self.seek_slider.value()),
                emit_seek=True,
            )
            self._resume_after_slider_seek = False
            return
        frame = int(self.seek_slider.value())
        self.current_frame_lbl.setText(f"当前帧 {frame:06d}")
        self._refresh_progress_labels(frame_index=frame)
        if self._resume_after_slider_seek:
            self.seek_and_play_requested.emit(frame)
        else:
            self.seek_frame_requested.emit(frame)
        self._resume_after_slider_seek = False

    def _on_draft_frame_spin_activated(self, spin: Any) -> None:
        """Retarget the draft timeline-click sync to the frame input the user touched."""
        if spin is self.draft_start_spin:
            self._set_draft_timeline_sync_target("start")
        elif spin is self.draft_end_spin:
            self._set_draft_timeline_sync_target("end")

    def _set_draft_timeline_sync_target(self, target: str) -> None:
        normalized = "start" if str(target) == "start" else "end"
        if normalized == self._draft_timeline_sync_target:
            return
        self._draft_timeline_sync_target = normalized
        if self.draft_form_widget.isVisible():
            self._set_save_state_text(
                "时间轴点击将同步到：起始帧"
                if normalized == "start"
                else "时间轴点击将同步到：结束帧"
            )

    def _reset_draft_timeline_sync_target(self) -> None:
        """Restore the default end-frame sync target for the next draft."""
        self._draft_timeline_sync_target = "end"

    def _on_timeline_seek(self, frame_idx: int) -> None:
        """Synchronize a timeline click with the asynchronous video seek.

        The timeline owns its drawing cursor, while the controller owns the
        decoded video frame.  Update the page controls immediately so a click
        cannot leave the slider/time labels on the old frame while the exact
        frame is being decoded.  Preserve the current play intent when the
        user clicks during playback.
        """
        frame = max(0, int(frame_idx))
        if self._total_frames > 0:
            frame = min(frame, self._total_frames - 1)
        self.seek_slider.blockSignals(True)
        self.seek_slider.setValue(frame)
        self.seek_slider.blockSignals(False)
        self.current_frame_lbl.setText(f"当前帧 {frame:06d}")
        # The controller replaces this display-only estimate with the source
        # PTS when the decoded presentation arrives.
        self._current_frame_time_us = None
        self._refresh_progress_labels(frame_index=frame)
        self.timeline.set_playhead(frame)
        self.timeline_scroll.follow_x(self.timeline.x_for_frame(frame))
        if self._playback_state == PlaybackState.PLAYING:
            self.seek_and_play_requested.emit(frame)
        else:
            self.seek_frame_requested.emit(frame)
        self._sync_draft_timeline_target_frame(frame)

    def _sync_draft_timeline_target_frame(self, frame: int) -> None:
        """Write a timeline click into the active draft's sync target input.

        Only a visible draft participates, and the explicit end-frame capture
        mode keeps priority over this passive sync.  A plain ``setValue`` keeps
        the dirty/preview/save refresh chain intact; the spin box clamps the
        frame into its existing range and invalid orderings stay guarded by
        the existing save validation.
        """
        if not self.draft_form_widget.isVisible():
            return
        if self._end_frame_capture_active:
            return
        target_spin = (
            self.draft_start_spin
            if self._draft_timeline_sync_target == "start"
            else self.draft_end_spin
        )
        target_spin.setValue(frame)

    def _on_save_recording_epochs_clicked(self) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能保存")
            return
        if self._draft_range_locked or self.draft_form_widget.isVisible():
            self._set_save_state_text("请先保存或取消当前 Label Epoch 草稿")
            return
        if self._design is not None:
            if self._section_revision is None:
                self._set_save_state_text("请先保存至少一个条件区间")
                return
            if str(getattr(self._section_revision, "status", "")) == "FINALIZED":
                self.reopen_sections_requested.emit()
                return
            self._recording_confirmation_pending = True
            self.finalize_sections_requested.emit()
            return
        self._set_save_state_text("请先保存 V2 条件区间，再确认本记录完成")

    def _on_play_button_clicked(self, checked: bool) -> None:
        self._toggle_play(bool(checked))

    def _toggle_play(self, checked: bool | None = None) -> None:
        """Translate one user intent into exactly one playback request.

        ``clicked`` changes the check mark before the controller's queued
        state signal arrives.  Reading that intent here prevents an immediate
        second click from being interpreted as another play request.
        """
        if checked is None:
            checked = not (
                self._playback_state == PlaybackState.PLAYING
                or self._playback_request_pending == "play"
            )
        if checked:
            if self._playback_state in {
                PlaybackState.EMPTY,
                PlaybackState.ERROR,
                PlaybackState.LOADING,
                PlaybackState.SEEKING,
            }:
                self._sync_play_button_state()
                return
            self._playback_request_pending = "play"
            self.play_requested.emit()
            return
        if (
            self._playback_state == PlaybackState.PLAYING
            or self._playback_request_pending == "play"
        ):
            self._playback_request_pending = "pause"
            self.pause_requested.emit()
            return
        self._playback_request_pending = None
        self._sync_play_button_state()

    def _on_save_clicked(self) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能保存")
            return
        if self._source is None or self._total_frames <= 0:
            self._set_save_state_text("请先加载可用视频")
            return
        start = self.draft_start_spin.value()
        end = self.draft_end_spin.value()
        if self._design is not None and self._design.design_revision_id:
            if start > end:
                self._set_save_state_text("起始帧不能晚于结束帧")
                return
            factor_id = str(self._saved_condition_factor_id or "")
            level_id = str(self._saved_condition_level_id or "")
            factor = next(
                (item for item in self._design.factors if item.active and item.factor_id == factor_id),
                None,
            )
            level = next(
                (
                    item for item in (factor.levels if factor is not None else ())
                    if item.active and item.level_id == level_id
                ),
                None,
            )
            if factor is None or level is None:
                self._set_save_state_text("请选择一个有效的因子和对应水平")
                return
            assignments = (EpochFactorAssignmentView(factor_id, level_id),)
            project_id = str(getattr(self._source, "project_id", "") or self._label_option_project_id or "")
            if not project_id:
                self._set_save_state_text("请先选择项目")
                return
            start_time_us, end_time_exclusive_us, time_quality = self._epoch_time_bounds(start, end)
            self.save_section_requested.emit(
                SaveEpochSectionCommand(
                    project_id=project_id,
                    recording_id=str(getattr(self._source, "recording_id", "") or ""),
                    based_on_revision_id=getattr(self._section_revision, "epoch_revision_id", None),
                    design_revision_id=self._design.design_revision_id,
                    assignments=assignments,
                    start_frame_idx=start,
                    end_frame_idx=end,
                    start_time_us=start_time_us,
                    end_time_exclusive_us=end_time_exclusive_us,
                    time_quality=time_quality,
                    frame_rate=float(getattr(self._source, "fps", 0.0) or 0.0) if self._source is not None else None,
                    video_sha256=str(getattr(self._source, "video_sha256", "") or ""),
                    total_frames=self._total_frames,
                    edited_section_id=self._draft_edited_section_id,
                    note=None,
                    analysis_source_id=str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene"),
                    analysis_source_kind=("synced_external" if str(getattr(self._source, "analysis_source_id", "original_scene") or "original_scene") != "original_scene" else "original_scene"),
                    event_projection_id=getattr(self._source, "event_projection_id", None),
                )
            )
            self._set_save_state_text("正在保存条件区间…")
            return
        self._set_save_state_text("请先在 Factor / Level 设计中保存 V2 实验设计")

    def _epoch_time_bounds(self, start: int, end: int) -> tuple[int | None, int | None, str]:
        """Resolve frame identity boundaries through the loaded media timeline."""
        if self._frame_timeline is not None:
            start_time = self._frame_timeline.time_for_frame(start)
            end_time = self._frame_timeline.time_for_frame(end)
            if start_time is not None and end_time is not None and end < len(self._frame_timeline.frame_durations_us):
                end_exclusive = end_time + self._frame_timeline.frame_durations_us[end]
                quality = (
                    "indexed"
                    if self._frame_timeline.source == "ffprobe_best_effort_pts"
                    else "cfr_derived"
                )
                return int(start_time), int(end_exclusive), quality
        fps = float(getattr(self._source, "fps", 0.0) or 0.0) if self._source is not None else 0.0
        if not 0.1 <= fps <= 480.0:
            if self._source is not None and self._source.duration_us > 0 and self._total_frames > 0:
                fps = self._total_frames * 1_000_000.0 / self._source.duration_us
            else:
                return None, None, "time_unresolved"
        if fps <= 0:
            return None, None, "time_unresolved"
        return int(round(start * 1_000_000 / fps)), int(round((end + 1) * 1_000_000 / fps)), "cfr_derived"

    def set_frame_timeline(self, timeline: VideoFrameTimeline | None) -> None:
        self._frame_timeline = timeline if isinstance(timeline, VideoFrameTimeline) else None
        if self._current_frame_time_us is not None and self._frame_timeline is not None:
            self._current_frame_time_us = self._frame_timeline.time_for_frame(
                self.seek_slider.value()
            )
        self._refresh_progress_labels(
            frame_index=self.seek_slider.value(),
            frame_time_us=self._current_frame_time_us,
        )
        self._update_draft_preview()

    def begin_add_label(self) -> None:
        if not self._annotation_context_ready:
            self._set_save_state_text("标注信息尚未就绪，暂时不能添加")
            return
        if self._design is None or not any(factor.active for factor in self._design.factors):
            self._set_save_state_text("请先在 Factor / Level 设计中保存 V2 实验设计")
            return
        if (
            self._design is not None
            and self._section_revision is not None
            and str(getattr(self._section_revision, "status", "")) == "FINALIZED"
        ):
            self._set_save_state_text("本记录已确认，请先点击“重新标记记录”")
            return
        self._cancel_end_frame_capture(restore=False)
        self._draft_edited_section_id = None
        if self._design is not None:
            # Keep the last complete project condition as the default, but do
            # not invent values for factors the user has not selected.
            self._sync_condition_summary()
        self._draft_label_id = str(self.condition_combo.currentData() or "") or None
        self._pending_delete_section_id = None
        self._draft_range_locked = True
        self._reset_draft_timeline_sync_target()
        self.timeline.set_selected_epoch_id(None)
        self.draft_form_widget.setVisible(True)
        self._draft_snapshot = (
            self.start_spin.value(),
            self.end_spin.value(),
            self.factor_combo.currentText(),
            self.level_combo.currentText(),
            None,
        )
        self._draft_assignment_snapshot = dict(self._selected_assignments) if self._design is not None else None
        self._suppress_draft_dirty = True
        if self._draft_label_id:
            factor, level = self._factor_level_for_label_id(self._draft_label_id)
            if (
                factor
                and factor not in self._hidden_factor_options
                and (factor, level) not in self._hidden_level_options
            ):
                self._set_factor_level(factor, level)
            else:
                # A locally hidden projected condition may still be selected.
                # Move to the first visible condition only in this recovery
                # case; an ordinary visible selection is left unchanged.
                for label in self._labels:
                    candidate_factor, candidate_level = self._factor_level(label)
                    candidate_id = str(getattr(label, "label_id", "") or "")
                    if (
                        candidate_id
                        and candidate_factor
                        and candidate_factor not in self._hidden_factor_options
                        and (candidate_factor, candidate_level) not in self._hidden_level_options
                    ):
                        self._draft_label_id = candidate_id
                        self._select_condition_label(candidate_id)
                        self._set_factor_level(candidate_factor, candidate_level)
                        break
        current = self.seek_slider.value()
        next_frame = min(max(0, self._total_frames - 1), current + 1)
        for spin, value in ((self.draft_start_spin, current), (self.draft_end_spin, next_frame)):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)
        self._update_draft_preview()
        self._suppress_draft_dirty = False
        self._set_draft_dirty(False)
        self._sync_end_frame_capture_button()
        self._update_save_enabled()
        self._refresh_epoch_annotation_layout()

    def _cancel_draft(self) -> None:
        self._cancel_end_frame_capture(restore=False)
        snapshot = self._draft_snapshot
        self._draft_range_locked = False
        self._suppress_draft_dirty = True
        if snapshot is not None:
            self.set_draft_range(snapshot[0], snapshot[1])
            self._set_factor_level(snapshot[2], snapshot[3])
        if self._design is not None and self._draft_assignment_snapshot is not None:
            self._selected_assignments = dict(self._draft_assignment_snapshot)
            for factor_id, combo in self._factor_level_combos.items():
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(self._selected_assignments.get(factor_id)))
                combo.blockSignals(False)
            self._sync_condition_summary()
            self._sync_saved_condition_filter_options()
        self._suppress_draft_dirty = False
        self._draft_snapshot = None
        self._draft_assignment_snapshot = None
        self._draft_edited_section_id = None
        self._draft_label_id = str(self.condition_combo.currentData() or "") or None
        self._require_explicit_condition_selection = False
        self._sync_saved_condition_filter_options()
        self._set_draft_dirty(False)
        self.timeline.set_selected_epoch_id(None)
        self.draft_form_widget.setVisible(False)
        self._reset_draft_timeline_sync_target()
        self._update_save_enabled()
        self._refresh_epoch_annotation_layout()

    def _mark_draft_dirty(self, *_args) -> None:
        if not self._suppress_draft_dirty and self.draft_form_widget.isVisible():
            self._set_draft_dirty(True)

    def _set_draft_dirty(self, dirty: bool) -> None:
        dirty = bool(dirty)
        if self._draft_dirty == dirty:
            return
        self._draft_dirty = dirty
        self.draft_state_changed.emit(dirty)

    @staticmethod
    def _factor_level(label: EpochLabelView) -> tuple[str, str]:
        """Read compact display names from a V2 timeline projection."""
        try:
            metadata = json.loads(label.description or "")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        factor = str(metadata.get("factor", "") or "").strip()
        level = str(metadata.get("level", "") or "").strip()
        if factor and level:
            return factor, level
        if " → " in label.name:
            left, right = label.name.split(" → ", 1)
            return left.strip(), right.strip()
        # Some projected condition names have no separator. Preserve them as
        # display-only text; saved assignments still use stable V2 factor and
        # level ids from the design/section models.
        display = str(label.name or "").strip()
        return display, display

    @staticmethod
    def _declared_factor_level(label: EpochLabelView) -> tuple[str, str]:
        """Return an explicit Factor/Level display pair from a V2 projection."""
        try:
            metadata = json.loads(label.description or "")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        factor = str(metadata.get("factor", "") or "").strip()
        level = str(metadata.get("level", "") or "").strip()
        if factor and level:
            return factor, level
        name = str(label.name or "").strip()
        if " → " in name:
            left, right = name.split(" → ", 1)
            left, right = left.strip(), right.strip()
            if left and right:
                return left, right
        return "", ""

    def _factor_level_for_label_id(self, label_id: str) -> tuple[str, str]:
        label = next((value for value in self._labels if value.label_id == label_id), None)
        return self._factor_level(label) if label is not None else ("", "")

    def _factor_level_names(self, factor_id: str, level_id: str) -> tuple[str, str]:
        factor = next(
            (
                item for item in getattr(self._design, "factors", ())
                if item.factor_id == factor_id
            ),
            None,
        )
        level = next(
            (
                item for item in getattr(factor, "levels", ())
                if item.level_id == level_id
            ),
            None,
        )
        return (
            str(getattr(factor, "display_name", "") or ""),
            str(getattr(level, "display_name", "") or ""),
        )

    def _declared_factor_level_for_label_id(self, label_id: str) -> tuple[str, str]:
        label = next((value for value in self._labels if value.label_id == label_id), None)
        return self._declared_factor_level(label) if label is not None else ("", "")

    def _label_display_text(self, label_id: str) -> str:
        if self._section_revision is not None:
            condition = next(
                (
                    item
                    for item in getattr(self._section_revision, "conditions", ())
                    if str(getattr(item, "condition_id", "")) == str(label_id or "")
                ),
                None,
            )
            if condition is not None:
                assignments = tuple(getattr(condition, "assignments", ()) or ())
                if len(assignments) == 1:
                    factor_name, level_name = self._factor_level_names(
                        str(getattr(assignments[0], "factor_id", "") or ""),
                        str(getattr(assignments[0], "level_id", "") or ""),
                    )
                    if factor_name and level_name:
                        return f"{factor_name} {level_name}"
                    return str(getattr(condition, "display_name", "") or label_id)
                old_name = str(getattr(condition, "display_name", "") or "旧条件")
                return f"需重选 · {old_name}"
        factor, level = self._factor_level_for_label_id(label_id)
        return f"{factor}({level})" if factor and level else label_id

    def _populate_factor_combo(self, selected: str | None = None) -> None:
        current = selected if selected is not None else self.factor_combo.currentText().strip()
        # ``QComboBox`` is editable, so ``setCurrentText`` can display a
        # value even when it is no longer present in the model.  Clear a
        # locally deleted factor before repopulating; otherwise an async
        # labels refresh can make the hidden option look available again.
        if current in self._hidden_factor_options:
            current = ""
        factors = tuple(dict.fromkeys(
            factor
            for label in self._labels
            if bool(getattr(label, "active", True))
            for factor, _level in (self._factor_level(label),)
            if factor and factor not in self._hidden_factor_options
        ))
        self.factor_combo.blockSignals(True)
        self.factor_combo.clear()
        self.factor_combo.addItems(factors)
        self.factor_combo.setCurrentText(current)
        self.factor_combo.lineEdit().setCursorPosition(0)
        self.factor_combo.blockSignals(False)

    def _populate_level_combo(self, factor: str, selected: str | None = None) -> None:
        current = selected if selected is not None else self.level_combo.currentText().strip()
        if (factor, current) in self._hidden_level_options:
            current = ""
        levels = tuple(dict.fromkeys(
            level
            for label in self._labels
            if bool(getattr(label, "active", True))
            for candidate_factor, level in (self._factor_level(label),)
            if candidate_factor == factor
            and level
            and (candidate_factor, level) not in self._hidden_level_options
        ))
        self.level_combo.blockSignals(True)
        self.level_combo.clear()
        self.level_combo.addItems(levels)
        self.level_combo.setCurrentText(current)
        self.level_combo.lineEdit().setCursorPosition(0)
        self.level_combo.blockSignals(False)

    def _set_factor_level(self, factor: str, level: str) -> None:
        self._populate_factor_combo(factor)
        self._populate_level_combo(factor, level)
        self._update_draft_preview()

    def _on_factor_changed(self, *_args) -> None:
        self._populate_level_combo(self.factor_combo.currentText().strip())
        self._on_draft_metadata_changed()

    def _on_factor_option_deleted(self, factor: str) -> None:
        """Hide a Factor from this selector without deleting saved labels."""
        factor = str(factor or "").strip()
        if not factor:
            return
        self._hidden_factor_options.add(factor)
        self._hidden_level_options.update(
            (candidate_factor, level)
            for candidate_factor, level in (self._factor_level(label) for label in self._labels)
            if candidate_factor == factor and level
        )
        current_factor = self.factor_combo.currentText().strip()
        current_level = self.level_combo.currentText().strip()
        if current_factor == factor:
            current_factor = ""
            current_level = ""
        self._populate_factor_combo(current_factor)
        self._populate_level_combo(current_factor, current_level)
        self._on_draft_metadata_changed()

    def _on_level_option_deleted(self, level: str) -> None:
        """Hide a Level for the active Factor without changing label data."""
        factor = self.factor_combo.currentText().strip()
        level = str(level or "").strip()
        if not factor or not level:
            return
        self._hidden_level_options.add((factor, level))
        current_level = self.level_combo.currentText().strip()
        self._populate_level_combo(factor, "" if current_level == level else current_level)
        self._on_draft_metadata_changed()

    def _on_draft_metadata_changed(self, *_args) -> None:
        self._mark_draft_dirty()
        self._update_draft_preview()
        self._update_save_enabled()

    def _on_draft_frame_input_changed(self, *_args) -> None:
        if self._suppress_draft_dirty:
            return
        self._mark_draft_dirty()
        self._update_draft_preview()
        self._update_save_enabled()

    def _sync_draft_frame_inputs(self, *, force: bool = False) -> None:
        if self._draft_range_locked and not force:
            # The draft owns its In/Out values after Add Label/Edit is opened.
            # Moving the player or changing the separate inspection range must
            # never silently rewrite the saved draft's start frame.
            self._update_draft_preview()
            self._update_save_enabled()
            return
        for draft_spin, source_spin in (
            (self.draft_start_spin, self.start_spin),
            (self.draft_end_spin, self.end_spin),
        ):
            draft_spin.blockSignals(True)
            draft_spin.setRange(source_spin.minimum(), source_spin.maximum())
            draft_spin.setValue(source_spin.value())
            draft_spin.blockSignals(False)
        self._update_draft_preview()
        self._update_save_enabled()

    def _update_draft_preview(self) -> None:
        start = self.draft_start_spin.value()
        end = self.draft_end_spin.value()
        if self._frame_timeline is not None:
            start_us = self._frame_timeline.time_for_frame(start)
            end_us = self._frame_timeline.time_for_frame(end)
            duration = (
                max(0, (end_us or 0) + self._frame_timeline.frame_durations_us[end] - (start_us or 0)) / 1_000_000
                if end < len(self._frame_timeline.frame_durations_us)
                else 0.0
            )
        else:
            fps = float(getattr(self._source, "fps", 0.0) or 0.0)
            safe_fps = fps if 0.1 <= fps <= 480.0 else 30.0
            duration = (end - start) / safe_fps if end >= start else 0.0
        self.preview_range_lbl.setText(f"{start} – {end}\n时长: {duration:.3f} s")
        factor, level = self._factor_level_names(
            self._saved_condition_factor_id,
            self._saved_condition_level_id,
        )
        factor = factor or "Factor"
        level = level or "Level"
        self.preview_mapping_lbl.setText(f"{factor} → {level}")

    def _epoch_span_selection_text(self, span: EpochSpanView) -> str:
        # A condition can own more than one V2 section; summarize the
        # projected condition without treating an interval as its identity.
        return self._label_display_text(span.label_id)

    def _saved_factor_entries(self) -> tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...]:
        """Return active ``(factor_id, display_name, levels)`` from V2 design."""
        if self._design is None:
            return ()
        entries = []
        for factor in sorted(
            (item for item in self._design.factors if item.active),
            key=lambda item: (item.order, item.factor_id),
        ):
            levels = tuple(
                (str(level.level_id), str(level.display_name))
                for level in sorted(
                    (item for item in factor.levels if item.active),
                    key=lambda item: (item.order, item.level_id),
                )
            )
            entries.append((str(factor.factor_id), str(factor.display_name), levels))
        return tuple(entries)

    def _sync_saved_condition_filter_options(self) -> None:
        """Refresh the single visible Factor/Level condition editor."""

        if not hasattr(self, "saved_condition_factor_combo"):
            return
        # This row is sourced only from the active project V2 design. Timeline
        # projections cannot invent factor or level options.
        entries = self._saved_factor_entries()
        entry_map = {factor_id: (display, levels) for factor_id, display, levels in entries}
        selected_factor = self._saved_condition_factor_id
        if selected_factor not in entry_map:
            selected_factor = "" if self._require_explicit_condition_selection else (entries[0][0] if entries else "")

        level_entries = entry_map.get(selected_factor, ("", ()))[1]
        selected_level = self._selected_assignments.get(selected_factor, "")
        if not selected_level and not self._require_explicit_condition_selection:
            selected_level = self._saved_condition_level_id
        level_ids = {level_id for level_id, _display in level_entries}
        if selected_level not in level_ids:
            selected_level = "" if self._require_explicit_condition_selection else (level_entries[0][0] if level_entries else "")

        factor_combo = self.saved_condition_factor_combo
        level_combo = self.saved_condition_level_combo
        factor_combo.blockSignals(True)
        level_combo.blockSignals(True)
        factor_combo.clear()
        for factor_id, display, _levels in entries:
            factor_combo.addItem(display, factor_id)
        factor_index = factor_combo.findData(selected_factor)
        factor_combo.setCurrentIndex(factor_index if factor_index >= 0 else -1)

        level_combo.clear()
        for level_id, display in level_entries:
            level_combo.addItem(display, level_id)
        level_index = level_combo.findData(selected_level)
        level_combo.setCurrentIndex(level_index if level_index >= 0 else -1)
        factor_combo.setEnabled(bool(entries))
        level_combo.setEnabled(bool(selected_factor and level_entries))
        factor_combo.blockSignals(False)
        level_combo.blockSignals(False)

        self._saved_condition_factor_id = selected_factor
        self._saved_condition_level_id = selected_level
        if selected_factor and selected_level:
            self._selected_assignments = {selected_factor: selected_level}
        elif self._require_explicit_condition_selection:
            self._selected_assignments = {}

    def _reset_saved_condition_filter(self) -> None:
        self._saved_condition_factor_id = ""
        self._saved_condition_level_id = ""
        if not hasattr(self, "saved_condition_factor_combo"):
            return
        self.saved_condition_factor_combo.blockSignals(True)
        self.saved_condition_level_combo.blockSignals(True)
        self.saved_condition_factor_combo.setCurrentIndex(-1)
        self.saved_condition_level_combo.setCurrentIndex(-1)
        self.saved_condition_level_combo.setEnabled(False)
        self.saved_condition_factor_combo.blockSignals(False)
        self.saved_condition_level_combo.blockSignals(False)

    def _on_saved_condition_factor_changed(self, index: int) -> None:
        del index
        selected_factor = str(self.saved_condition_factor_combo.currentData() or "")
        if selected_factor != self._saved_condition_factor_id:
            self._saved_condition_level_id = ""
            self._selected_assignments = {}
        self._saved_condition_factor_id = selected_factor
        self._sync_saved_condition_filter_options()
        self._sync_condition_summary()
        self._update_draft_preview()
        self._mark_draft_dirty()
        self._update_save_enabled()

    def _on_saved_condition_level_changed(self, index: int) -> None:
        del index
        self._saved_condition_level_id = str(
            self.saved_condition_level_combo.currentData() or ""
        )
        if self._saved_condition_factor_id and self._saved_condition_level_id:
            self._selected_assignments = {
                self._saved_condition_factor_id: self._saved_condition_level_id
            }
            combo = self._factor_level_combos.get(self._saved_condition_factor_id)
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(self._saved_condition_level_id))
                combo.blockSignals(False)
        self._sync_condition_summary()
        self._update_draft_preview()
        self._mark_draft_dirty()
        self._update_save_enabled()

    def _visible_epoch_spans(self) -> tuple[EpochSpanView, ...]:
        spans = tuple(self._revision.spans) if self._revision else ()
        if not self._epoch_selection_initialized:
            return spans
        selected = set(self._selected_projected_section_ids)
        return tuple(span for span in spans if span.epoch_id in selected)

    def _set_epoch_selection_options(self, spans: Sequence[EpochSpanView]) -> None:
        # Keep projected sections in temporal order. Revision storage may be
        # condition-id ordered, which is not the timeline's display order.
        spans = tuple(
            sorted(
                spans or (),
                key=lambda span: (
                    int(getattr(span, "start_frame_idx", 0) or 0),
                    int(getattr(span, "end_frame_idx", 0) or 0),
                    str(getattr(span, "epoch_id", "") or ""),
                ),
            )
        )
        section_ids = tuple(str(span.epoch_id) for span in spans if str(span.epoch_id))
        previous_ids = self._last_projected_section_ids
        previous_selected = set(self._selected_projected_section_ids)
        was_all_selected = bool(previous_ids) and previous_selected == set(previous_ids)
        # On first load an empty revision initializes the selector with no
        # options. When its first V2 section is saved, treat that empty state
        # as "nothing was selectable yet" and select the newly arrived rows.
        # Once options exist, an intentional empty/partial selection remains
        # an explicit user filter across later revisions.
        if not self._epoch_selection_initialized or not previous_ids or was_all_selected:
            selected_ids = section_ids
        else:
            selected_ids = tuple(section_id for section_id in section_ids if section_id in previous_selected)
        options = tuple(
            (str(span.epoch_id), self._epoch_span_selection_text(span))
            for span in spans
            if str(span.epoch_id)
        )
        self._selected_projected_section_ids = tuple(selected_ids)
        self._last_projected_section_ids = section_ids
        self.label_epoch_selection_combo.set_options(options, selected_ids)
        self._sync_saved_condition_filter_options()
        self._epoch_selection_initialized = True

    def _on_epoch_selection_changed(self, selected_ids) -> None:
        # The internal timeline filter selects projected section ids. Reset
        # the condition selector first so two filters cannot intersect.
        self._reset_saved_condition_filter()
        self._selected_projected_section_ids = tuple(
            str(value) for value in tuple(selected_ids or ()) if str(value)
        )
        self._epoch_selection_initialized = True
        self._apply_epoch_selection()

    def _apply_epoch_selection(self) -> None:
        visible_spans = self._visible_epoch_spans()
        self.timeline.set_epoch_spans(visible_spans)
        self.canvas.set_epoch_annotations(visible_spans, self._labels)
        self._render_cards_from_revision()

    def set_draft_label(self, label_id: str) -> None:
        factor, level = self._factor_level_for_label_id(label_id)
        self._draft_label_id = str(label_id or "") or None
        self._select_condition_label(self._draft_label_id)
        self._set_factor_level(factor, level)

    def set_draft_range(self, start_frame: int, end_frame: int) -> None:
        upper = max(0, self._total_frames - 1)
        start = max(0, min(int(start_frame), upper))
        end = max(0, min(int(end_frame), upper))
        if end < start:
            start, end = end, start
        self.start_spin.blockSignals(True)
        self.end_spin.blockSignals(True)
        self.start_spin.setValue(start)
        self.end_spin.setValue(end)
        self.start_spin.blockSignals(False)
        self.end_spin.blockSignals(False)
        self._on_range_spin_changed()
        self._sync_draft_frame_inputs(force=True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._end_frame_capture_active and event.key() == Qt.Key.Key_Escape:
            self._cancel_end_frame_capture(restore=True)
            event.accept()
            return
        if self._end_frame_capture_active and event.key() == Qt.Key.Key_Space:
            self._commit_end_frame_capture(emit_seek=True)
            event.accept()
            return
        focus = self.focusWidget()
        if focus is not None and isinstance(focus, (QLineEdit, QSpinBox, QComboBox)):
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Space:
            # Do not emit a playback request while the page has no source.
            # This also keeps the shortcut inert while compatibility editors
            # are hidden in the compact design workspace.
            if self._source is None:
                super().keyPressEvent(event)
                return
            self._toggle_play()
            event.accept()
            return
        if event.key() == Qt.Key.Key_BracketLeft:
            self._set_in_to_current()
            event.accept()
            return
        if event.key() == Qt.Key.Key_BracketRight:
            self._set_out_to_current()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Left:
            self.step_frames_requested.emit(-1)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Right:
            self.step_frames_requested.emit(1)
            event.accept()
            return
        super().keyPressEvent(event)

    def set_recordings(self, recordings: Sequence[Any]) -> None:
        self._raw_recordings = tuple(recordings)
        self.recording_browser.set_recordings(self._raw_recordings)
        self.recording_combo.blockSignals(True)
        self.recording_combo.clear()
        for recording in self._raw_recordings:
            recording_id = str(getattr(recording, "recording_id", "") or "")
            label = str(getattr(recording, "display_label", recording_id) or recording_id)
            self.recording_combo.addItem(label, recording_id)
        self.recording_combo.blockSignals(False)
        self._sync_source_combo_options()
        self._sync_recording_confirmation_button()
        if hasattr(self, "marker_generate_button") and isinstance(self.marker_generate_button, RecordingBatchRunButton):
            active_id = self._active_recording_id()
            self.marker_generate_button.set_recordings(
                self._raw_recordings,
                default_recording_id=active_id or None,
                preserve_selection=True,
            )

    def select_recording(self, recording_id: str) -> None:
        """Select a recording in the Epoch labeling page's recording browser."""
        target = str(recording_id or "").strip()
        if target:
            self.recording_browser.set_current_recording(target)
            self._sync_source_combo_options()
            self._sync_recording_confirmation_button()

    def set_source(self, source: SceneVideoDescriptorView | None) -> None:
        if source is not self._source:
            self._playback_shadow_controller.restore()
        previous_project_id = str(getattr(self._source, "project_id", "") or "").strip()
        next_project_id = str(getattr(source, "project_id", "") or "").strip()
        self._cancel_end_frame_capture(restore=False)
        self._source = source
        self._frame_timeline = None
        if previous_project_id != next_project_id and hasattr(self, "marker_generate_button") and isinstance(self.marker_generate_button, RecordingBatchRunButton):
            self.marker_generate_button.set_project_id(next_project_id)
        if source is not None:
            src_rec_id = str(getattr(source, "recording_id", "") or "").strip()
            src_analysis_id = str(getattr(source, "analysis_source_id", "") or "").strip()
            if src_rec_id and src_analysis_id:
                self._selected_source_by_recording[src_rec_id] = src_analysis_id
            if src_rec_id:
                # A source switch invalidates the currently displayed
                # revision until the controller loads the matching one.
                self._confirmed_recording_ids.discard(src_rec_id)
                self.recording_browser.set_epoch_label_status(src_rec_id, False)
        self._revision = None
        self._section_revision = None
        if previous_project_id != next_project_id:
            self._design = None
            self._selected_assignments.clear()
            self.set_experiment_design(None)
        self._annotation_context_ready = False
        self.timeline.set_epoch_spans(())
        self.timeline.set_selected_epoch_id(None)
        self.canvas.set_epoch_annotations((), self._labels)
        self._selected_projected_section_ids = ()
        self._epoch_selection_initialized = False
        self._last_projected_section_ids = ()
        self.label_epoch_selection_combo.set_options(())
        self._reset_saved_condition_filter()
        self._pending_delete_section_id = None
        self._draft_label_id = None
        self._set_draft_dirty(False)
        self._draft_snapshot = None
        self._draft_assignment_snapshot = None
        self._draft_edited_section_id = None
        self._draft_range_locked = False
        self._end_frame_capture_candidate = None
        self.draft_form_widget.setVisible(False)
        self._reset_draft_timeline_sync_target()
        self._refresh_epoch_annotation_layout()
        if previous_project_id != next_project_id:
            # Labels are project-scoped.  Clear the old catalog immediately so
            # a delayed load from another workspace cannot remain visible while
            # the new project's catalog is being fetched.
            self._confirmed_recording_ids.clear()
            self._labels = ()
            self._hidden_factor_options.clear()
            self._hidden_level_options.clear()
            self._label_option_project_id = None
            self.timeline.set_epoch_labels(())
            self.canvas.set_epoch_annotations((), ())
            self.factor_combo.blockSignals(True)
            self.level_combo.blockSignals(True)
            self.factor_combo.clear()
            self.level_combo.clear()
            self.factor_combo.blockSignals(False)
            self.level_combo.blockSignals(False)
        available = bool(source and source.video_available and source.total_frames > 0)
        self._total_frames = int(source.total_frames) if available else 0
        upper = max(0, self._total_frames - 1)
        for spin in (self.start_spin, self.end_spin):
            spin.blockSignals(True)
            spin.setRange(0, upper)
            spin.setValue(0)
            spin.blockSignals(False)
        self.seek_slider.blockSignals(True)
        self.seek_slider.setRange(0, upper)
        self.seek_slider.setValue(0)
        self.seek_slider.blockSignals(False)
        self._start_frame, self._end_frame = 0, upper
        self.start_spin.setValue(0)
        self.end_spin.setValue(upper)
        self._on_range_spin_changed()
        if source is not None:
            self.timeline.set_current_recording(source.recording_id)
            self.timeline.set_source(source)
        else:
            self.timeline.set_current_recording(None)
            self.timeline.clear_events()
            self.timeline.set_fixations(())
        self._sync_source_combo_options()
        self.timeline_content.sync_width()
        self.timeline_scroll.follow_x(self.timeline.x_for_frame(0))
        self.canvas.clear_frame()
        self._current_frame_time_us = None
        if not available:
            self.canvas.set_placeholder_text("场景视频不可用")
            self.meta_badge.setText("未选择记录")
            self.right_rec_badge.setText("—")
            self.current_frame_lbl.setText("当前帧 000000")
            self._refresh_progress_labels()
            self.gaze_status.setText("Gaze Event: —")
            self.set_event_runs(())
            self.set_settings(SyncPreviewSettingsView())
        else:
            name = str(source.display_label or source.recording_id)
            count_text = f"{self._total_frames} 帧"
            if not getattr(source, "frame_count_exact", False):
                count_text = "帧数来源未确认"
            self.meta_badge.setText(f"{name} · {count_text}")
            self.right_rec_badge.setText(name)
            self.canvas.set_placeholder_text("正在加载场景视频…")
            self._refresh_progress_labels(frame_index=0, frame_time_us=0)
        self._update_save_enabled()
        self._render_cards_from_revision()

    def set_annotation_context_ready(self, ready: bool) -> None:
        """Enable annotation edits only after source-scoped metadata is verified."""
        self._annotation_context_ready = bool(ready)
        self._update_save_enabled()

    def set_video_source(self, source: SceneVideoDescriptorView | None) -> None:
        self.set_source(source)

    def set_labels(self, labels: Iterable[EpochLabelView]) -> None:
        incoming_labels = tuple(labels)
        expected_project_id = str(getattr(self._source, "project_id", "") or "").strip()
        if expected_project_id:
            # The controller is generation-safe, but keep the page defensive
            # as well: a late catalog from another project/workspace must not
            # repopulate this project's Factor/Level selectors.
            incoming_labels = tuple(
                label
                for label in incoming_labels
                if str(getattr(label, "project_id", "") or "").strip() == expected_project_id
            )
        project_ids = tuple(
            dict.fromkeys(
                str(label.project_id or "").strip()
                for label in incoming_labels
                if str(label.project_id or "").strip()
            )
        )
        project_id = "|".join(project_ids) or (
            str(getattr(self._source, "project_id", "") or "").strip() or None
        )
        if project_id != self._label_option_project_id:
            self._hidden_factor_options.clear()
            self._hidden_level_options.clear()
        self._label_option_project_id = project_id
        self._labels = incoming_labels
        selected_factor = self.factor_combo.currentText().strip()
        selected_level = self.level_combo.currentText().strip()
        self._populate_factor_combo(selected_factor)
        self._populate_level_combo(self.factor_combo.currentText().strip(), selected_level)
        self._update_save_enabled()
        self._update_design_summary()
        self._sync_condition_combo()
        self.timeline.set_epoch_labels(self._labels)
        if self._revision is not None:
            self._set_epoch_selection_options(tuple(self._revision.spans))
        else:
            self._sync_saved_condition_filter_options()
        self._apply_epoch_selection()
        self._sync_recording_confirmation_button()

    def set_revision(self, revision: EpochAnnotationRevisionView | None) -> None:
        self._revision = revision
        spans = tuple(revision.spans) if revision else ()
        recording_id = self._active_recording_id()
        if recording_id:
            if not spans:
                self._confirmed_recording_ids.discard(recording_id)
            self.recording_browser.set_epoch_label_status(
                recording_id,
                bool(spans),
            )
        self._set_epoch_selection_options(spans)
        self._apply_epoch_selection()
        self._sync_recording_confirmation_button()
        self._update_save_enabled()

    def set_event_runs(self, runs: Sequence[Any]) -> None:
        self._event_runs = tuple(runs)
        if self._source is not None:
            self._event_run_options_by_recording[self._active_recording_id()] = self._event_runs
            self._sync_source_combo_options()
        selected = self._settings.selected_event_run_id
        self.event_run_combo.blockSignals(True)
        self.event_run_combo.clear()
        if not self._event_runs:
            self.event_run_combo.addItem("无已完成事件运行", None)
            self.gaze_status.setText("Gaze Event: 可用 · 无事件运行")
        else:
            for run in self._event_runs:
                run_id = str(getattr(run, "event_run_id", "") or "")
                if not run_id:
                    continue
                algorithm = str(getattr(run, "algorithm_id", "event") or "event")
                self.event_run_combo.addItem(f"{algorithm} · {run_id[:12]}", run_id)
            index = self.event_run_combo.findData(selected)
            self.event_run_combo.setCurrentIndex(max(index, 0))
            self.gaze_status.setText(f"Gaze Event: {len(self._event_runs)} 个运行")
        self.event_run_combo.setEnabled(bool(self._event_runs))
        self.event_run_combo.blockSignals(False)

    def set_settings(self, settings: Any) -> None:
        if not isinstance(settings, SyncPreviewSettingsView):
            return
        self._settings = settings
        if self._source is not None:
            self._event_source_by_recording[self._active_recording_id()] = str(
                settings.selected_event_run_id or NATIVE_EVENT_RUN_ID
            )
            self._sync_source_combo_options()
        event_index = self.event_run_combo.findData(settings.selected_event_run_id)
        if event_index >= 0:
            self.event_run_combo.blockSignals(True)
            self.event_run_combo.setCurrentIndex(event_index)
            self.event_run_combo.blockSignals(False)
        for button, value in (
            (self.show_gaze_btn, settings.gaze_overlay_enabled),
            (self.show_gaze_trail_btn, settings.gaze_trail_enabled),
            (self.show_event_btn, settings.event_overlay_enabled),
        ):
            button.blockSignals(True)
            button.setChecked(value)
            button.blockSignals(False)
        self._apply_canvas_overlay_options()

    def set_overlay_window(self, window: Any) -> None:
        samples = getattr(window, "samples", ()) if window is not None else ()
        self.gaze_source_status.setText("真实样本" if samples else "无可用 overlay")

    @staticmethod
    def _format_time_us(value: int | None) -> str:
        return format_time_us(
            value, hours="always", subsecond="milliseconds", none_text="时间不可用"
        )

    def set_presentation(self, presentation: Any) -> None:
        frame = getattr(presentation, "frame", None)
        if frame is None:
            return
        frame_index = max(0, int(getattr(frame, "frame_index", 0)))
        slider_value = min(frame_index, self.seek_slider.maximum())
        if self.seek_slider.value() != slider_value:
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(slider_value)
            self.seek_slider.blockSignals(False)
        frame_text = f"当前帧 {frame_index:06d}"
        if self.current_frame_lbl.text() != frame_text:
            self.current_frame_lbl.setText(frame_text)
        self._current_frame_time_us = getattr(presentation, "frame_time_us", None)
        self._refresh_progress_labels(
            frame_index=frame_index,
            frame_time_us=self._current_frame_time_us,
        )
        self.canvas.present_frame(presentation)
        self.timeline.set_playhead(frame_index)
        target_x = self.timeline.x_for_frame(frame_index)
        if self._playback_state == PlaybackState.PLAYING:
            bar = self.timeline_scroll.horizontalScrollBar()
            if bar.maximum() > 0:
                vw = max(1, self.timeline_scroll.viewport().width())
                left_safe = bar.value() + vw * 0.15
                right_safe = bar.value() + vw * 0.85
                if target_x < left_safe or target_x > right_safe:
                    self.timeline_scroll.follow_x(target_x)
        else:
            self.timeline_scroll.follow_x(target_x)

    def set_timeline_events(self, events: Iterable[Any]) -> None:
        """Populate the same event lane rendered by AOI Mapping Review."""
        duration_us = int(getattr(self._source, "duration_us", 0) or 0)
        self.timeline.set_events(tuple(events or ()), start_us=0, end_us=duration_us or None)

    def set_timeline_fixations(self, fixations: Iterable[Any]) -> None:
        """Populate the same fixation/AOI lane rendered by AOI Mapping Review."""
        self.timeline.set_fixations(tuple(fixations or ()))

    def set_timeline_aois(self, aois: Iterable[Any]) -> None:
        """Use AOI metadata for the shared Review timeline's AOI lane."""
        self.timeline.set_aois(tuple(aois or ()))

    def set_playback_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        try:
            normalized = PlaybackState(str(value).lower())
        except ValueError:
            normalized = PlaybackState.EMPTY
        self._playback_shadow_controller.set_playing(
            normalized is PlaybackState.PLAYING
        )
        self._playback_state = normalized
        clear_pending = (
            normalized == PlaybackState.PLAYING
            and self._playback_request_pending == "play"
        ) or (
            normalized
            in {
                PlaybackState.PAUSED,
                PlaybackState.READY,
                PlaybackState.ENDED,
                PlaybackState.EMPTY,
                PlaybackState.ERROR,
            }
            and self._playback_request_pending == "pause"
        )
        if clear_pending:
            self._playback_request_pending = None
        self._sync_play_button_state()
        self._update_save_enabled()

    def _sync_play_button_state(self) -> None:
        """Render the play control from the canonical state and pending intent."""
        playing = (
            self._playback_state == PlaybackState.PLAYING
            and self._playback_request_pending != "pause"
        )
        self.play_btn.blockSignals(True)
        self.play_btn.setChecked(playing)
        set_playback_icon(self.play_btn, "pause" if playing else "play", primary=True)
        self.play_btn.setToolTip("暂停" if playing else "播放")
        self.play_btn.setEnabled(
            self._playback_state
            not in {
                PlaybackState.EMPTY,
                PlaybackState.ERROR,
                PlaybackState.LOADING,
                PlaybackState.SEEKING,
            }
        )
        self.play_btn.blockSignals(False)

    def set_save_state(self, state: Any) -> None:
        value = getattr(state, "value", state)
        self._save_state = str(value).upper()
        messages = {"SAVING": "保存中…", "SAVED": "已保存", "CONFLICT": "版本冲突"}
        self._set_save_state_text(messages.get(self._save_state, ""))
        if self._save_state == "SAVED":
            self._cancel_end_frame_capture(restore=False)
            if self._recording_confirmation_pending:
                recording_id = self._active_recording_id()
                if recording_id:
                    self._confirmed_recording_ids.add(recording_id)
                self._recording_confirmation_pending = False
            self._set_draft_dirty(False)
            self._draft_edited_section_id = None
            self._draft_snapshot = None
            self._draft_assignment_snapshot = None
            self._require_explicit_condition_selection = False
            self._draft_range_locked = False
            self.timeline.set_selected_epoch_id(None)
            self.draft_form_widget.setVisible(False)
            self._reset_draft_timeline_sync_target()
            self._sync_saved_condition_filter_options()
            self._refresh_epoch_annotation_layout()
        elif self._save_state in {"IDLE", "CONFLICT", "ERROR"}:
            self._recording_confirmation_pending = False
        self._sync_recording_confirmation_button()
        self._update_save_enabled()

    def _update_save_enabled(self) -> None:
        available = bool(
            self._source is not None
            and self._total_frames > 0
            and (
                self._source.frame_count_exact
                or self._source.frame_count_source is None
            )
            and (
                self._source.video_fingerprint_reliable
                or self._source.video_fingerprint_source is None
                or not getattr(self._source, "video_sha256", "")
            )
        )
        active_factors = tuple(
            factor for factor in getattr(self._design, "factors", ()) if factor.active
        )
        selected_factor = next(
            (
                factor for factor in active_factors
                if factor.factor_id == self._saved_condition_factor_id
            ),
            None,
        )
        complete_pair = bool(
            selected_factor is not None
            and any(
                level.active and level.level_id == self._saved_condition_level_id
                for level in selected_factor.levels
            )
            and self.draft_start_spin.value() <= self.draft_end_spin.value()
        )
        has_saved_design = bool(self._design and self._design.design_revision_id)
        enabled = (
            available
            and self._annotation_context_ready
            and has_saved_design
            and complete_pair
            and not self._end_frame_capture_active
            and self._save_state != "SAVING"
            and not (
                self._design is not None
                and self._section_revision is not None
                and str(getattr(self._section_revision, "status", "")) == "FINALIZED"
            )
        )
        self.save_epoch_button.setEnabled(enabled)
        end_capture_button = getattr(self, "end_frame_capture_button", None)
        if end_capture_button is not None:
            end_capture_button.setEnabled(
                available
                and self._annotation_context_ready
                and self.draft_form_widget.isVisible()
                and self._save_state != "SAVING"
            )
        self.add_label_btn.setEnabled(
            available
            and self._annotation_context_ready
            and has_saved_design
            and complete_pair
        )
        for button in self._epoch_label_library.findChildren(QPushButton):
            if button.property("epochAnnotationAction"):
                button.setEnabled(
                    self._annotation_context_ready
                    and self._is_v2_section(
                        str(button.property("epochSectionId") or "")
                    )
                    and not (
                        self._design is not None
                        and self._section_revision is not None
                        and str(getattr(self._section_revision, "status", "")) == "FINALIZED"
                    )
                )
        self.save_recording_epochs_button.setEnabled(
            available
            and self._annotation_context_ready
            and self._section_revision is not None
            and not (self._draft_range_locked or self.draft_form_widget.isVisible())
            and not self._end_frame_capture_active
            and self._save_state != "SAVING"
        )
        self._sync_recording_confirmation_button()

    def set_import_capability(self, capability: Any) -> None:
        if capability and hasattr(capability, "message"):
            self.importer_status.setText(str(capability.message))

    def set_error(self, error: Any) -> None:
        message = str(getattr(error, "message", error) or "操作失败")
        self.error_banner.setText(message)
        self.error_banner.setToolTip(message)
        self.error_banner.setVisible(True)
        self._set_save_state_text(message)
        if self._save_state == "SAVING":
            self._recording_confirmation_pending = False
            self._save_state = "IDLE"
            self._sync_recording_confirmation_button()
            self._update_save_enabled()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_epoch_horizontal_scroll_policy()
        self._schedule_epoch_viewport_metrics()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        scroll = getattr(self, "scroll", None)
        if (
            scroll is not None
            and watched is scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            # QScrollArea may settle its final viewport after the page's own
            # show/resize event. Recompute against that actual public area so
            # the card metrics reflect the stable viewport.
            self._schedule_epoch_viewport_metrics()
        return super().eventFilter(watched, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_epoch_horizontal_scroll_policy()
        self._update_epoch_viewport_metrics()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if event is not None and event.spontaneous():
            return
        if self._playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        self.page_deactivated.emit()

    def _schedule_epoch_viewport_metrics(self) -> None:
        self._resize_update_scheduler.request()

    def _update_epoch_horizontal_scroll_policy(self) -> None:
        body = getattr(self, "_epoch_workspace", None)
        scroll = getattr(self, "scroll", None)
        content_layout = getattr(self, "_epoch_content_layout", None)
        if body is None or scroll is None or content_layout is None:
            return
        margins = content_layout.contentsMargins()
        required_width = body.minimumWidth() + margins.left() + margins.right()
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if self.width() < required_width
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if scroll.horizontalScrollBarPolicy() != policy:
            scroll.setHorizontalScrollBarPolicy(policy)

    def _refresh_epoch_annotation_layout(self) -> None:
        """Recalculate the scroll body after opening or closing a draft."""
        body_scroll = getattr(self, "epoch_annotation_body_scroll", None)
        if body_scroll is None:
            return
        body = body_scroll.widget()
        if body is None:
            return
        body.layout().activate()
        body.adjustSize()
        body_scroll.widget().updateGeometry()
        body_scroll.updateGeometry()
        if self.isVisible():
            QTimer.singleShot(0, body_scroll.updateGeometry)

    def _set_save_state_text(self, text: str) -> None:
        """Show real save guidance without reserving a blank status row."""
        label = getattr(self, "save_state_lbl", None)
        if label is None:
            return
        status_text = str(text or "")
        label.setText(status_text)
        label.setVisible(bool(status_text.strip()))

    def _set_epoch_inspector_density(self, compact: bool) -> None:
        """Keep essential right-column actions in view at compact window sizes."""
        compact = bool(compact)
        if getattr(self, "_epoch_compact_inspector", None) == compact:
            return
        self._epoch_compact_inspector = compact

        if compact:
            self._epoch_display_layout.setContentsMargins(12, 8, 12, 8)
            self._epoch_display_layout.setSpacing(4)
            self._epoch_design_layout.setContentsMargins(12, 6, 12, 6)
            self._epoch_design_layout.setSpacing(5)
            self._epoch_annotation_layout.setContentsMargins(12, 7, 12, 7)
            self._epoch_annotation_layout.setSpacing(5)
            design_policy = self.design_summary_scroll.sizePolicy()
            design_policy.setVerticalPolicy(QSizePolicy.Policy.Ignored)
            self.design_summary_scroll.setSizePolicy(design_policy)
            self.design_summary_scroll.setMaximumHeight(56)
            annotation_policy = self.epoch_annotation_body_scroll.sizePolicy()
            annotation_policy.setVerticalPolicy(QSizePolicy.Policy.Ignored)
            self.epoch_annotation_body_scroll.setSizePolicy(annotation_policy)
            self.epoch_annotation_body_scroll.setMaximumHeight(76)
        else:
            self._epoch_display_layout.setContentsMargins(12, 10, 12, 10)
            self._epoch_display_layout.setSpacing(6)
            self._epoch_design_layout.setContentsMargins(12, 10, 12, 10)
            self._epoch_design_layout.setSpacing(8)
            self._epoch_annotation_layout.setContentsMargins(12, 10, 12, 10)
            self._epoch_annotation_layout.setSpacing(7)
            self.design_summary_scroll.setSizePolicy(
                self._epoch_design_summary_size_policy
            )
            self.design_summary_scroll.setMaximumHeight(16777215)
            self.epoch_annotation_body_scroll.setSizePolicy(
                self._epoch_annotation_body_size_policy
            )
            self.epoch_annotation_body_scroll.setMaximumHeight(16777215)
        self._epoch_inspector_layout.invalidate()
        self._epoch_inspector_layout.activate()

    def _update_epoch_viewport_metrics(self) -> None:
        scroll = getattr(self, "scroll", None)
        if scroll is None:
            return
        self._update_epoch_horizontal_scroll_policy()
        viewport_height = int(scroll.viewport().height())
        if viewport_height <= 0:
            return
        self._set_epoch_inspector_density(viewport_height <= 760)
        # Same grid math as the Golden (Event) page: no extra timeline height.
        geometry = golden_workspace_geometry(
            viewport_height, timeline_extra_height=0,
            workspace_min_height=EPOCH_WORKSPACE_MIN_HEIGHT,
        )
        content = scroll.widget()
        if content is not None:
            if content.minimumHeight() != geometry.content_height:
                content.setMinimumHeight(geometry.content_height)
            if content.height() != geometry.content_height:
                content.setFixedHeight(geometry.content_height)
            content.setMinimumWidth(
                self._epoch_workspace.minimumWidth()
                + PAGE5_MARGIN_PAGE
            )
        if self._epoch_workspace.height() != geometry.shadowed_workspace_height:
            self._epoch_workspace.setFixedHeight(
                geometry.shadowed_workspace_height
            )
        self.recording_browser.resize_to_height(geometry.top_row_height)
        if self._epoch_main_column.height() != geometry.top_row_height:
            self._epoch_main_column.setFixedHeight(geometry.top_row_height)
        if self._epoch_header.height() != geometry.header_height:
            self._epoch_header.setFixedHeight(geometry.header_height)
        if self._epoch_header_gap.height() != geometry.header_gap:
            self._epoch_header_gap.setFixedHeight(geometry.header_gap)
        if self.video_player_panel.height() != geometry.video_height:
            self.video_player_panel.setFixedHeight(geometry.video_height)
        if self.video_player_panel.width() < PAGE5_CENTER_MIN_WIDTH:
            self.video_player_panel.setMinimumWidth(PAGE5_CENTER_MIN_WIDTH)

        # UnifiedVideoPlayerPanel applies a conservative shared 420 px ceiling
        # when the renderer is attached. Override only this Epoch instance so
        # its actual canvas, not just the viewport host, fills the Golden
        # video-card budget at both supported sizes.
        canvas_height = int(geometry.canvas_height)
        self.video_player_panel._viewport_host.setMinimumHeight(canvas_height)
        self.video_player_panel._viewport_host.setMaximumHeight(canvas_height)
        self.video_player_panel._viewport_host.setFixedHeight(canvas_height)
        self.canvas.setMinimumHeight(canvas_height)
        self.canvas.setMaximumHeight(canvas_height)
        self.canvas.setFixedHeight(canvas_height)
        if self.timeline_card.height() != geometry.timeline_height:
            self.timeline_card.setFixedHeight(geometry.timeline_height)
        if self._epoch_body_grid.verticalSpacing() != geometry.timeline_gap:
            self._epoch_body_grid.setVerticalSpacing(geometry.timeline_gap)
        if self._epoch_inspector_scroll.height() != geometry.shadowed_workspace_height:
            self._epoch_inspector_scroll.setFixedHeight(
                geometry.shadowed_workspace_height
            )
        self.timeline_body.setFixedHeight(self.timeline_content.height())
        self.timeline_label_column.setFixedHeight(self.timeline_content.height())
        self.timeline_labels.setFixedSize(
            _EpochTimelineCanvas.TRACK_LABEL_WIDTH,
            _EpochTimelineCanvas.CANVAS_HEIGHT,
        )
        self.timeline.setFixedHeight(_EpochTimelineCanvas.CANVAS_HEIGHT)
        self._epoch_main_column_layout.invalidate()
        self._epoch_main_column_layout.activate()
        self._epoch_body_grid.invalidate()
        self._epoch_body_grid.activate()
        inspector_content = self._epoch_inspector_scroll.widget()
        if (
            inspector_content is not None
            and inspector_content.minimumHeight()
            != self._epoch_inspector_scroll.viewport().height()
        ):
            inspector_content.setMinimumHeight(
                self._epoch_inspector_scroll.viewport().height()
            )
            self._epoch_inspector_layout.invalidate()
            self._epoch_inspector_layout.activate()
        inspector_bottom = (
            self._epoch_inspector_scroll.geometry().top()
            + self._epoch_inspector_scroll.height()
        )
        timeline_bottom = (
            self.timeline_card.geometry().top() + self.timeline_card.height()
        )
        shadow_reserve = max(0, inspector_bottom - timeline_bottom)
        inspector_margins = self._epoch_inspector_layout.contentsMargins()
        if inspector_margins.bottom() != shadow_reserve:
            self._epoch_inspector_layout.setContentsMargins(
                inspector_margins.left(),
                inspector_margins.top(),
                inspector_margins.right(),
                shadow_reserve,
            )
            self._epoch_inspector_layout.invalidate()
            self._epoch_inspector_layout.activate()
        content_layout = content.layout() if content is not None else None
        if content_layout is not None:
            content_layout.invalidate()
            content_layout.activate()
        self._update_epoch_timecode_layout()
        self._refresh_epoch_annotation_layout()
        self._sync_timeline_visible_window()
