"""Merged preprocessing and event-detection Analysis page."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import copy
from datetime import datetime, timezone
from math import ceil, exp, floor, isfinite, log
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.app.widgets.recording_list import (
    EventRecordingRow as _Page5RecordingRow,
    RecordingListPanel,
)
from hmet_analyzer.app.themes.analysis_light_theme import is_analysis_light_widget
from hmet_analyzer.app.themes.page5_tokens import (
    PAGE5_CENTER_MIN_WIDTH,
    PAGE5_COLOR_EVENT_BLINK,
    PAGE5_COLOR_EVENT_FIXATION,
    PAGE5_COLOR_EVENT_SACCADE,
    PAGE5_FONT_CHART_TICK,
    PAGE5_FONT_TIMELINE_LABEL,
    PAGE5_HEADER_GAP,
    PAGE5_HEIGHT_BTN_PRIMARY,
    PAGE5_HEIGHT_HEADER,
    PAGE5_HEIGHT_TOOLBAR,
    PAGE5_INSPECTOR_WIDTH,
    PAGE5_RECORDINGS_WIDTH,
    PAGE5_SPACING,
    PAGE5_TIMELINE_CANVAS_HEIGHT,
    PAGE5_TIMELINE_CARD_HEIGHT,
    PAGE5_TIMELINE_EVENT_BAR_HEIGHT,
    PAGE5_TIMELINE_GAP,
    PAGE5_TIMELINE_LANE_HEIGHT,
    PAGE5_WORKSPACE_MIN_HEIGHT,
)
from hmet_analyzer.app.widgets.aoi_frame_canvas import AoiFrameCanvas
from hmet_analyzer.app.widgets.aoi_segmented_pill_toggle import AoiSegmentedPillToggle
from hmet_analyzer.app.widgets.chevron_combo_box import ChevronComboBox
from hmet_analyzer.app.widgets.event_statistics_preview import EventStatisticsPreview
from hmet_analyzer.app.widgets.event_timeline_preview import EventTimelinePreview
from hmet_analyzer.app.widgets.page_header import PageHeader
from hmet_analyzer.app.widgets.provenance_bar import ProvenanceBar
from hmet_analyzer.app.widgets.recording_batch_run_button import RecordingBatchRunButton
from hmet_analyzer.app.widgets.resize_scheduler import ResizeUpdateScheduler
from hmet_analyzer.app.widgets.toggle_switch import ToggleSwitch
from hmet_analyzer.app.widgets.timeline_tool_button import TimelineToolButton
from hmet_analyzer.app.widgets.transport_row import SPEED_STEP_RATE_ITEMS
from hmet_analyzer.app.widgets.video_playback_icons import set_playback_icon
from hmet_analyzer.app.pages.analysis.timeline_render_cache import (
    TimelineIntervalIndex,
    TimelineStaticTileCache,
)
from hmet_analyzer.app.pages.analysis.playback_shadow_controller import (
    PlaybackShadowController,
)
from hmet_analyzer.application.dto.analysis import (
    NATIVE_EVENT_RUN_ID,
    DetectorDescriptorView,
    EventArtifactAvailabilityView,
    EventExtractionCommand,
    EventQASummaryView,
    EventRunDetailView,
    EventSourceMode,
    EventTimelineWindow,
    ExportEventArtifactsCommand,
    PreprocessingConfigView,
    ProcessingScope,
    ProcessingScopeMode,
    RunNoteView,
)
from hmet_analyzer.application.dto.aoi import AoiFramePresentationView
from hmet_analyzer.application.dto.common import CapabilityState, ProgressView, TaskState
from hmet_analyzer.application.dto.sync_preview import PlaybackState, SceneVideoDescriptorView
from hmet_analyzer.application.errors import UserError
from hmet_analyzer.core.video.frame_timeline import VideoFrameTimeline

_PAGE5_SHADOW_GUTTER = 24


def _page5_adaptive_tick_count(
    available_width: float,
    labels: tuple[str, ...],
    metrics: QFontMetrics,
    *,
    maximum: int,
) -> int:
    """Choose a readable tick count from the measured label widths."""
    label_width = max(
        (metrics.horizontalAdvance(label) for label in labels),
        default=1,
    )
    pitch = max(1, label_width + 12)
    return max(2, min(maximum, int((max(0.0, available_width) + 12) // pitch)))


def _page5_measured_tick_layout(
    minimum: float,
    maximum_value: float,
    left: float,
    right: float,
    metrics: QFontMetrics,
    *,
    maximum: int,
    formatter: Any,
) -> tuple[tuple[float, str, QRectF], ...]:
    """Choose evenly spaced ticks whose clamped label rectangles do not touch."""
    plot_width = max(1.0, right - left)
    for count in range(max(2, maximum), 1, -1):
        result: list[tuple[float, str, QRectF]] = []
        for index in range(count):
            value = (
                minimum
                if index == 0
                else maximum_value
                if index == count - 1
                else minimum + (maximum_value - minimum) * index / (count - 1)
            )
            label = formatter(value)
            label_width = float(metrics.horizontalAdvance(label) + 8)
            x = left + plot_width * index / (count - 1)
            label_left = max(left, min(right - label_width, x - label_width / 2))
            result.append(
                (
                    value,
                    label,
                    QRectF(label_left, 0, label_width, metrics.height()),
                )
            )
        if all(
            current[2].left() - previous[2].right() >= 8
            for previous, current in zip(result, result[1:])
        ):
            return tuple(result)
    # Keep both data-range endpoints visible even in an unusually narrow plot.
    return tuple(result)


def _page5_nice_time_interval(span_us: float, target_intervals: int) -> int:
    """Return a 1/2/5 time interval that fits the visible timeline window."""
    raw_interval = max(10_000.0, span_us / max(1, target_intervals))
    magnitude = 10 ** floor(log(raw_interval, 10))
    normalized = raw_interval / magnitude
    factor = (
        1
        if normalized <= 1.5
        else 2
        if normalized <= 3
        else 5
        if normalized <= 7
        else 10
    )
    return max(10_000, int(round(factor * magnitude)))


def _page5_wrap_vertical_axis_label(
    label: str,
    max_line_width: float,
    metrics: QFontMetrics,
) -> tuple[str, ...]:
    """Wrap a rotated axis caption to fit its available vertical span."""
    words = label.split()
    lines: list[str] = []
    current = ""
    for word in words:
        if metrics.horizontalAdvance(word) > max_line_width:
            if current:
                lines.append(current)
                current = ""
            chunk = ""
            for character in word:
                candidate = f"{chunk}{character}"
                if chunk and metrics.horizontalAdvance(candidate) > max_line_width:
                    lines.append(chunk)
                    chunk = character
                else:
                    chunk = candidate
            if chunk:
                lines.append(chunk)
            continue
        candidate = f"{current} {word}".strip()
        if not current or metrics.horizontalAdvance(candidate) <= max_line_width:
            current = candidate
            continue
        lines.append(current)
        current = word
    if current:
        lines.append(current)
    return tuple(lines or (label,))


def _page5_paint_diagonal_hatch(
    painter: QPainter,
    rect: QRectF,
    color: QColor,
    *,
    spacing: int = 12,
) -> None:
    """Paint a quiet hatch inside an actual empty Page5 preview region."""
    if rect.isEmpty():
        return
    painter.save()
    painter.setClipRect(rect)
    painter.setPen(QPen(color, 1))
    start = int(rect.left() - rect.height())
    end = int(rect.right() + rect.height())
    for x in range(start, end, max(4, spacing)):
        painter.drawLine(
            QPointF(x, rect.bottom()),
            QPointF(x + rect.height(), rect.top()),
        )
    painter.restore()


class _Page5Content(QWidget):
    """Full-bleed 44 px graph-paper backdrop for the Page5 workspace."""

    GRID_SPACING = 44

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt override
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#F5F0E5"))
        painter.setPen(QPen(QColor(126, 117, 98, 22), 1))
        for x in range(0, self.width() + 1, self.GRID_SPACING):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height() + 1, self.GRID_SPACING):
            painter.drawLine(0, y, self.width(), y)


class _Page5HeaderBar(QWidget):
    """Single-row page header: title left, elided description on the right."""

    DESCRIPTION = "从注视数据中识别 fixation、saccade 和 blink 事件"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5Header")
        self.setFixedHeight(PAGE5_HEIGHT_HEADER)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(12)
        title = QLabel("事件检测")
        title.setObjectName("eventPage5Title")
        row.addWidget(title)
        self.subtitle = QLabel(self.DESCRIPTION)
        self.subtitle.setObjectName("eventPage5Subtitle")
        self.subtitle.setToolTip(self.DESCRIPTION)
        self.subtitle.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        row.addWidget(self.subtitle, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        metrics = self.subtitle.fontMetrics()
        available = max(1, self.subtitle.width())
        elided = metrics.elidedText(
            self.DESCRIPTION, Qt.TextElideMode.ElideRight, available
        )
        if self.subtitle.text() != elided:
            self.subtitle.setText(elided)


class _Page5VideoCanvas(AoiFrameCanvas):
    """Page5 scene canvas backed by the shared AOI frame renderer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5VideoCanvas")
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._placeholder = "Scene video preview unavailable"
        # Keep Page5's two-coordinate trail separate from AoiFrameCanvas'
        # three-coordinate compatibility trail.  Sharing that storage made
        # the parent paint routine unpack Page5 points as (x, y, valid) on
        # the first playback repaint after enabling 注视拖尾.
        self._page5_show_gaze_trail = False
        self._page5_gaze_trail: tuple[tuple[float, float], ...] = ()

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        self.update()

    def set_gaze_trail(
        self,
        points: list[tuple[float, float]] | tuple[tuple[float, float], ...],
    ) -> None:
        self._page5_gaze_trail = tuple((float(x), float(y)) for x, y in points)
        self.update()

    def set_show_gaze_trail(self, visible: bool) -> None:
        self._page5_show_gaze_trail = bool(visible)
        self.update()

    def clear_overlay(self) -> None:
        super().clear_overlay()
        self._page5_gaze_trail = ()

    def _to_widget(self, x_px: float, y_px: float, *, use_source_geometry: bool = False) -> QPointF:
        rect = self._image_rect
        if rect is None or self._frame is None:
            return QPointF(x_px, y_px)
        w = (
            getattr(self._frame, "source_width_px", 0) or self._frame.width_px
            if use_source_geometry
            else self._frame.width_px
        )
        h = (
            getattr(self._frame, "source_height_px", 0) or self._frame.height_px
            if use_source_geometry
            else self._frame.height_px
        )
        if w <= 0 or h <= 0:
            return QPointF(x_px, y_px)
        # Handle normalized coordinates safely if x and y are within [0.0, 1.0]
        if 0.0 <= x_px <= 1.0 and 0.0 <= y_px <= 1.0 and (w > 1 and h > 1):
            norm_x, norm_y = x_px, y_px
        else:
            norm_x, norm_y = x_px / w, y_px / h
        return QPointF(
            rect.x() + norm_x * rect.width(),
            rect.y() + norm_y * rect.height(),
        )

    def paintEvent(self, _event) -> None:  # noqa: N802
        if self.current_frame is not None:
            super().paintEvent(_event)
            if not (
                self._page5_show_gaze_trail
                and self.gaze_overlay_visible
                and self._image_rect is not None
                and self.current_frame is not None
                and self._page5_gaze_trail
            ):
                return
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            trail_points = [
                self._to_widget(x_px, y_px, use_source_geometry=True)
                for x_px, y_px in self._page5_gaze_trail
            ]
            trail_color = QColor("#3B82F6")
            trail_len = len(trail_points)
            for i in range(1, trail_len):
                alpha = max(30, min(180, round(180 * i / trail_len)))
                color = QColor(trail_color)
                color.setAlpha(alpha)
                painter.setPen(QPen(color, 2.0))
                painter.drawLine(trail_points[i - 1], trail_points[i])
            painter.end()
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#F7F5EF"))
        _page5_paint_diagonal_hatch(
            painter,
            QRectF(self.rect()),
            QColor(128, 118, 98, 42),
            spacing=18,
        )

        # The Penpot reference uses a very faint HMET eye mark in the empty
        # player.  Keep it decorative and low contrast so it never looks like
        # a real frame has been loaded.
        center = QPointF(self.width() * 0.58, self.height() * 0.52)
        eye_w = min(430.0, self.width() * 0.58)
        eye_h = min(220.0, self.height() * 0.55)
        pen = QPen(QColor("#E7E2D7"), 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(
            QRectF(center.x() - eye_w / 2, center.y() - eye_h / 2, eye_w, eye_h)
        )
        painter.drawEllipse(
            QRectF(center.x() - eye_w * 0.38, center.y() - eye_h * 0.34, eye_w * 0.76, eye_h * 0.68)
        )
        painter.drawRoundedRect(
            QRectF(center.x() - eye_w * 0.16, center.y() - eye_h * 0.26, eye_w * 0.32, eye_h * 0.52),
            18,
            18,
        )
        painter.drawEllipse(QRectF(center.x() - 22, center.y() - 22, 44, 44))
        painter.setPen(QPen(QColor("#DDD8CE"), 1.0))
        painter.drawLine(center.x() - eye_w * 0.56, center.y(), center.x() + eye_w * 0.56, center.y())
        painter.drawLine(center.x(), center.y() - eye_h * 0.58, center.x(), center.y() + eye_h * 0.58)
        painter.setPen(QPen(QColor("#C4BFB4"), 1.5))
        painter.setBrush(QColor("#C4BFB4"))
        painter.drawEllipse(QRectF(center.x() - 3, center.y() - 3, 6, 6))

        painter.setPen(QColor("#7B786F"))
        painter.drawText(
            QRectF(0, self.height() - 32, self.width(), 20),
            Qt.AlignmentFlag.AlignCenter,
            self._placeholder,
        )

    def _draw_gaze_overlay(self, painter: QPainter) -> None:
        """Keep gaze validity clear with the Page5 blue/gray palette."""
        if self._gaze_overlay is None:
            return
        x_px, y_px, valid = self._gaze_overlay
        point = self._to_widget(x_px, y_px, use_source_geometry=True)
        if valid:
            color = QColor("#3B82F6")
            painter.setPen(QPen(color, 2))
            painter.setBrush(QColor(color.red(), color.green(), color.blue(), 64))
            painter.drawEllipse(point, 10, 10)
            painter.setBrush(color)
            painter.drawEllipse(point, 3, 3)
            return
        color = QColor("#8A8880")
        pen = QPen(color, 1.8, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(point, 9, 9)
        painter.drawLine(point.x() - 3, point.y() - 3, point.x() + 3, point.y() + 3)
        painter.drawLine(point.x() - 3, point.y() + 3, point.x() + 3, point.y() - 3)


class _Page5EventItemDelegate(QStyledItemDelegate):
    """Paint event-source rows with a Page5-only light presentation option.

    ``QComboBox`` delegates are page-local presentation code: the existing
    event-source model, item data, and selection signal remain untouched.  A
    custom delegate is used here so the popup does not fall back to the
    platform's default row height, selection fill, or text colors.
    """

    ROW_HEIGHT = 28

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        dark_palette: bool = False,
    ) -> None:
        super().__init__(parent)
        self._dark_palette = bool(dark_palette)

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt override
        base = super().sizeHint(option, index)
        # ``option.rect`` is the popup row width once the view is laid out;
        # retain a useful fallback during the initial geometry pass.
        width = max(int(option.rect.width()), int(base.width()), 120)
        return QSize(width, self.ROW_HEIGHT)

    def _row_colors(self, state) -> tuple[QColor, QColor]:
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        selected = bool(state & QStyle.StateFlag.State_Selected)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        if not self._dark_palette:
            if not enabled:
                return QColor("#FFFFFF"), QColor("#94A3B8")
            if selected:
                return QColor("#EFF6FF"), QColor("#2563EB")
            if hovered:
                return QColor("#F8FAFC"), QColor("#3D3B35")
            return QColor("#FFFFFF"), QColor("#3D3B35")
        if not enabled:
            return QColor("#F7F5EF"), QColor("#9A9A9A")
        if selected:
            return QColor(59, 130, 246, 34), QColor("#2563EB")
        if hovered:
            return QColor("#F3F0E8"), QColor("#3A3935")
        return QColor("#FFFEFA"), QColor("#4A4942")

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt override
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        row = option.rect.adjusted(4, 2, -4, -2)
        fill, text_color = self._row_colors(option.state)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(row, 6, 6)

        painter.setPen(text_color)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        text_rect = row.adjusted(10, 0, -36, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
        )

        combo = self.parent()
        if (
            combo is not None
            and option.state & QStyle.StateFlag.State_Enabled
            and combo.currentIndex() == index.row()
        ):
            painter.setPen(
                QColor("#3B82F6" if self._dark_palette else "#2563EB")
            )
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


class _Page5EventComboBox(ChevronComboBox):
    """Page5 source selector with the reference popup and deterministic chevron."""

    POPUP_FRAME_OBJECT_NAME = "eventPage5EventPopup"
    POPUP_VIEW_OBJECT_NAME = "eventPage5EventPopupView"

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        dark_palette: bool = False,
    ) -> None:
        super().__init__(parent)
        self._page5_dark_palette = bool(dark_palette)
        self.setProperty("page5Theme", self._page5_dark_palette)
        self.setFixedHeight(28)
        # The source selector fills the header's remaining width.  A fixed
        # 460 px minimum consumed the space reserved for "Gaze Event: 有" in
        # the narrow Page5 workspace and let the two widgets overlap.
        self.setMinimumWidth(0)
        self.setMinimumContentsLength(0)
        popup_view = self.view()
        popup_view.setObjectName(self.POPUP_VIEW_OBJECT_NAME)
        popup_view.setProperty("page5Theme", self._page5_dark_palette)
        popup_view.setFrameShape(QFrame.Shape.NoFrame)
        popup_view.setSpacing(2)
        self.setItemDelegate(
            _Page5EventItemDelegate(self, dark_palette=self._page5_dark_palette)
        )
        if self._page5_dark_palette:
            self._apply_dark_popup_palette()

    def _apply_dark_popup_palette(self) -> None:
        palette = self.view().palette()
        palette.setColor(QPalette.ColorRole.Window, QColor("#FFFEFA"))
        palette.setColor(QPalette.ColorRole.Base, QColor("#FFFEFA"))
        palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#F7F5EF"))
        palette.setColor(QPalette.ColorRole.Text, QColor("#4A4942"))
        palette.setColor(QPalette.ColorRole.Highlight, QColor(59, 130, 246, 34))
        palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#2563EB"))
        palette.setColor(
            QPalette.ColorGroup.Disabled,
            QPalette.ColorRole.Text,
            QColor("#9A9A9A"),
        )
        self.view().setPalette(palette)
        self.view().viewport().setPalette(palette)

    def showPopup(self) -> None:  # noqa: N802 - Qt override
        # AppComboBox supplies the width calculation and soft shadow.  Give
        # the separate popup frame its own identity before it is shown so the
        # page stylesheet cannot treat it like another QComboBox trigger.
        popup = self.view().window()
        if popup is not None:
            popup.setObjectName(self.POPUP_FRAME_OBJECT_NAME)
            popup.setProperty("page5Theme", self._page5_dark_palette)
        if self._page5_dark_palette:
            self._apply_dark_popup_palette()
        super().showPopup()
        popup = self.view().window()
        if popup is None:
            return

        # QComboBox normally aligns the selected popup row with the trigger.
        # With one available event source that makes the popup look like a
        # second input field directly on top of the first one.  Anchor the
        # list below the trigger instead, retaining a small panel gap.
        anchor = self.mapToGlobal(QPoint(0, self.height() + 4))
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left(), min(anchor.x(), available.right() - popup.width() + 1))
            y = anchor.y()
            if y + popup.height() > available.bottom() + 1:
                y = max(
                    available.top(),
                    self.mapToGlobal(QPoint(0, -popup.height() - 4)).y(),
                )
            popup.move(x, y)
        else:
            popup.move(anchor)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._page5_dark_palette:
            arrow_color = QColor("#9A9A9A" if not self.isEnabled() else "#69675F")
        else:
            arrow_color = QColor("#94A3B8" if not self.isEnabled() else "#64748B")
        painter.setPen(QPen(arrow_color, 1.5))
        x = self.width() - 16
        y = self.height() // 2 - 2
        painter.drawLine(x, y, x + 4, y + 4)
        painter.drawLine(x + 4, y + 4, x + 8, y)


class _Page5SettingsComboBox(_Page5EventComboBox):
    """Compact Page5 combo used inside the reparented settings dialog."""

    POPUP_FRAME_OBJECT_NAME = "eventPage5SettingsPopup"
    POPUP_VIEW_OBJECT_NAME = "eventPage5SettingsPopupView"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, dark_palette=True)
        self.setObjectName("eventPage5SettingsCombo")


class _Page5SpeedItemDelegate(QStyledItemDelegate):
    """Paint Page5 speed dropdown rows matching Golden Page item style."""

    ROW_HEIGHT = 28

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt override
        base = super().sizeHint(option, index)
        width = max(int(option.rect.width()), int(base.width()), 72)
        return QSize(width, self.ROW_HEIGHT)

    def _row_colors(self, state) -> tuple[QColor, QColor]:
        enabled = bool(state & QStyle.StateFlag.State_Enabled)
        selected = bool(state & QStyle.StateFlag.State_Selected)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)
        if not enabled:
            return QColor("#F7F5EF"), QColor("#9A9A9A")
        if selected:
            return QColor(59, 130, 246, 34), QColor("#2563EB")
        if hovered:
            return QColor("#F3F0E8"), QColor("#3A3935")
        return QColor("#FFFEFA"), QColor("#4A4942")

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt override
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        row = option.rect.adjusted(4, 2, -4, -2)
        fill, text_color = self._row_colors(option.state)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(row, 6, 6)

        painter.setPen(text_color)
        font = painter.font()
        font.setPixelSize(11)
        font.setWeight(
            QFont.Weight.DemiBold
            if (option.state & QStyle.StateFlag.State_Selected)
            else QFont.Weight.Normal
        )
        painter.setFont(font)
        text_rect = row.adjusted(8, 0, -22, 0)
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
        )

        combo = self.parent()
        if (
            combo is not None
            and option.state & QStyle.StateFlag.State_Enabled
            and combo.currentIndex() == index.row()
        ):
            painter.setPen(QColor("#3B82F6"))
            painter.drawText(
                row.adjusted(0, 0, -8, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


class _Page5SpeedComboBox(_Page5EventComboBox):
    """Page5 playback speed selector matching Golden Page chevron & popup style."""

    POPUP_FRAME_OBJECT_NAME = "eventPage5EventPopup"
    POPUP_VIEW_OBJECT_NAME = "eventPage5EventPopupView"

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        dark_palette: bool = True,
    ) -> None:
        super().__init__(parent, dark_palette=dark_palette)
        self.setObjectName("eventPage5SpeedCombo")
        self.setFixedSize(68, 32)
        self.setItemDelegate(_Page5SpeedItemDelegate(self))


class _Page5TimelineCanvas(QWidget):
    """Render the two event tracks used by the currently selected source.

    The page receives two compatible event DTO shapes: ``EventSpanView`` from
    the event-preview service and ``EventItemView`` from the review adapter.
    Normalize both here so the timeline, video overlay, and result plots all
    use the same event stream selected in the header.
    """

    LANES = ("注视", "眨眼", "扫视")
    _EVENT_COLORS = {
        "fixation": QColor("#A855F7"),
        "blink": QColor("#E2E8F0"),
        "saccade": QColor("#0D9488"),
    }
    _PAGE5_EVENT_COLORS = {
        "fixation": QColor("#77756D"),
        "blink": QColor("#A2A096"),
        "saccade": QColor("#C1BEB4"),
    }
    _LANE_BACKGROUND_COLOR = "#F5F7FA"
    _PAGE5_LANE_BACKGROUND_COLOR = "#F5F2EA"
    _EVENT_LANES = {"fixation": 0, "blink": 1, "saccade": 2}
    _EVENT_ALIASES = {
        "fixation": "fixation",
        "fixations": "fixation",
        "fixation_event": "fixation",
        "注视": "fixation",
        "blink": "blink",
        "blinks": "blink",
        "blink_event": "blink",
        "眨眼": "blink",
        "saccade": "saccade",
        "saccades": "saccade",
        "saccade_event": "saccade",
        "扫视": "saccade",
    }
    # Six seconds keeps the existing seven ruler marks at a useful one-second
    # cadence in the Page5 workspace. Longer recordings expand horizontally
    # instead of collapsing their event spans into one pixel.
    DEFAULT_VIEWPORT_US = 6_000_000
    TRACK_LABEL_WIDTH = 84
    # Shared-lane metrics.  Subclasses/instances keep these defaults; only the
    # Golden Page overrides them per instance so AOI/Epoch timelines do not
    # shift when Page5 adopts the denser lane scale.
    LANE_ROW_HEIGHT = 22
    LANE_EVENT_BAR_HEIGHT = 10
    LANE_EVENT_BAR_TOP_OFFSET = 4
    # Zoom clamp for the Golden Page viewport controls (0.1 s minimum window).
    VIEWPORT_US_MIN = 100_000
    width_changed = Signal(int)
    seek_requested = Signal(int)
    # Additive readout hooks; only the Golden Page toolbar connects them.
    playhead_moved = Signal(int)
    playhead_position_changed = Signal(object, object)
    time_range_changed = Signal(int, int)
    viewport_us_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5TimelineCanvas")
        self.setFixedHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._viewport_us = self.DEFAULT_VIEWPORT_US
        self._window: EventTimelineWindow | None = None
        self._event_spans: tuple[tuple[str, int, int], ...] = ()
        self._event_interval_index: TimelineIntervalIndex[
            tuple[str, int, int]
        ] = TimelineIntervalIndex()
        self._timeline_static_revision = 0
        self._timeline_static_cache = TimelineStaticTileCache()
        self._start_us = 0
        self._end_us = 1
        self._playhead_us: int | None = None
        self._total_frames = 0
        self._frame_timeline: VideoFrameTimeline | None = None
        self._viewport_width = 0
        self._visible_scroll_x = 0
        self._visible_width = 0
        self._projection_epoch = 0
        self._event_projection_token: tuple[object, ...] | None = None
        self._pinned_event_bounds: tuple[object, object] | None = None

    @property
    def event_spans(self) -> tuple[tuple[str, int, int], ...]:
        """Return the normalized spans currently painted by the canvas."""
        return self._event_spans

    def _rebuild_event_interval_index(self) -> None:
        self._event_interval_index = TimelineIntervalIndex(
            (start_us, end_us, span)
            for span in self._event_spans
            for _event_type, start_us, end_us in (span,)
        )

    def _invalidate_timeline_static_layer(self) -> None:
        self._timeline_static_revision += 1
        self._timeline_static_cache.clear()

    def _event_type_at(self, timestamp_us: int | None) -> str | None:
        if timestamp_us is None:
            return None
        matching = self._event_interval_index.query_at(
            int(timestamp_us), include_point=True
        )
        return matching[0][0] if matching else None

    def _playhead_damage_rect(
        self,
        timestamp_us: int | None,
        event_type: str | None,
    ) -> QRect:
        if timestamp_us is None:
            return QRect()
        x = float(self.x_for_timestamp(timestamp_us))
        damage = QRectF(x - 2.0, 0.0, 4.0, float(self.height()))
        label = {"fixation": "注视", "blink": "眨眼", "saccade": "扫视"}.get(
            event_type
        )
        marker_text = self._format_tick(timestamp_us)
        if label:
            marker_text = f"{label} · {marker_text}"
        font = QFont(self.font())
        golden = bool(self.property("page5Golden"))
        if golden:
            font.setPixelSize(PAGE5_FONT_CHART_TICK)
            marker_width = max(
                72.0,
                float(QFontMetrics(font).horizontalAdvance(marker_text) + 16),
            )
            visible_left = (
                float(self._visible_scroll_x)
                if self._visible_width > 0
                else 0.0
            )
            visible_right = (
                min(
                    float(self.width() - 10),
                    visible_left + float(self._visible_width),
                )
                if self._visible_width > 0
                else float(self.width())
            )
            marker_left = max(
                visible_left + 2.0,
                min(visible_right - marker_width - 2.0, x - marker_width / 2.0),
            )
            marker_top = (
                4
                + int(getattr(self, "LANE_ROW_HEIGHT", 22)) * len(self.LANES)
                + 6
            )
        else:
            marker_width = max(72.0, float(len(marker_text) * 8 + 16))
            marker_left = max(
                2.0,
                min(float(self.width()) - marker_width - 2.0, x - marker_width / 2),
            )
            marker_top = (
                4
                + int(getattr(self, "LANE_ROW_HEIGHT", 22)) * len(self.LANES)
                + 6
            )
        damage = damage.united(
            QRectF(marker_left, marker_top, marker_width, 18.0)
        )
        return damage.adjusted(-3.0, -1.0, 3.0, 1.0).toAlignedRect()

    def _update_playhead_region(
        self,
        timestamp_us: int | None,
        event_type: str | None,
    ) -> None:
        rect = self._playhead_damage_rect(timestamp_us, event_type)
        if not rect.isEmpty():
            self.update(rect)

    def _timeline_style_signature(self, event_colors: dict[str, QColor]) -> tuple[Any, ...]:
        return (
            bool(self.property("page5Theme")),
            bool(self.property("page5Golden")),
            is_analysis_light_widget(self),
            self.font().toString(),
            tuple(self.LANES),
            int(getattr(self, "LANE_ROW_HEIGHT", 22)),
            int(getattr(self, "LANE_EVENT_BAR_HEIGHT", 10)),
            int(getattr(self, "LANE_EVENT_BAR_TOP_OFFSET", 4)),
            tuple(sorted((key, color.rgba()) for key, color in event_colors.items())),
            tuple(self._lane_background_color(index).rgba() for index in range(len(self.LANES))),
            tuple(
                self.palette().color(role).rgba()
                for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Text)
            ),
        )

    def _timeline_time_range_for_rect(
        self,
        rect: QRectF,
        *,
        padding_px: float,
    ) -> tuple[int, int]:
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        plot_width = max(1.0, right - left)
        time_span = max(1, self._end_us - self._start_us)
        start = self._start_us + time_span * (
            rect.left() - padding_px - left
        ) / plot_width
        end = self._start_us + time_span * (
            rect.right() + padding_px - left
        ) / plot_width
        return floor(start), ceil(end) + 1

    def _timeline_frame_range_for_rect(
        self,
        rect: QRectF,
        *,
        padding_px: float = 12.0,
    ) -> tuple[int, int] | None:
        if self._total_frames <= 0:
            return None
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        plot_width = max(1.0, right - left)
        denominator = max(1, self._total_frames - 1)
        start = floor(
            denominator * (rect.left() - padding_px - left) / plot_width
        )
        end = ceil(
            denominator * (rect.right() + padding_px - left) / plot_width
        )
        return max(0, start), min(denominator, end)

    @property
    def time_range_us(self) -> tuple[int, int]:
        return self._start_us, self._end_us

    @property
    def playhead_us(self) -> int | None:
        return self._playhead_us

    @property
    def active_event_label(self) -> str | None:
        event_type = self._active_event_type()
        return {"fixation": "注视", "blink": "眨眼", "saccade": "扫视"}.get(event_type)

    def set_window(self, window: EventTimelineWindow | None) -> None:
        self._window = window
        if window is None:
            self._event_spans = ()
            self._event_projection_token = None
            self._pinned_event_bounds = None
            self._projection_epoch += 1
            self._rebuild_event_interval_index()
            self._start_us = 0
            self._end_us = 1
            self._playhead_us = None
            self._invalidate_timeline_static_layer()
            self.update()
        else:
            self._set_event_spans(
                window.events,
                start_us=window.start_us,
                end_us=window.end_us,
            )

    def set_events(
        self,
        events: list[object] | tuple[object, ...],
        *,
        start_us: int = 0,
        end_us: int | None = None,
    ) -> None:
        """Paint event items loaded for the header's selected event source."""
        self._window = None
        self._set_event_spans(events, start_us=start_us, end_us=end_us)

    def clear_events(self) -> None:
        """Clear timeline event spans and invalidate projection tokens."""
        self._event_spans = ()
        self._event_projection_token = None
        self._pinned_event_bounds = None
        self._projection_epoch += 1
        self._rebuild_event_interval_index()
        self._invalidate_timeline_static_layer()
        self.update()

    def clear(self) -> None:
        self._total_frames = 0
        self._frame_timeline = None
        self.set_window(None)

    def set_source(self, source: object | None) -> None:
        """Register the scene video descriptor to align frame-to-time seeking."""
        self._projection_epoch += 1
        self._event_projection_token = None
        self._pinned_event_bounds = None
        self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0)) if source else 0
        duration_us = (
            self._frame_timeline.duration_us
            if self._frame_timeline is not None
            else int(getattr(source, "duration_us", 0) or 0) if source else 0
        )
        if duration_us > 0:
            self._start_us = 0
            self._end_us = duration_us
            self._invalidate_timeline_static_layer()
            self._update_canvas_width()
            self.time_range_changed.emit(self._start_us, self._end_us)
        self.update()

    def set_frame_timeline(self, timeline: VideoFrameTimeline | None) -> None:
        self._projection_epoch += 1
        self._event_projection_token = None
        self._pinned_event_bounds = None
        self._frame_timeline = timeline
        if timeline is not None and timeline.duration_us > 0:
            self._start_us = 0
            self._end_us = timeline.duration_us
            self._invalidate_timeline_static_layer()
            self._update_canvas_width()
            self.time_range_changed.emit(self._start_us, self._end_us)
        self.update()

    def seek_to_x(self, x: float) -> None:
        """Convert a horizontal coordinate into a seek event."""
        if not self.isEnabled():
            return
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        fraction = max(
            0.0,
            min(1.0, (float(x) - left) / max(1.0, right - left)),
        )
        span = max(1, self._end_us - self._start_us)
        timestamp_us = self._start_us + round(fraction * span)
        self.set_playhead(timestamp_us)
        total_frames = max(0, int(getattr(self, "_total_frames", 0) or 0))
        if self._frame_timeline is not None:
            frame = self._frame_timeline.frame_at_time(timestamp_us) or 0
        else:
            frame = round(fraction * max(0, total_frames - 1)) if total_frames > 0 else 0
        self.seek_requested.emit(frame)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if not self.isEnabled():
            super().mousePressEvent(event)
            return
        self.seek_to_x(event.position().x())
        event.accept()

    def set_playhead(self, timestamp_us: int | None) -> None:
        """Place the playhead at the current video timestamp."""
        previous = self._playhead_us
        previous_event_type = self._event_type_at(previous)
        if timestamp_us is None:
            self._playhead_us = None
        else:
            self._playhead_us = max(
                self._start_us,
                min(int(timestamp_us), self._end_us),
            )
        if self._playhead_us != previous and self._playhead_us is not None:
            self.playhead_moved.emit(self._playhead_us)
        if self._playhead_us != previous:
            self._update_playhead_region(previous, previous_event_type)
            self._update_playhead_region(
                self._playhead_us,
                self._event_type_at(self._playhead_us),
            )
            self.playhead_position_changed.emit(previous, self._playhead_us)

    def x_for_timestamp(self, timestamp_us: int) -> int:
        """Return the playhead x position in the complete scrollable canvas."""
        left = 0
        right = max(left + 20, self.width() - 10)
        span = max(1, self._end_us - self._start_us)
        fraction = (int(timestamp_us) - self._start_us) / span
        return round(left + (right - left) * max(0.0, min(1.0, fraction)))

    def x_for_frame(self, frame_idx: int) -> int:
        """Return a frame's x coordinate in the complete scrollable canvas."""
        total_frames = max(0, int(getattr(self, "_total_frames", 0) or 0))
        if total_frames <= 1:
            return 0
        left = 0
        right = max(left + 20, self.width() - 10)
        fraction = max(0.0, min(1.0, float(frame_idx) / float(total_frames - 1)))
        return round(left + (right - left) * fraction)

    def set_viewport_width(self, width: int) -> None:
        """Size the complete timeline for the scroll area's visible window."""
        width = max(1, int(width))
        if width == self._viewport_width:
            return
        self._viewport_width = width
        self._invalidate_timeline_static_layer()
        self._update_canvas_width()

    def set_visible_window(self, scroll_x: int, width: int) -> None:
        """Record the visible viewport used by Golden's ruler and playhead tag."""
        visible_window = (max(0, int(scroll_x)), max(0, int(width)))
        if visible_window == (self._visible_scroll_x, self._visible_width):
            return
        self._visible_scroll_x, self._visible_width = visible_window
        if bool(self.property("page5Golden")):
            self.update()

    def visible_tick_layout(self) -> tuple[tuple[int, str, QRectF], ...]:
        """Return time-aligned ticks and their clamped, measured ruler labels."""
        left = 0
        right = max(left + 20, self.width() - 10)
        plot_width = right - left
        span = max(1, self._end_us - self._start_us)
        if self._visible_width > 0:
            visible_left = max(left, min(right, self._visible_scroll_x))
            visible_right = max(
                visible_left,
                min(right, self._visible_scroll_x + self._visible_width),
            )
        else:
            visible_left, visible_right = left, right
        visible_width = max(1, visible_right - visible_left)
        visible_start = self._start_us + span * (visible_left - left) / plot_width
        visible_end = self._start_us + span * (visible_right - left) / plot_width
        tick_font = QFont(self.font())
        tick_font.setPixelSize(PAGE5_FONT_CHART_TICK)
        metrics = QFontMetrics(tick_font)
        labels = (
            self._format_tick(round(visible_start)),
            self._format_tick(round(visible_end)),
        )
        tick_count = _page5_adaptive_tick_count(
            visible_width,
            labels,
            metrics,
            maximum=7,
        )
        ruler_left = float(self._visible_scroll_x)
        ruler_right = min(
            float(self.width()),
            ruler_left + float(self._visible_width or self.width()),
        )
        last_layout: tuple[tuple[int, str, QRectF], ...] = ()
        previous_interval = 0
        for desired_count in range(tick_count, 1, -1):
            interval_us = _page5_nice_time_interval(
                visible_end - visible_start,
                desired_count - 1,
            )
            if interval_us == previous_interval:
                continue
            previous_interval = interval_us
            first_tick = ceil(visible_start / interval_us) * interval_us
            timestamps = tuple(
                timestamp_us
                for timestamp_us in range(
                    first_tick,
                    int(visible_end) + 1,
                    interval_us,
                )
                if visible_start - 0.5 <= timestamp_us <= visible_end + 0.5
            )
            candidate: list[tuple[int, str, QRectF]] = []
            for timestamp_us in timestamps:
                label = self._format_tick(timestamp_us)
                label_width = float(metrics.horizontalAdvance(label) + 8)
                x = self.x_for_timestamp(timestamp_us)
                label_left = max(
                    ruler_left,
                    min(ruler_right - label_width, x - label_width / 2),
                )
                candidate.append(
                    (timestamp_us, label, QRectF(label_left, 1, label_width, 18))
                )
            last_layout = tuple(candidate)
            if all(
                current[2].left() - previous[2].right() >= 8
                for previous, current in zip(last_layout, last_layout[1:])
            ):
                return last_layout
        return last_layout

    def visible_tick_times(self) -> tuple[int, ...]:
        """Return time-aligned major ticks for the currently visible window."""
        return tuple(timestamp for timestamp, _label, _rect in self.visible_tick_layout())

    def _playhead_marker_rect(self, marker_text: str, font: QFont) -> QRectF | None:
        """Place the cursor label within the visible viewport when possible."""
        if self._playhead_us is None:
            return None
        playhead_x = float(self.x_for_timestamp(self._playhead_us))
        marker_width = max(
            72.0,
            float(QFontMetrics(font).horizontalAdvance(marker_text) + 16),
        )
        if bool(self.property("page5Golden")) and self._visible_width > 0:
            visible_left = float(self._visible_scroll_x)
            visible_right = min(
                float(self.width() - 10),
                visible_left + float(self._visible_width),
            )
            if playhead_x < visible_left or playhead_x > visible_right:
                return None
        else:
            visible_left = 0.0
            visible_right = float(self.width())
        marker_left = max(
            visible_left + 2.0,
            min(visible_right - marker_width - 2.0, playhead_x - marker_width / 2),
        )
        top = 4 + int(getattr(self, "LANE_ROW_HEIGHT", 22)) * len(self.LANES) + 6
        return QRectF(marker_left, top, marker_width, 18.0)

    def set_viewport_us(self, viewport_us: int) -> bool:
        """Set how much time the visible viewport window covers (zoom)."""
        duration_us = max(1, self._end_us - self._start_us)
        clamped = max(
            min(self.VIEWPORT_US_MIN, duration_us),
            min(int(viewport_us), duration_us),
        )
        if clamped == self._viewport_us:
            return False
        self._viewport_us = clamped
        self._invalidate_timeline_static_layer()
        self._update_canvas_width()
        self.viewport_us_changed.emit(clamped)
        return True

    def zoom_viewport(self, factor: float) -> bool:
        """Zoom by ``factor`` (<1 magnifies, >1 shows more time per view)."""
        return self.set_viewport_us(round(self._viewport_us * factor))

    def fit_viewport(self) -> bool:
        """Fit the complete recording duration into the visible viewport."""
        return self.set_viewport_us(max(1, self._end_us - self._start_us))

    def _update_canvas_width(self) -> None:
        if self._viewport_width <= 0:
            return
        duration_us = max(1, self._end_us - self._start_us)
        width = max(
            self._viewport_width,
            round(self._viewport_width * duration_us / self._viewport_us),
        )
        # The scroll area retains the complete range as its widget, so ruler
        # marks and spans share one stable time-to-pixel mapping while panning.
        if self.width() != width:
            self._invalidate_timeline_static_layer()
            self.setFixedWidth(width)
            self.width_changed.emit(width)

    def _set_event_spans(
        self,
        events: list[object] | tuple[object, ...],
        *,
        start_us: int,
        end_us: int | None,
    ) -> None:
        events_seq = events if isinstance(events, (list, tuple)) else tuple(events or ())
        n_events = len(events_seq)
        first_event = events_seq[0] if n_events > 0 else None
        last_event = events_seq[-1] if n_events > 0 else None
        token = (
            self._projection_epoch,
            n_events,
            id(first_event) if first_event is not None else None,
            id(last_event) if last_event is not None else None,
            int(start_us),
            int(end_us) if end_us is not None else None,
        )
        if self._event_projection_token is not None and self._event_projection_token == token:
            return

        spans = tuple(
            sorted(
                (
                    span
                    for event in events_seq
                    for span in (self._normalize_event(event),)
                    if span is not None
                ),
                key=lambda span: (span[1], span[2], span[0]),
            )
        )
        range_start = int(start_us)
        range_end = int(end_us) if end_us is not None else max(
            (span[2] for span in spans),
            default=range_start + 1,
        )
        if range_end <= range_start:
            range_end = range_start + 1
        self._event_spans = spans
        self._event_projection_token = token
        self._pinned_event_bounds = (
            (first_event, last_event) if first_event is not None and last_event is not None else None
        )
        self._rebuild_event_interval_index()
        self._start_us = range_start
        self._end_us = range_end
        if spans and self._playhead_us is not None:
            self._playhead_us = max(
                range_start,
                min(self._playhead_us, range_end),
            )
        elif not spans:
            self._playhead_us = None
        self._invalidate_timeline_static_layer()
        self._update_canvas_width()
        self.time_range_changed.emit(self._start_us, self._end_us)
        self.update()

    @classmethod
    def _normalize_event(cls, event: object) -> tuple[str, int, int] | None:
        event_type = cls._EVENT_ALIASES.get(
            str(getattr(event, "event_type", "")).strip().casefold()
        )
        if event_type is None:
            return None

        start_raw = getattr(event, "start_us", None)
        end_raw = getattr(event, "end_us", None)
        try:
            if start_raw is None:
                start_raw = float(getattr(event, "start_time_ms", 0.0) or 0.0) * 1000.0
            if end_raw is None:
                end_time_ms = getattr(event, "end_time_ms", None)
                if end_time_ms is not None:
                    end_raw = float(end_time_ms or 0.0) * 1000.0
            start_value = float(start_raw)
            end_value = float(end_raw) if end_raw is not None else start_value
            duration_ms = float(getattr(event, "duration_ms", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        if not isfinite(start_value) or not isfinite(end_value):
            return None
        if bool(getattr(event, "projected_interval", False)) and end_value <= start_value:
            start = round(start_value)
            return event_type, start, start
        if end_value <= start_value:
            duration_us = max(1.0, duration_ms * 1000.0)
            end_value = start_value + duration_us
        return event_type, round(start_value), max(round(start_value) + 1, round(end_value))

    def _active_event_type(self) -> str | None:
        return self._event_type_at(self._playhead_us)

    def _paint_additional_lane_items(
        self,
        _painter: QPainter,
        _left: float,
        _right: float,
        _top: float,
        _row_height: float,
        _plot_width: float,
        _span: int,
        _tile_rect: QRectF | None = None,
    ) -> None:
        """Paint page-specific content without changing Golden geometry.

        AOI Define reuses the exact Page5 canvas/ruler coordinate system and
        only adds its semantic third-lane markers.  Keeping this hook here
        prevents the shared lane backgrounds, event bars, and playhead from
        drifting between the two pages.
        """

    def _paint_dynamic_lane_items(
        self,
        _painter: QPainter,
        _left: float,
        _right: float,
        _top: float,
        _row_height: float,
        _plot_width: float,
        _span: int,
    ) -> None:
        """Paint transient lane markers that move without changing static tiles."""

    def _lane_background_color(self, index: int) -> QColor:
        """Return the background used for one timeline lane.

        Subclasses can tune their page-local lane surface without duplicating
        the shared timeline painter.  All shared timeline lanes use the same
        light groove so the event colors remain the visual focus.
        """
        if bool(self.property("page5Theme")) or is_analysis_light_widget(self):
            return QColor(self._PAGE5_LANE_BACKGROUND_COLOR)
        return QColor(self._LANE_BACKGROUND_COLOR)

    @staticmethod
    def _format_tick(timestamp_us: int) -> str:
        hundredths = max(0, int(timestamp_us)) // 10_000
        minutes, remainder = divmod(hundredths, 6_000)
        seconds, hundredths = divmod(remainder, 100)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}.{hundredths:02d}"

    def _paint_static_content(self, painter: QPainter, tile_rect: QRectF) -> None:
        """Render lane surfaces and only the event/overlay rows near this tile."""
        dark_palette = bool(self.property("page5Theme"))
        light_surface = dark_palette or is_analysis_light_widget(self)
        event_colors = self._PAGE5_EVENT_COLORS if dark_palette else self._EVENT_COLORS
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        top = 4.0
        row_height = float(getattr(self, "LANE_ROW_HEIGHT", 22))
        bar_height = float(getattr(self, "LANE_EVENT_BAR_HEIGHT", 10))
        bar_top_offset = float(getattr(self, "LANE_EVENT_BAR_TOP_OFFSET", 4))
        plot_width = right - left
        span = max(1, self._end_us - self._start_us)

        for index, _label in enumerate(self.LANES):
            y = top + index * row_height
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._lane_background_color(index))
            painter.drawRoundedRect(
                QRectF(0, y - 2, self.width(), row_height - 2),
                4,
                4,
            )

        if light_surface and not self._event_spans:
            hatch_rect = QRectF(
                max(0.0, tile_rect.left()),
                top,
                max(0.0, min(float(self.width()), tile_rect.right()) - max(0.0, tile_rect.left())),
                row_height * len(self.LANES),
            )
            _page5_paint_diagonal_hatch(
                painter,
                hatch_rect,
                QColor(126, 117, 98, 42),
            )

        query_start, query_end = self._timeline_time_range_for_rect(
            tile_rect,
            padding_px=4.0,
        )
        visible_spans = self._event_interval_index.query(query_start, query_end)
        pending_by_lane: dict[int, list[float | str]] = {}
        painted_spans: list[tuple[str, int, float, float]] = []
        for event_type, event_start_us, event_end_us in visible_spans:
            lane = self._EVENT_LANES.get(event_type)
            color = event_colors.get(event_type)
            if lane is None or color is None:
                continue
            if event_end_us == event_start_us:
                if not self._start_us <= event_start_us < self._end_us:
                    continue
            elif event_end_us <= self._start_us or event_start_us >= self._end_us:
                continue
            clipped_start_us = max(self._start_us, event_start_us)
            clipped_end_us = min(self._end_us, event_end_us)
            x1 = left + plot_width * (clipped_start_us - self._start_us) / span
            x2 = left + plot_width * (clipped_end_us - self._start_us) / span
            x2 = max(x1 + 4.0, x2)
            pending = pending_by_lane.get(lane)
            if pending is not None and x1 <= float(pending[2]) + 1.0:
                pending[2] = max(float(pending[2]), x2)
                continue
            if pending is not None:
                painted_spans.append(
                    (str(pending[0]), lane, float(pending[1]), float(pending[2]))
                )
            pending_by_lane[lane] = [event_type, x1, x2]

        for lane, pending in pending_by_lane.items():
            painted_spans.append(
                (str(pending[0]), lane, float(pending[1]), float(pending[2]))
            )

        for event_type, lane, x1, x2 in painted_spans:
            color = event_colors.get(event_type)
            if color is None:
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(
                    x1,
                    top + lane * row_height + bar_top_offset,
                    x2 - x1,
                    bar_height,
                ),
                3,
                3,
            )

        self._paint_additional_lane_items(
            painter,
            left,
            right,
            top,
            row_height,
            plot_width,
            span,
            tile_rect,
        )

    def _paint_dynamic_grid(
        self,
        painter: QPainter,
        light_surface: bool,
        *,
        left: float,
        right: float,
        top: float,
        row_height: float,
    ) -> None:
        plot_width = right - left
        plot_bottom = top + row_height * len(self.LANES)
        if bool(self.property("page5Golden")):
            major_ticks = self.visible_tick_times()
            for timestamp_us in major_ticks:
                x = self.x_for_timestamp(timestamp_us)
                painter.setPen(
                    QPen(QColor("#E7E2D8" if light_surface else "#EEF0F6"), 1)
                )
                painter.drawLine(int(x), int(top), int(x), int(plot_bottom))
            for first_tick, second_tick in zip(major_ticks, major_ticks[1:]):
                minor_x = self.x_for_timestamp((first_tick + second_tick) // 2)
                painter.setPen(
                    QPen(QColor("#F2EEE6" if light_surface else "#F6F7FA"), 1)
                )
                painter.drawLine(int(minor_x), int(top), int(minor_x), int(plot_bottom))
        else:
            for tick in range(7):
                x = left + plot_width * tick / 6
                painter.setPen(
                    QPen(QColor("#E7E2D8" if light_surface else "#EEF0F6"), 1)
                )
                painter.drawLine(int(x), int(top), int(x), int(plot_bottom))

    def _paint_dynamic_playhead(self, painter: QPainter) -> None:
        if self._playhead_us is None:
            return
        dark_palette = bool(self.property("page5Theme"))
        light_surface = dark_palette or is_analysis_light_widget(self)
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        top = 4.0
        row_height = float(getattr(self, "LANE_ROW_HEIGHT", 22))
        span = max(1, self._end_us - self._start_us)
        if bool(self.property("page5Golden")):
            playhead_x = self.x_for_timestamp(self._playhead_us)
        else:
            fraction = (self._playhead_us - self._start_us) / span
            playhead_x = left + (right - left) * max(0.0, min(1.0, fraction))
        line_top = top - 8
        line_bottom = max(line_top + 1, top + row_height * len(self.LANES) + 4)
        playhead_color = QColor("#3B82F6" if light_surface else "#2563EB")
        painter.setPen(QPen(playhead_color, 2))
        painter.drawLine(int(playhead_x), int(line_top), int(playhead_x), int(line_bottom))
        painter.setBrush(playhead_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(
            QPolygonF(
                (
                    QPointF(playhead_x - 5, line_top),
                    QPointF(playhead_x + 5, line_top),
                    QPointF(playhead_x, line_top + 6),
                )
            )
        )
        marker_text = self._format_tick(self._playhead_us)
        if self.active_event_label:
            marker_text = f"{self.active_event_label} · {marker_text}"
        golden = bool(self.property("page5Golden"))
        marker_font = QFont(painter.font())
        if golden:
            marker_font.setPixelSize(PAGE5_FONT_CHART_TICK)
            marker_rect = self._playhead_marker_rect(marker_text, marker_font)
        else:
            marker_width = max(72.0, float(len(marker_text) * 8 + 16))
            marker_x = max(
                2.0,
                min(float(self.width()) - marker_width - 2.0, playhead_x - marker_width / 2),
            )
            marker_rect = QRectF(
                marker_x,
                top + row_height * len(self.LANES) + 6.0,
                marker_width,
                18.0,
            )
        if marker_rect is None:
            return
        painter.setBrush(playhead_color)
        painter.drawRoundedRect(marker_rect, 5, 5)
        if golden:
            painter.setFont(marker_font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(marker_rect, Qt.AlignmentFlag.AlignCenter, marker_text)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if hasattr(self, "_timeline_static_cache"):
            self._invalidate_timeline_static_layer()

    def paintEvent(self, event) -> None:  # noqa: N802
        dark_palette = bool(self.property("page5Theme"))
        light_surface = dark_palette or is_analysis_light_widget(self)
        event_colors = self._PAGE5_EVENT_COLORS if dark_palette else self._EVENT_COLORS
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dirty_rect = event.rect()
        if self._visible_width > 0:
            dirty_rect = dirty_rect.intersected(
                QRect(
                    self._visible_scroll_x,
                    0,
                    self._visible_width,
                    self.height(),
                )
            )
        if dirty_rect.isEmpty():
            return

        painter.fillRect(dirty_rect, QColor("#FFFEFA" if light_surface else "#FFFFFF"))
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        top = 4.0
        row_height = float(getattr(self, "LANE_ROW_HEIGHT", 22))
        self._paint_dynamic_grid(
            painter,
            light_surface,
            left=left,
            right=right,
            top=top,
            row_height=row_height,
        )
        self._timeline_static_cache.paint(
            painter,
            dirty_rect,
            owner=self,
            width=self.width(),
            height=self.height(),
            device_pixel_ratio=self.devicePixelRatioF(),
            signature=(
                self._timeline_static_revision,
                self._start_us,
                self._end_us,
                self._total_frames,
            ),
            style_signature=self._timeline_style_signature(event_colors),
            render_tile=self._paint_static_content,
        )
        plot_width = right - left
        span = max(1, self._end_us - self._start_us)
        self._paint_dynamic_lane_items(
            painter,
            left,
            right,
            top,
            row_height,
            plot_width,
            span,
        )
        self._paint_dynamic_playhead(painter)


class _Page5TimelineRuler(QWidget):
    """Dedicated time ruler aligned with the horizontally scrollable tracks."""

    def __init__(self, board: _Page5TimelineCanvas, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5TimelineRuler")
        self._board = board
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._visible_scroll_x = 0
        self._visible_width = 0
        self._last_playhead_us: int | None = board.playhead_us

    def set_visible_window(self, scroll_x: int, width: int) -> None:
        next_window = (max(0, int(scroll_x)), max(0, int(width)))
        if next_window == (self._visible_scroll_x, self._visible_width):
            return
        self._visible_scroll_x, self._visible_width = next_window
        self.update()

    def update_playhead(self, timestamp_us: int | None) -> None:
        """Repaint only the old and new ruler cursor columns during playback."""
        previous = self._last_playhead_us
        self._last_playhead_us = timestamp_us
        for value in (previous, timestamp_us):
            if value is None:
                continue
            x = self._board.x_for_timestamp(value)
            left = x - 6
            right = x + 7
            if self._visible_width > 0 and (
                right <= self._visible_scroll_x
                or left >= self._visible_scroll_x + self._visible_width
            ):
                continue
            self.update(QRect(left, 0, 13, self.height()))

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_surface = bool(self._board.property("page5Theme")) or is_analysis_light_widget(
            self._board
        )
        painter.fillRect(self.rect(), QColor("#FFFEFA" if light_surface else "#FFFFFF"))
        golden = bool(self.property("page5Golden"))
        if golden:
            tick_font = painter.font()
            tick_font.setPixelSize(PAGE5_FONT_CHART_TICK)
            painter.setFont(tick_font)
        left = 0
        right = max(left + 20, self.width() - 10)
        plot_width = right - left
        baseline_y = 22
        painter.setPen(QPen(QColor("#E7E2D8" if light_surface else "#EEF0F6"), 1))
        painter.drawLine(left, baseline_y, right, baseline_y)
        span = max(1, self._board._end_us - self._board._start_us)
        if golden:
            tick_layout = self._board.visible_tick_layout()
            tick_times = tuple(timestamp for timestamp, _label, _rect in tick_layout)
            visible_left = float(self._visible_scroll_x)
            visible_right = min(
                float(self.width()),
                visible_left + float(self._visible_width or self.width()),
            )
            for timestamp_us, label, label_rect in tick_layout:
                x = self._board.x_for_timestamp(timestamp_us)
                painter.setPen(
                    QPen(QColor("#E7E2D8" if light_surface else "#EEF0F6"), 1)
                )
                painter.drawLine(int(x), baseline_y - 4, int(x), baseline_y)
                painter.setPen(QColor("#77756D" if light_surface else "#A2ABC0"))
                painter.drawText(
                    label_rect,
                    Qt.AlignmentFlag.AlignCenter,
                    label,
                )
            for first_tick, second_tick in zip(tick_times, tick_times[1:]):
                minor_x = self._board.x_for_timestamp((first_tick + second_tick) // 2)
                painter.setPen(QPen(QColor("#F2EEE6" if light_surface else "#F6F7FA"), 1))
                painter.drawLine(int(minor_x), baseline_y - 3, int(minor_x), baseline_y)
            playhead_us = self._board.playhead_us
            if playhead_us is not None:
                playhead_x = self._board.x_for_timestamp(playhead_us)
                if visible_left <= playhead_x <= visible_right:
                    playhead_color = QColor("#3B82F6" if light_surface else "#2563EB")
                    painter.setPen(QPen(playhead_color, 2))
                    painter.drawLine(playhead_x, 0, playhead_x, baseline_y)
                    painter.setBrush(playhead_color)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawPolygon(
                        QPolygonF(
                            (
                                QPointF(playhead_x - 4, baseline_y - 2),
                                QPointF(playhead_x + 4, baseline_y - 2),
                                QPointF(playhead_x, baseline_y + 3),
                            )
                        )
                    )
        else:
            for tick in range(7):
                x = left + plot_width * tick / 6
                painter.drawLine(int(x), baseline_y - 4, int(x), baseline_y)
                painter.setPen(QColor("#77756D" if light_surface else "#A2ABC0"))
                painter.drawText(
                    QRectF(x - 28, 1, 56, 18),
                    Qt.AlignmentFlag.AlignCenter,
                    self._board._format_tick(
                        self._board._start_us + span * tick // 6
                    ),
                )
                painter.setPen(QPen(QColor("#E7E2D8" if light_surface else "#EEF0F6"), 1))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        if hasattr(self._board, "mousePressEvent"):
            self._board.mousePressEvent(event)
            event.accept()
            return
        super().mousePressEvent(event)


class _Page5TimelineLabels(QWidget):
    """Frozen track-label column paired with the scrolling event canvas."""

    # Shared default; the Golden Page overrides per instance (see tokens).
    LANE_ROW_HEIGHT = 22

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        labels: tuple[str, ...] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5TimelineLabels")
        self.setFixedSize(_Page5TimelineCanvas.TRACK_LABEL_WIDTH, 104)
        self._labels = tuple(labels or _Page5TimelineCanvas.LANES)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        light_surface = bool(self.property("page5Theme")) or is_analysis_light_widget(self)
        painter.fillRect(self.rect(), QColor("#FFFEFA" if light_surface else "#FFFFFF"))
        golden = bool(self.property("page5Golden"))
        if golden:
            label_font = painter.font()
            label_font.setPixelSize(PAGE5_FONT_TIMELINE_LABEL)
            painter.setFont(label_font)
        top = 4
        row_height = int(getattr(self, "LANE_ROW_HEIGHT", 22))
        for index, label in enumerate(self._labels):
            y = top + index * row_height
            painter.setPen(Qt.PenStyle.NoPen)
            lane_color = (
                _Page5TimelineCanvas._PAGE5_LANE_BACKGROUND_COLOR
                if light_surface
                else _Page5TimelineCanvas._LANE_BACKGROUND_COLOR
            )
            painter.setBrush(QColor(lane_color))
            painter.drawRoundedRect(QRectF(0, y - 2, self.width(), row_height - 2), 4, 4)
            painter.setPen(QColor("#4A4942" if light_surface else "#475569"))
            painter.drawText(
                QRectF(6, y - 2, self.width() - 12, row_height - 2),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )


class _Page5TimelineContent(QWidget):
    """Keep the time ruler and event tracks at exactly the same scroll width."""

    def __init__(self, board: _Page5TimelineCanvas, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5TimelineContent")
        self.board = board
        self.ruler = _Page5TimelineRuler(board, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.ruler)
        layout.addWidget(board)
        self.setFixedHeight(self.ruler.height() + board.height())

    def sync_width(self, width: int | None = None) -> None:
        width = self.board.width() if width is None else width
        self.ruler.setFixedWidth(width)
        self.setFixedWidth(width)
        self.ruler.update()


class _Page5TimelineScrollArea(QScrollArea):
    """Horizontally pan the dense event timeline without a visible scrollbar.

    Layout transients (e.g. card-shadow restoration when playback pauses) can
    momentarily collapse the content range to zero.  Qt then clamps the scroll
    position to 0, which jumps the playhead viewport back to the start.  The
    last position seen while the range was non-zero is kept in
    ``_stable_horizontal_value``.  A collapse only sets ``_range_collapsed``;
    the stable position is restored with ``setValue`` once the range recovers.
    Scrollbar signals are never blocked, so the restore goes through the normal
    ``valueChanged`` path and the content widget follows the scrollbar.
    """

    viewport_width_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5TimelineScroll")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._viewport_width_scheduler = ResizeUpdateScheduler(
            self,
            self._emit_viewport_width,
        )
        # See the class docstring for the range-collapse handling.
        self._stable_horizontal_value = 0
        self._range_collapsed = False
        horizontal = self.horizontalScrollBar()
        horizontal.valueChanged.connect(self._track_stable_horizontal_value)
        horizontal.rangeChanged.connect(self._preserve_horizontal_value_on_range_change)

    def _track_stable_horizontal_value(self, value: int) -> None:
        if self.horizontalScrollBar().maximum() > 0:
            self._stable_horizontal_value = value

    def _preserve_horizontal_value_on_range_change(self, minimum: int, maximum: int) -> None:
        if maximum == 0:
            # Qt emits the clamped valueChanged(0) after this handler returns.
            # _track_stable_horizontal_value ignores it because the range is
            # already zero.  Remember the collapse so recovery restores the
            # last stable position.
            self._range_collapsed = True
            return
        if not self._range_collapsed:
            return
        self._range_collapsed = False
        scrollbar = self.horizontalScrollBar()
        target = min(self._stable_horizontal_value, maximum)
        if scrollbar.value() != target:
            scrollbar.setValue(target)

    def reset_scroll_position(self) -> None:
        """Return the timeline to its start position."""
        self._stable_horizontal_value = 0
        self._range_collapsed = False
        self.horizontalScrollBar().setValue(0)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._viewport_width_scheduler.request()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Hidden analysis pages skip resize work.  Resync the exact viewport
        # width when the shared timeline becomes visible again.
        self._emit_viewport_width()

    def _emit_viewport_width(self) -> None:
        width = self.viewport().width()
        if width > 0:
            self.viewport_width_changed.emit(width)

    def wheelEvent(self, event) -> None:  # noqa: N802
        """Support trackpad horizontal pans and Shift+wheel without UI chrome."""
        pixel_delta = event.pixelDelta()
        angle_delta = event.angleDelta()
        delta = pixel_delta.x() or angle_delta.x()
        if not delta and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            delta = pixel_delta.y() or angle_delta.y()
        if delta:
            scrollbar = self.horizontalScrollBar()
            scrollbar.setValue(scrollbar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)

    def follow_x(self, x: int) -> None:
        """Keep the playback cursor near the centre while a long video plays."""
        viewport_width = self.viewport().width()
        if viewport_width <= 0:
            return
        scrollbar = self.horizontalScrollBar()
        target = max(
            scrollbar.minimum(),
            min(scrollbar.maximum(), int(x - viewport_width / 2)),
        )
        if abs(scrollbar.value() - target) > 1:
            scrollbar.setValue(target)


def _page5_dashboard_color(value: str, alpha: int | None = None) -> QColor:
    """Map the Page5 plot tokens to a restrained warm-light palette."""
    light_tokens = {
        "#F9FAFD": "#FFFEFA",
        "#334155": "#3D3B35",
        "#E5EAF2": "#E7E2D8",
        "#9AA6BB": "#77756D",
        "#A2ABC0": "#77756D",
        "#2563EB": "#3B82F6",
        "#475569": "#77756D",
        "#94A3B8": "#A3A096",
        "#64748B": "#77756D",
        # Event semantics keep their scientific hue on the warm surface.
        "#0D9488": PAGE5_COLOR_EVENT_SACCADE,
        "#9257E8": PAGE5_COLOR_EVENT_FIXATION,
    }
    color = QColor(light_tokens.get(value.upper(), value))
    if alpha is not None:
        color.setAlpha(max(0, min(255, alpha)))
    return color


def _page5_tick_text(value: float) -> str:
    """Format a small number of uncluttered axis tick labels."""
    if abs(value) >= 100:
        return f"{value:.0f}"
    if abs(value) >= 10:
        return f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{value:.2f}".rstrip("0").rstrip(".")


class _Page5Plot(QWidget):
    """Compact diagnostic plot using the event type's semantic colour."""

    _MAX_RENDER_POINTS = 240

    def __init__(
        self,
        title: str,
        axis: str,
        point_color: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5Plot")
        self.setMinimumHeight(116)
        self.title = title
        self.axis = axis
        self.point_color = QColor(point_color)
        self.points: list[tuple[float, float]] = []
        self._render_points: list[tuple[float, float]] = []
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(12)
        shadow.setOffset(0, 0)
        shadow.setColor(QColor(66, 58, 43, 24))
        self.setGraphicsEffect(shadow)

    def set_points(self, points: list[tuple[float, float]]) -> None:
        # Preserve the complete event-derived model for callers while
        # rendering a bounded representative set.  Painting thousands of
        # individual ellipses on the Qt GUI thread delayed the first decoded
        # video frame on long recordings.
        self.points = points
        self._render_points = self._sample_for_render(points)
        self.update()

    @classmethod
    def _sample_for_render(
        cls,
        points: list[tuple[float, float]],
    ) -> list[tuple[float, float]]:
        if len(points) <= cls._MAX_RENDER_POINTS:
            return points
        step = (len(points) - 1) / (cls._MAX_RENDER_POINTS - 1)
        return [points[round(index * step)] for index in range(cls._MAX_RENDER_POINTS)]

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FFFEFA"))
        painter.setPen(QColor("#3D3B35"))
        painter.drawText(QRectF(10, 8, self.width() - 20, 18), Qt.AlignmentFlag.AlignLeft, self.title)
        left, top, right, bottom = 38, 30, self.width() - 12, self.height() - 22
        painter.setPen(QPen(QColor("#E7E2D8"), 1))
        painter.drawLine(left, bottom, right, bottom)
        painter.drawLine(left, top, left, bottom)
        painter.setPen(QColor("#77756D"))
        painter.drawText(QRectF(8, bottom - 10, 26, 18), Qt.AlignmentFlag.AlignRight, "Y")
        painter.drawText(QRectF(left, bottom + 2, right - left, 18), Qt.AlignmentFlag.AlignRight, self.axis)
        if not self._render_points:
            _page5_paint_diagonal_hatch(
                painter,
                QRectF(left, top, right - left, bottom - top),
                QColor(126, 117, 98, 42),
            )
            painter.setPen(QColor("#77756D"))
            painter.drawText(QRectF(left, top, right - left, bottom - top), Qt.AlignmentFlag.AlignCenter, "暂无数据")
            return
        # Leave a small visual margin so a one-point series is not clipped on
        # the right/top axes boundary.
        max_x = (max(point[0] for point in self._render_points) or 1.0) * 1.1
        max_y = (max(point[1] for point in self._render_points) or 1.0) * 1.1
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.point_color)
        for x_value, y_value in self._render_points:
            x = left + (x_value / max_x) * max(1, right - left)
            y = bottom - (y_value / max_y) * max(1, bottom - top)
            painter.drawEllipse(QRectF(x - 2.5, y - 2.5, 5, 5))


class _Page5ChartPlot(QWidget):
    """Inner adaptive plot surface shared by the Page5 diagnostic charts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5ChartPlot")
        self.setMinimumHeight(96)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )


class _FixationHistogramPlot(_Page5ChartPlot):
    """Paint fixation bars, mean/median lines, ticks and axis captions."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bins: list[int] = []
        self._counts: list[int] = []
        self._mean_ms = 0.0
        self._median_ms = 0.0
        self._has_data = False

    def set_data(
        self,
        bins: list[int],
        counts: list[int],
        mean_ms: float,
        median_ms: float,
    ) -> None:
        self._bins = bins
        self._counts = counts
        self._mean_ms = mean_ms
        self._median_ms = median_ms
        self._has_data = bool(counts)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FAF8F2"))
        tick_font = QFont(painter.font())
        tick_font.setPixelSize(PAGE5_FONT_CHART_TICK)
        metrics = QFontMetrics(tick_font)
        max_count = max(self._counts) if self._counts else 1
        y_tick_labels = tuple(
            _page5_tick_text(max_count * index / 4)
            for index in range(5)
        )
        y_tick_width = max(
            (metrics.horizontalAdvance(label) for label in y_tick_labels),
            default=1,
        )
        # Keep the vertical caption and measured count labels in separate
        # gutters, then reserve two full text rows below the plot.
        left = max(46, metrics.height() + y_tick_width + 18)
        top = max(6, ceil(metrics.height() / 2) + 2)
        right = max(left + 1, self.width() - 10)
        bottom = max(top + 1, self.height() - (metrics.height() * 2 + 2))
        plot_width = max(1, right - left)
        plot_height = max(1, bottom - top)
        duration_span = self._bins[-1] if self._bins else _Page5FixationHistogram.BIN_WIDTH_MS

        grid_pen = QPen(_page5_dashboard_color("#334155", 31), 1)
        painter.setPen(grid_pen)
        for index in range(1, 4):
            y = bottom - plot_height * index / 4
            painter.drawLine(left, int(y), right, int(y))
        axis_pen = QPen(_page5_dashboard_color("#334155", 64), 1)
        painter.setPen(axis_pen)
        painter.drawLine(left, bottom, right, bottom)
        painter.drawLine(left, top, left, bottom)

        painter.setFont(tick_font)
        painter.setPen(_page5_dashboard_color("#9AA6BB"))
        y_tick_count = _page5_adaptive_tick_count(
            plot_height,
            ("0", _page5_tick_text(max_count)),
            metrics,
            maximum=5,
        )
        for index in range(y_tick_count):
            value = max_count * index / (y_tick_count - 1)
            y = bottom - plot_height * index / (y_tick_count - 1)
            label = _page5_tick_text(value)
            label_width = metrics.horizontalAdvance(label)
            painter.drawText(
                QRectF(left - label_width - 6, y - metrics.height() / 2, label_width + 2, metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        x_ticks = _page5_measured_tick_layout(
            0,
            duration_span,
            left,
            right,
            metrics,
            maximum=6,
            formatter=_page5_tick_text,
        )
        for _value, label, text_rect in x_ticks:
            painter.drawText(
                QRectF(text_rect.left(), bottom + 1, text_rect.width(), metrics.height()),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        painter.drawText(
            QRectF(12, bottom + metrics.height() + 2, self.width() - 24, metrics.height()),
            Qt.AlignmentFlag.AlignRight,
            "Duration (ms)",
        )
        painter.save()
        painter.translate(12, (top + bottom) / 2)
        painter.rotate(-90)
        caption_width = metrics.horizontalAdvance("Count")
        painter.drawText(
            QRectF(-caption_width / 2, -metrics.height() / 2, caption_width, metrics.height()),
            Qt.AlignmentFlag.AlignCenter,
            "Count",
        )
        painter.restore()
        if not self._has_data:
            _page5_paint_diagonal_hatch(
                painter,
                QRectF(left, top, right - left, bottom - top),
                QColor(126, 117, 98, 42),
            )
            painter.setPen(QColor("#77756D"))
            painter.drawText(
                QRectF(left, top, right - left, bottom - top),
                Qt.AlignmentFlag.AlignCenter,
                "暂无注视时长数据",
            )
            return

        bar_width = plot_width / len(self._counts)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_page5_dashboard_color("#9257E8", 217))
        for index, count in enumerate(self._counts):
            bar_height = plot_height * count / max_count
            painter.drawRect(
                QRectF(
                    left + index * bar_width + 0.5,
                    bottom - bar_height,
                    max(1.0, bar_width - 1.0),
                    bar_height,
                )
            )

        duration_span = max(1, self._bins[-1] - self._bins[0])
        for value, color, style in (
            (self._mean_ms, _page5_dashboard_color("#475569", 166), Qt.PenStyle.DashLine),
            (self._median_ms, _page5_dashboard_color("#94A3B8", 166), Qt.PenStyle.DotLine),
        ):
            x = left + value * plot_width / duration_span
            x = max(left, min(right, x))
            pen = QPen(color)
            pen.setWidthF(1.4)
            pen.setStyle(style)
            painter.setPen(pen)
            painter.drawLine(int(x), top, int(x), bottom)


class _Page5FixationHistogram(QWidget):
    """Fixation-duration chart: header statistics above an adaptive plot."""

    BIN_WIDTH_MS = 50

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5FixationHistogram")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(QLabel("Fixation Duration", objectName="eventPage5ChartTitle"))
        title_row.addStretch(1)
        layout.addLayout(title_row)
        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 0, 0, 0)
        stats_row.setSpacing(10)
        self._median_lbl = QLabel("Median —", objectName="eventPage5ChartStat")
        self._mean_lbl = QLabel("Mean —", objectName="eventPage5ChartStat")
        stats_row.addWidget(self._median_lbl)
        stats_row.addStretch(1)
        stats_row.addWidget(self._mean_lbl)
        layout.addLayout(stats_row)
        self._plot = _FixationHistogramPlot()
        layout.addWidget(self._plot, 1)
        self.durations_ms: tuple[float, ...] = ()

    def set_durations(self, durations: list[float] | tuple[float, ...]) -> None:
        # Keep all valid source durations.  Experiment-specific duration
        # thresholds are intentionally not invented in the UI layer.
        self.durations_ms = tuple(
            duration
            for value in durations
            for duration in (float(value),)
            if isfinite(duration) and duration >= 0
        )
        self._refresh_model()

    @property
    def points(self) -> tuple[tuple[float, float], ...]:
        return tuple((0.0, float(d)) for d in self.durations_ms)

    def _refresh_model(self) -> None:
        bins, counts = self._histogram()
        if counts:
            mean = sum(self.durations_ms) / len(self.durations_ms)
            median = self._median(self.durations_ms)
            self._median_lbl.setText(f"Median {median:.0f} ms")
            self._mean_lbl.setText(f"Mean {mean:.0f} ms")
        else:
            mean = 0.0
            median = 0.0
            self._median_lbl.setText("Median —")
            self._mean_lbl.setText("Mean —")
        self._plot.set_data(bins, counts, mean, median)

    @staticmethod
    def _percentile(values: tuple[float, ...], percentile: float) -> float:
        """Return a linearly interpolated percentile without a numpy import."""
        if not values:
            return 0.0
        ordered = sorted(values)
        position = (len(ordered) - 1) * percentile / 100.0
        lower = int(position)
        upper = min(len(ordered) - 1, lower + 1)
        fraction = position - lower
        return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction

    def _display_values(self) -> tuple[tuple[float, ...], float]:
        """Clip only the displayed tail while retaining all source statistics."""
        if not self.durations_ms:
            return (), 0.0
        display_max = max(
            self.BIN_WIDTH_MS,
            self._percentile(self.durations_ms, 99.0),
        )
        values = tuple(value for value in self.durations_ms if value <= display_max)
        return values, display_max

    def _histogram(self) -> tuple[list[int], list[int]]:
        if not self.durations_ms:
            return [], []
        values, display_max = self._display_values()
        upper = max(
            self.BIN_WIDTH_MS,
            int(ceil(display_max / self.BIN_WIDTH_MS)) * self.BIN_WIDTH_MS,
        )
        # Keep a complete final interval when the percentile lands exactly on
        # a bin edge, matching matplotlib's ``max + bin_width`` convention.
        if upper <= display_max:
            upper += self.BIN_WIDTH_MS
        bins = list(range(0, upper + 1, self.BIN_WIDTH_MS))
        counts = [0] * (len(bins) - 1)
        for duration in values:
            index = min(
                len(counts) - 1,
                max(0, int(duration // self.BIN_WIDTH_MS)),
            )
            counts[index] += 1
        return bins, counts

    @staticmethod
    def _median(values: tuple[float, ...]) -> float:
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2


class _SaccadeSequencePlot(_Page5ChartPlot):
    """Paint amplitude/velocity scatter, fit curve, ticks and axis captions."""

    _MAX_FIT_POINTS = 600

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.points: tuple[tuple[float, float], ...] = ()
        self._fit_points: tuple[tuple[float, float], ...] = ()
        self.fit_parameters: tuple[float, float] | None = None
        self.amplitude_unit: str | None = None
        self.velocity_unit: str | None = None

    def set_units(self, amplitude_unit: str | None, velocity_unit: str | None) -> None:
        self.amplitude_unit = amplitude_unit
        self.velocity_unit = velocity_unit
        self.update()

    def set_points(self, points: list[tuple[float, float]]) -> None:
        valid: list[tuple[float, float]] = []
        for amplitude, velocity in points:
            try:
                amplitude_value = float(amplitude)
                velocity_value = float(velocity)
            except (TypeError, ValueError):
                continue
            if (
                isfinite(amplitude_value)
                and isfinite(velocity_value)
                and amplitude_value > 0
                and velocity_value > 0
            ):
                valid.append((amplitude_value, velocity_value))
        self.points = tuple(valid)
        self._fit_points = self._sample_for_fit(self.points)
        self.fit_parameters = self._fit_main_sequence(self._fit_points)
        self.update()

    @classmethod
    def _sample_for_fit(
        cls,
        points: tuple[tuple[float, float], ...],
    ) -> tuple[tuple[float, float], ...]:
        if len(points) <= cls._MAX_FIT_POINTS:
            return points
        step = (len(points) - 1) / (cls._MAX_FIT_POINTS - 1)
        return tuple(points[round(index * step)] for index in range(cls._MAX_FIT_POINTS))

    @staticmethod
    def _model(amplitude: float, vmax: float, scale: float) -> float:
        return vmax * (1.0 - exp(-amplitude / scale))

    @classmethod
    def _fit_main_sequence(
        cls,
        points: tuple[tuple[float, float], ...],
    ) -> tuple[float, float] | None:
        """Fit Vmax * (1 - exp(-A / C)) without adding a SciPy dependency."""
        if len(points) < 3:
            return None
        max_amplitude = max(amplitude for amplitude, _velocity in points)
        if max_amplitude <= 0:
            return None
        # For a fixed C, Vmax is a one-parameter least-squares solution.
        # Search C logarithmically across a broad physiological display range.
        log_min = log(max(max_amplitude * 0.01, 1e-3))
        log_max = log(max_amplitude * 4.0)
        best: tuple[float, float, float] | None = None
        for index in range(120):
            scale = exp(log_min + (log_max - log_min) * index / 119)
            factors = [1.0 - exp(-amplitude / scale) for amplitude, _velocity in points]
            denominator = sum(factor * factor for factor in factors)
            if denominator <= 0:
                continue
            vmax = sum(velocity * factor for factor, (_amplitude, velocity) in zip(factors, points)) / denominator
            if vmax <= 0 or not isfinite(vmax):
                continue
            error = sum(
                (velocity - cls._model(amplitude, vmax, scale)) ** 2
                for amplitude, velocity in points
            )
            if best is None or error < best[0]:
                best = (error, vmax, scale)
        return (best[1], best[2]) if best is not None else None

    def _vertical_caption_layout(
        self,
        label: str,
        metrics: QFontMetrics,
    ) -> tuple[tuple[str, ...], int, QRectF]:
        """Measure a complete rotated caption inside this plot's bounds."""
        top = max(6, ceil(metrics.height() / 2) + 2)
        bottom = max(top + 1, self.height() - (metrics.height() * 2 + 2))
        lines = _page5_wrap_vertical_axis_label(label, bottom - top, metrics)
        caption_width = max(metrics.horizontalAdvance(line) for line in lines)
        caption_height = metrics.lineSpacing() * len(lines)
        gutter = caption_height + 6
        center_y = (top + bottom) / 2
        visible_rect = QRectF(
            gutter / 2 - caption_height / 2,
            center_y - caption_width / 2,
            caption_height,
            caption_width,
        )
        return lines, gutter, visible_rect

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FAF8F2"))
        tick_font = QFont(painter.font())
        tick_font.setPixelSize(PAGE5_FONT_CHART_TICK)
        metrics = QFontMetrics(tick_font)
        amplitude_label = (
            "Amplitude (raw)"
            if self.amplitude_unit == "vendor_raw"
            else f"Amplitude ({self.amplitude_unit or 'unit'})"
        )
        velocity_label = (
            "Peak velocity (raw)"
            if self.velocity_unit == "vendor_raw"
            else f"Peak velocity ({self.velocity_unit or 'unit/s'})"
        )
        if self.points:
            y_min = min(point[1] for point in self.points)
            y_max = max(point[1] for point in self.points)
            if y_min == y_max:
                y_min, y_max = max(0.0, y_min - 0.5), y_max + 0.5
            y_tick_labels = (
                _page5_tick_text(y_min),
                _page5_tick_text(y_max),
            )
        else:
            y_tick_labels = ("0", "1")
        if self.points:
            tick_values = tuple(
                y_min + (y_max - y_min) * index / 8
                for index in range(9)
            )
            y_tick_labels = tuple(_page5_tick_text(value) for value in tick_values)
        y_tick_width = max(
            (metrics.horizontalAdvance(label) for label in y_tick_labels),
            default=1,
        )
        top = max(6, ceil(metrics.height() / 2) + 2)
        bottom = max(top + 1, self.height() - (metrics.height() * 2 + 2))
        vertical_caption_lines, title_gutter, _caption_rect = (
            self._vertical_caption_layout(velocity_label, metrics)
        )
        left = max(58, title_gutter + y_tick_width + 10)
        right = max(left + 1, self.width() - 12)
        plot_width = max(1, right - left)
        plot_height = max(1, bottom - top)

        grid_pen = QPen(_page5_dashboard_color("#334155", 31), 1)
        painter.setPen(grid_pen)
        for index in range(1, 4):
            y = bottom - plot_height * index / 4
            painter.drawLine(left, int(y), right, int(y))
        axis_pen = QPen(_page5_dashboard_color("#334155", 64), 1)
        painter.setPen(axis_pen)
        painter.drawLine(left, bottom, right, bottom)
        painter.drawLine(left, top, left, bottom)

        painter.setFont(tick_font)
        painter.setPen(_page5_dashboard_color("#9AA6BB"))

        # Axis captions are painted before the data ticks so their reserved
        # space remains stable for both populated and empty result sets.
        painter.drawText(
            QRectF(12, bottom + metrics.height() + 2, self.width() - 24, metrics.height()),
            Qt.AlignmentFlag.AlignRight,
            amplitude_label,
        )
        painter.save()
        painter.translate(title_gutter / 2, (top + bottom) / 2)
        painter.rotate(-90)
        velocity_label_width = max(
            metrics.horizontalAdvance(line) for line in vertical_caption_lines
        )
        velocity_label_height = metrics.lineSpacing() * len(vertical_caption_lines)
        painter.drawText(
            QRectF(
                -velocity_label_width / 2,
                -velocity_label_height / 2,
                velocity_label_width,
                velocity_label_height,
            ),
            Qt.AlignmentFlag.AlignCenter,
            "\n".join(vertical_caption_lines),
        )
        painter.restore()
        if not self.points:
            _page5_paint_diagonal_hatch(
                painter,
                QRectF(left, top, right - left, bottom - top),
                QColor(126, 117, 98, 42),
            )
            painter.setPen(QColor("#77756D"))
            painter.drawText(
                QRectF(left, top, right - left, bottom - top),
                Qt.AlignmentFlag.AlignCenter,
                "暂无振幅与峰值速度数据",
            )
            return

        amplitudes = [point[0] for point in self.points]
        velocities = [point[1] for point in self.points]
        x_min, x_max = min(amplitudes), max(amplitudes)
        y_min, y_max = min(velocities), max(velocities)
        if x_min == x_max:
            x_min, x_max = max(0.0, x_min - 0.5), x_max + 0.5
        if y_min == y_max:
            y_min, y_max = max(0.0, y_min - 0.5), y_max + 0.5
        x_span, y_span = x_max - x_min, y_max - y_min

        # Tick density follows the available label width and plot height.
        x_ticks = _page5_measured_tick_layout(
            x_min,
            x_max,
            left,
            right,
            metrics,
            maximum=6,
            formatter=_page5_tick_text,
        )
        for _value, label, text_rect in x_ticks:
            painter.drawText(
                QRectF(text_rect.left(), bottom + 1, text_rect.width(), metrics.height()),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        y_tick_count = _page5_adaptive_tick_count(
            plot_height,
            (_page5_tick_text(y_min), _page5_tick_text(y_max)),
            metrics,
            maximum=5,
        )
        for index in range(y_tick_count):
            value = y_min + y_span * index / (y_tick_count - 1)
            y = bottom - plot_height * index / (y_tick_count - 1)
            label = _page5_tick_text(value)
            label_width = metrics.horizontalAdvance(label)
            painter.drawText(
                QRectF(left - label_width - 6, y - metrics.height() / 2, label_width + 2, metrics.height()),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                label,
            )

        painter.setPen(Qt.PenStyle.NoPen)
        sample_points = self._sample_for_fit(self.points)
        point_color = _page5_dashboard_color("#0D9488", 174)
        painter.setBrush(point_color)
        for amplitude, velocity in sample_points:
            x = left + (amplitude - x_min) * plot_width / x_span
            y = bottom - (velocity - y_min) * plot_height / y_span
            painter.drawEllipse(QRectF(x - 3.1, y - 3.1, 6.2, 6.2))

        if self.fit_parameters is None:
            return
        vmax, scale = self.fit_parameters
        fit_pen = QPen(_page5_dashboard_color("#2563EB", 217))
        fit_pen.setWidthF(1.8)
        painter.setPen(fit_pen)
        previous: QPointF | None = None
        for index in range(120):
            amplitude = x_min + x_span * index / 119
            velocity = self._model(amplitude, vmax, scale)
            x = left + (amplitude - x_min) * plot_width / x_span
            y = bottom - (velocity - y_min) * plot_height / y_span
            point = QPointF(x, y)
            if previous is not None:
                painter.drawLine(previous, point)
            previous = point


class _Page5SaccadeMainSequence(QWidget):
    """Saccade chart: header title and legend above an adaptive plot."""

    _MAX_FIT_POINTS = _SaccadeSequencePlot._MAX_FIT_POINTS

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5SaccadeMainSequence")
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(3)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(QLabel("Saccade Main Sequence", objectName="eventPage5ChartTitle"))
        title_row.addStretch(1)
        layout.addLayout(title_row)
        legend_row = QHBoxLayout()
        legend_row.setContentsMargins(0, 0, 0, 0)
        legend_row.addStretch(1)
        legend = QLabel(
            '<span style="color:#3B82F6;">━━</span>&nbsp; Main-sequence fit',
            objectName="eventPage5ChartLegend",
        )
        legend_row.addWidget(legend)
        layout.addLayout(legend_row)
        self._plot = _SaccadeSequencePlot()
        layout.addWidget(self._plot, 1)

    @property
    def points(self) -> tuple[tuple[float, float], ...]:
        return self._plot.points

    @property
    def fit_parameters(self) -> tuple[float, float] | None:
        return self._plot.fit_parameters

    def set_units(self, amplitude_unit: str | None, velocity_unit: str | None) -> None:
        self._plot.set_units(amplitude_unit, velocity_unit)

    def set_points(self, points: list[tuple[float, float]]) -> None:
        self._plot.set_points(points)


class _Page5StatisticsPanel(QFrame):
    """One shared result panel for Page5's two diagnostic plots."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventPage5StatisticsCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(QLabel("统计图表", objectName="eventPage5SectionTitle"))
        self.fixation_plot = _Page5FixationHistogram()
        self.saccade_plot = _Page5SaccadeMainSequence()
        # Page5 displays two diagnostic cards. Keep the blink plot as a
        # non-visible compatibility data sink for existing event consumers.
        self.blink_plot = _Page5Plot("Blink 散点图", "时间 (s)", "#64748B")
        self._summary: EventQASummaryView | None = None
        self._event_points: dict[str, list[tuple[float, float]]] = {
            "fixation": [],
            "saccade": [],
            "blink": [],
        }
        layout.addWidget(self.fixation_plot, 1)
        layout.addWidget(self.saccade_plot, 1)
        self.blink_plot.hide()

    def set_summary(self, summary: EventQASummaryView) -> None:
        self._summary = summary
        self._render()

    def set_events(self, events: list[object] | tuple[object, ...]) -> None:
        """Use the selected event source as the fallback/overlay data model.

        QA summaries contain calibrated fixation/saccade measures when the
        backend can provide them, while the review event stream is the source
        that is always available for drawing the selected event result.  Keep
        both sources so native events without a persisted run can still paint
        all three diagnostic cards.
        """
        points = {"fixation": [], "saccade": [], "blink": []}
        sequence = {"fixation": 0, "saccade": 0}
        for event in events:
            event_type = str(getattr(event, "event_type", "")).casefold()
            if event_type not in points:
                continue
            duration = self._event_duration_ms(event)
            if duration is None:
                continue
            if event_type in {"fixation", "saccade"}:
                sequence[event_type] += 1
                x_value = float(sequence[event_type])
            else:
                x_value = self._event_start_ms(event) / 1000.0
            points[event_type].append((x_value, duration))
        self._event_points = points
        self._render()

    def clear(self) -> None:
        self._summary = None
        self._event_points = {"fixation": [], "saccade": [], "blink": []}
        self._render()

    def _render(self) -> None:
        summary = self._summary
        fixation_points = self._event_points["fixation"]
        blink_points = self._event_points["blink"]

        if summary is not None and summary.fixation_durations_ms:
            fixation_points = [
                (float(index + 1), float(value))
                for index, value in enumerate(summary.fixation_durations_ms)
            ]
        self.fixation_plot.set_durations([point[1] for point in fixation_points])

        saccade_points: list[tuple[float, float]] = []
        if summary is not None:
            amplitudes = summary.saccade_amplitudes_deg or summary.saccade_amplitudes
            velocities = (
                summary.saccade_peak_velocities_deg_s
                or summary.saccade_peak_velocities
            )
            saccade_points = list(zip(amplitudes, velocities))
            amplitude_unit = summary.saccade_amplitude_unit or (
                "deg" if summary.saccade_amplitudes_deg else None
            )
            velocity_unit = summary.saccade_peak_velocity_unit or (
                "deg/s" if summary.saccade_peak_velocities_deg_s else None
            )
            self.saccade_plot.set_units(amplitude_unit, velocity_unit)
        else:
            saccade_points = self._event_points["saccade"]
            self.saccade_plot.set_units(None, None)
        self.saccade_plot.set_points(saccade_points)
        self.blink_plot.set_points(blink_points)

    @staticmethod
    def _event_start_ms(event: object) -> float:
        if hasattr(event, "start_time_ms"):
            return float(getattr(event, "start_time_ms", 0.0) or 0.0)
        return float(getattr(event, "start_us", 0.0) or 0.0) / 1000.0

    @classmethod
    def _event_duration_ms(cls, event: object) -> float | None:
        value = getattr(event, "duration_ms", None)
        if value is not None:
            return max(0.0, float(value))
        end_ms = (
            float(getattr(event, "end_time_ms", 0.0) or 0.0)
            if hasattr(event, "end_time_ms")
            else float(getattr(event, "end_us", 0.0) or 0.0) / 1000.0
        )
        return max(0.0, end_ms - cls._event_start_ms(event))


class _Page5StatusBadge(QLabel):
    """Run-status pill with Ready/Running/Completed/Error states."""

    _STATE_KEYWORDS = (
        ("error", ("失败", "异常", "错误", "error")),
        ("running", ("正在", "运行中", "排队", "running", "loading")),
        ("completed", ("完成", "成功", "已加载", "已就绪", "个事件", "completed")),
    )

    def __init__(self, text: str = "Ready", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("eventPage5RunStatus")
        self.setProperty("runState", "ready")
        self.setMinimumHeight(26)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_state(self, state: str) -> None:
        if state not in {"ready", "running", "completed", "error"}:
            state = "ready"
        if self.property("runState") == state:
            return
        self.setProperty("runState", state)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def setText(self, text: str) -> None:  # noqa: N802 - Qt override
        super().setText(text)
        folded = str(text).casefold()
        for state, keywords in self._STATE_KEYWORDS:
            if any(keyword in folded or keyword in str(text) for keyword in keywords):
                self.set_state(state)
                return
        self.set_state("ready")



class EventDetectionPage(QWidget):
    """One scrollable workflow for preprocessing configuration and detection."""

    RECORDINGS_PER_PAGE = 10

    pipeline_requested = Signal(object)    # EventExtractionCommand
    cancel_requested = Signal(str)
    manage_inputs_requested = Signal()
    save_draft_requested = Signal(object)  # PreprocessingConfigView
    load_draft_requested = Signal()
    run_selected = Signal(str, str, str)   # project_id, recording_id, event_run_id
    preview_requested = Signal(str, str, str, int, int)
    qa_requested = Signal(str, str, str)
    artifact_availability_requested = Signal(str, str, str)
    note_load_requested = Signal(str, str, str)
    note_save_requested = Signal(str, str, str, str)
    export_requested = Signal(object)      # ExportEventArtifactsCommand
    review_requested = Signal(str, str, str)
    inspect_recording_requested = Signal(str, str) # project_id, recording_id
    event_overlay_requested = Signal(str, str, str)  # project_id, recording_id, event source id
    continue_to_preview_requested = Signal()
    scene_recording_selected = Signal(str)  # recording_id
    play_requested = Signal()
    pause_requested = Signal()
    seek_frame_requested = Signal(int)
    step_frames_requested = Signal(int)
    playback_rate_changed = Signal(float)
    speed_changed = playback_rate_changed

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("eventDetectionPage")
        self._playback_shadow_controller = PlaybackShadowController(self)
        self._last_page5_viewport_metrics: tuple[int, ...] | None = None
        self._resize_update_scheduler = ResizeUpdateScheduler(
            self,
            self._update_page5_viewport_metrics,
        )
        self._active_task_id: str | None = None
        self._parameter_widgets: dict[str, QWidget] = {}
        self._parameter_labels: dict[str, QLabel] = {}
        self._parameter_units: dict[str, QLabel] = {}
        self._parameter_errors: dict[str, QLabel] = {}
        self._detector_schemas: dict[str, dict] = {}
        self._all_detectors: list[DetectorDescriptorView] = []
        self._eligibility_items: list[object] = []
        self._eligibility_known = False
        self._current_recording_id: str | None = None
        self._visual_recording_id: str | None = None
        self._inspected_recording_id: str | None = None
        self._checked_recording_ids: set[str] = set()
        self._selected_run_identity: tuple[str, str, str] | None = None
        self._selected_event_run_id: str | None = None
        self._runs_cache: list[EventRunDetailView] = []
        self._visual_runs_by_recording: dict[str, tuple[EventRunDetailView, ...]] = {}
        self._visual_event_run_id: str | None = None
        self._visual_source_preferences: dict[str, str] = {}
        self._visual_recording_items: list[Any] = []
        self._visual_recording_page = 0
        self._result_recording_items: list[Any] = []
        self._artifact_availability_loaded = False
        self._draft_dirty: bool = False
        self._scene_source: SceneVideoDescriptorView | None = None
        self._scene_frame_timeline: VideoFrameTimeline | None = None
        self._scene_frame_timeline: VideoFrameTimeline | None = None
        self._scene_playback_state = PlaybackState.EMPTY
        self._scene_gaze_samples: list[object] = []
        self._scene_gaze_timestamps: tuple[float, ...] = ()
        self._scene_frame_time_ms: float | None = None
        self._scene_events: list[object] = []
        self._scene_event_frame_ranges: tuple[tuple[int, int, str], ...] = ()
        self._scene_event_frame_starts: tuple[int, ...] = ()
        self._event_seek_sync = False
        self._event_time_display_mode = "time"
        self._event_current_timestamp_us = 0
        self._event_current_frame_index = 0
        self._build_ui()

    @property
    def blink_cb(self) -> ToggleSwitch:
        """Backward-compatible alias for the interpolation toggle."""
        return self.interpolation_cb

    @property
    def blink_duration_spin(self) -> QSpinBox:
        """Backward-compatible alias for the interpolation maximum gap spin box."""
        return self.interpolation_max_gap_spin

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 12)
        root.setSpacing(0)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("eventDetectionScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.scroll)

        content = _Page5Content()
        content.setObjectName("eventDetectionContent")
        content.setAutoFillBackground(False)
        self._page5_content = content
        self.scroll.viewport().setObjectName("eventPage5Viewport")
        self.scroll.viewport().setAutoFillBackground(False)
        self.content_layout = QVBoxLayout(content)
        # Keep a 12 px top/right inset. The page root reserves the same 12 px
        # below the scroll viewport so cards stay above the activity bar.
        self.content_layout.setContentsMargins(0, 12, 12, 0)
        self.content_layout.setSpacing(0)
        self.content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(content)

        # Keep the existing data-bound controls alive for controllers and
        # compatibility tests, but move them off the reference surface.  The
        # Page5 canvas below is the only visible presentation layer.
        self._build_legacy_controls()
        self._build_page5_surface()
        self._update_preprocessing_enabled()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """Keep the Page5 grid inside the available space below shared chrome.

        Cards grow to the available viewport at the default window size. Short
        windows retain the compact section layout and scroll vertically.
        """
        super().resizeEvent(event)
        if hasattr(self, "_page5_workspace"):
            self._update_page5_horizontal_scroll_policy()
            self._resize_update_scheduler.request()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if hasattr(self, "_page5_workspace"):
            self._update_page5_horizontal_scroll_policy()
            self._update_page5_viewport_metrics(force=True)

    def _update_page5_horizontal_scroll_policy(self) -> None:
        """Keep the complete fixed-width workspace reachable on narrow windows."""
        if not hasattr(self, "_page5_workspace"):
            return
        margins = self.content_layout.contentsMargins()
        required_width = (
            self._page5_workspace.minimumWidth() + margins.left() + margins.right()
        )
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if self.width() < required_width
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self.scroll.horizontalScrollBarPolicy() != policy:
            self.scroll.setHorizontalScrollBarPolicy(policy)

    def _build_legacy_controls(self) -> None:
        """Build the existing workflow controls in a hidden compatibility host."""
        # Keep the old DTO/controller-bound controls alive for compatibility,
        # but place them outside the page viewport instead of hiding them.
        # This preserves widget-level contracts and measurement tests without
        # adding a second visible presentation layer.
        self._legacy_controls = QWidget(self)
        self._legacy_controls.setObjectName("eventLegacyControls")
        self._legacy_controls.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._legacy_controls.setGeometry(-20000, -20000, 1600, 2200)
        self._legacy_content_layout = QVBoxLayout(self._legacy_controls)
        self._legacy_content_layout.setContentsMargins(0, 0, 0, 0)
        self._legacy_content_layout.setSpacing(0)

        visible_layout = self.content_layout
        self.content_layout = self._legacy_content_layout
        self.header = PageHeader(
            title="Event detection",
            description=(
                "Detect fixations, saccades and blinks from gaze recordings."
            ),
            capability=CapabilityState.REAL,
        )
        self.header.badge_lbl.hide()
        self.content_layout.addWidget(self.header)

        self.help_btn = QToolButton()
        self.help_btn.setText("?  帮助")
        self.help_btn.setObjectName("eventHelpButton")
        self.help_btn.setToolTip("查看事件检测流程、参数和常见问题")
        self.help_btn.clicked.connect(self._show_help_dialog)
        self.content_layout.addWidget(self.help_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self.provenance_bar = ProvenanceBar()
        self.provenance_bar.hide()
        self.content_layout.addWidget(self.provenance_bar)
        self.context_values = {
            "Provenance": QLabel("None"),
            "Source recording": QLabel("Not available"),
            "Backend version": QLabel("REAL V01"),
            "Data status": QLabel("Not available"),
        }

        self.pre_run_row = QWidget()
        self.pre_run_layout = QHBoxLayout(self.pre_run_row)
        self.pre_run_layout.setContentsMargins(0, 0, 0, 0)
        self.pre_run_layout.setSpacing(16)
        self.content_layout.addWidget(self.pre_run_row)

        # 1. Processing scope
        self._build_scope_and_preview_row()

        # 2. Configuration and run settings
        self._build_configuration_card()
        # 4. Results, export and next-step workflow
        self._build_results_and_side_panel()
        self.content_layout = visible_layout
        # Do not add the compatibility host to the visible layout.  Its
        # controls remain addressable and measurable, while the Page5 surface
        # is the only content painted inside the scroll viewport.

    def _build_page5_surface(self) -> None:
        """Build the Golden Page event-analysis workspace.

        Two-row grid so the timeline spans the recording browser and the
        video column, while the inspector rail runs the full workspace
        height on the right edge.
        """
        workspace = QWidget()
        workspace.setObjectName("eventPage5Workspace")
        # Recording rail + centre video column + inspector rail.  Only the
        # centre column may contract; the rails keep their fixed widths.
        workspace.setMinimumWidth(
            PAGE5_RECORDINGS_WIDTH
            + PAGE5_SPACING
            + PAGE5_CENTER_MIN_WIDTH
            + PAGE5_SPACING
            + PAGE5_INSPECTOR_WIDTH
        )
        workspace.setMaximumWidth(16777215)
        workspace.setFixedHeight(770 + _PAGE5_SHADOW_GUTTER)
        workspace.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        grid = QGridLayout(workspace)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(PAGE5_SPACING)
        # Tighter video-to-timeline rhythm; column gaps keep 12 px.
        grid.setVerticalSpacing(PAGE5_TIMELINE_GAP)
        self._page5_workspace = workspace
        self._page5_recordings_card = self._build_page5_recordings_card()
        self._page5_center_column = self._build_page5_center_column()
        self._page5_timeline_card = self._build_page5_timeline_card()
        self._page5_controls_card = self._build_page5_controls_card()
        grid.addWidget(self._page5_recordings_card, 0, 0)
        grid.addWidget(self._page5_center_column, 0, 1)
        # Timeline crosses under the recording rail and the video column.
        grid.addWidget(self._page5_timeline_card, 1, 0, 1, 2)
        # Inspector spans both rows so it owns the complete right edge.
        grid.addWidget(self._page5_controls_card, 0, 2, 2, 1)
        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 0)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 0)
        self.content_layout.addWidget(workspace, 0)

    @staticmethod
    def _apply_page5_shadow(widget: QWidget) -> None:
        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 0)
        shadow.setColor(QColor(66, 58, 43, 32))
        widget.setGraphicsEffect(shadow)

    def _build_page5_recordings_card(self) -> QWidget:
        card = RecordingListPanel(
            self, panel_mode="event", enable_shadow=False,
            golden_geometry=True, event_style=True,
        )
        self._apply_page5_shadow(card)
        # Event owns event-source activation; the shared panel owns presentation.
        self.visual_recordings_title = card.visual_recordings_title
        self.visual_recording_list = card.list_widget
        self.visual_recording_page_label = card.page_label
        self.visual_recording_prev_btn = card.prev_btn
        self.visual_recording_next_btn = card.next_btn
        self.visual_recording_list.currentRowChanged.disconnect()
        self.visual_recording_list.currentRowChanged.connect(self._on_visual_recording_changed)
        self.visual_recording_prev_btn.clicked.disconnect()
        self.visual_recording_next_btn.clicked.disconnect()
        self.visual_recording_prev_btn.clicked.connect(lambda: self._change_visual_recording_page(-1))
        self.visual_recording_next_btn.clicked.connect(lambda: self._change_visual_recording_page(1))
        return card

    def _build_page5_center_column(self) -> QWidget:
        column = QWidget()
        column.setObjectName("eventPage5CenterColumn")
        column.setMinimumWidth(PAGE5_CENTER_MIN_WIDTH)
        column.setFixedHeight(770 + _PAGE5_SHADOW_GUTTER)
        column.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Single-row header: title left, inline elided description right.
        # The four data badges and the standalone description row are gone.
        self._page5_center_header = _Page5HeaderBar()
        layout.addWidget(self._page5_center_header)
        self._page5_header_gap = QWidget()
        self._page5_header_gap.setFixedHeight(PAGE5_HEADER_GAP)
        layout.addWidget(self._page5_header_gap)

        video_card = QFrame()
        video_card.setObjectName("eventPage5VideoCard")
        video_card.setMinimumHeight(420)
        self._apply_page5_shadow(video_card)
        video_layout = QVBoxLayout(video_card)
        # Tight card padding hands the reclaimed pixels to the video canvas
        # itself instead of shrinking the video area.
        video_layout.setContentsMargins(8, 8, 8, 6)
        video_layout.setSpacing(4)

        # Single 40 px toolbar: event source, gaze status, overlay toggles.
        toolbar = QWidget()
        toolbar.setObjectName("eventPage5VideoToolbar")
        toolbar.setFixedHeight(PAGE5_HEIGHT_TOOLBAR)
        toolbar_layout = QHBoxLayout(toolbar)
        toolbar_layout.setContentsMargins(0, 0, 0, 0)
        toolbar_layout.setSpacing(8)
        # The recording remains selected from the left browser.  This selector
        # is intentionally reserved for the event source painted on the video.
        # Keep the old attribute as an alias for compatibility with integrations
        # that locate the Page5 selector by name.
        self.visual_event_combo = _Page5EventComboBox(dark_palette=True)
        self.visual_event_combo.setObjectName("eventPage5EventCombo")
        self.visual_event_combo.currentIndexChanged.connect(self._on_visual_combo_changed)
        self.visual_recording_combo = self.visual_event_combo
        toolbar_layout.addWidget(QLabel("当前事件：", objectName="eventPage5MutedLabel"))
        self.visual_event_combo.setMaximumWidth(190)
        toolbar_layout.addWidget(self.visual_event_combo, 1)
        self.visual_gaze_status = QLabel("Gaze Event: —")
        self.visual_gaze_status.setObjectName("eventPage5MutedLabel")
        self.visual_gaze_status.setFixedWidth(112)
        self.visual_gaze_status.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        toolbar_layout.addWidget(self.visual_gaze_status)
        toolbar_divider = QFrame()
        toolbar_divider.setObjectName("eventPage5ControlDivider")
        toolbar_divider.setFrameShape(QFrame.Shape.VLine)
        toolbar_divider.setFixedHeight(22)
        toolbar_layout.addWidget(toolbar_divider)
        self.event_show_gaze_btn = QToolButton()
        self.event_show_gaze_btn.setObjectName("eventPage5OverlayToggle")
        self.event_show_gaze_btn.setText("显示注视")
        self.event_show_gaze_btn.setFixedHeight(30)
        self.event_show_gaze_btn.setCheckable(True)
        self.event_show_gaze_btn.setChecked(True)
        self.event_show_gaze_btn.toggled.connect(self._on_event_overlay_toggled)
        toolbar_layout.addWidget(self.event_show_gaze_btn)
        self.event_show_gaze_trail_btn = QToolButton()
        self.event_show_gaze_trail_btn.setObjectName("eventPage5OverlayToggle")
        self.event_show_gaze_trail_btn.setText("注视拖尾")
        self.event_show_gaze_trail_btn.setFixedHeight(30)
        self.event_show_gaze_trail_btn.setCheckable(True)
        self.event_show_gaze_trail_btn.setChecked(False)
        self.event_show_gaze_trail_btn.toggled.connect(self._on_event_overlay_toggled)
        toolbar_layout.addWidget(self.event_show_gaze_trail_btn)
        self.event_video_state_lbl = QLabel("未加载视频")
        self.event_video_state_lbl.setObjectName("eventPage5VideoState")
        toolbar_layout.addStretch(1)
        toolbar_layout.addWidget(self.event_video_state_lbl)
        video_layout.addWidget(toolbar)

        # Canvas height is driven by the viewport metrics; the card itself
        # expands so long recordings reclaim the old two-row chrome.
        self.event_video_canvas = _Page5VideoCanvas()
        video_layout.addWidget(self.event_video_canvas, 1)

        # Single 40 px control bar: timecode + seek slider + transport.
        controls_row = QWidget()
        controls_row.setObjectName("eventPage5PlaybackRow")
        controls_row.setFixedHeight(40)
        controls = QHBoxLayout(controls_row)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        self.event_time_lbl = QLabel("00:00:12.368")
        self.event_time_lbl.setObjectName("eventPage5TimeLabel")
        # A complete ``HH:MM:SS.mmm`` value needs more than the prior 58 px
        # allocation.  Give both ends equal fixed slots so their text never
        # overlaps the seek slider at narrow widths.
        self.event_time_lbl.setFixedWidth(92)
        self.event_time_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.event_time_lbl)
        self.event_seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.event_seek_slider.setObjectName("eventPage5SeekSlider")
        self.event_seek_slider.setRange(0, 1000)
        self.event_seek_slider.setValue(0)
        self.event_seek_slider.setTracking(True)
        self.event_seek_slider.valueChanged.connect(self._on_page5_seek_changed)
        self.event_seek_slider.sliderReleased.connect(self._seek_page5_frame)
        controls.addWidget(self.event_seek_slider, 1)
        self.event_duration_lbl = QLabel("00:00:00.000")
        self.event_duration_lbl.setObjectName("eventPage5TimeLabel")
        self.event_duration_lbl.setFixedWidth(92)
        self.event_duration_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.event_duration_lbl)
        control_divider = QFrame()
        control_divider.setObjectName("eventPage5ControlDivider")
        control_divider.setFrameShape(QFrame.Shape.VLine)
        control_divider.setFixedHeight(24)
        controls.addWidget(control_divider)
        transport = QWidget()
        transport.setObjectName("eventPage5TransportControls")
        transport_layout = QHBoxLayout(transport)
        transport_layout.setContentsMargins(0, 0, 0, 0)
        transport_layout.setSpacing(6)

        # Repoint / Save AOI are hidden on Event Detection page
        for text, tooltip, attribute in (
            ("Repoint", "当前事件检测页不提供 Repoint", "event_repoint_btn"),
            ("Save AOI", "当前事件检测页不提供 Save AOI", "event_save_aoi_btn"),
        ):
            button = QPushButton(text)
            button.setObjectName("eventPage5PlaybackTextTool")
            button.setFixedHeight(30)
            button.setEnabled(False)
            button.setVisible(False)
            button.setToolTip(tooltip)
            setattr(self, attribute, button)

        for icon_role, tooltip, role in (
            ("first_frame", "跳到开头", "start"),
            ("previous_frame", "上一帧", "previous"),
            ("play", "播放", "play"),
            ("next_frame", "下一帧", "next"),
            ("last_frame", "跳到结尾", "end"),
        ):
            button = QToolButton(transport)
            button.setObjectName("eventPage5PlaybackTool")
            set_playback_icon(button, icon_role, primary=role == "play")
            button.setToolTip(tooltip)
            button.setAccessibleName(tooltip)
            button.setProperty("playbackRole", role)
            button.setFixedSize(32, 30)
            button.setEnabled(False)
            transport_layout.addWidget(button)
            if role == "start":
                self.event_jump_start_btn = button
                button.clicked.connect(lambda: self.seek_frame_requested.emit(0))
            elif role == "previous":
                self.event_step_back_btn = button
                button.clicked.connect(lambda: self.step_frames_requested.emit(-1))
            elif role == "play":
                self.event_play_btn = button
                button.clicked.connect(self._toggle_event_playback)
            elif role == "next":
                self.event_step_forward_btn = button
                button.clicked.connect(lambda: self.step_frames_requested.emit(1))
            elif role == "end":
                self.event_jump_end_btn = button
                button.clicked.connect(self._seek_event_video_end)

        self.event_speed_combo = _Page5SpeedComboBox()
        self.event_speed_combo.setObjectName("eventPage5SpeedCombo")
        self.event_speed_combo.addItems(SPEED_STEP_RATE_ITEMS)
        self.event_speed_combo.setCurrentText("1.0×")
        self.event_speed_combo.setToolTip("播放速度：0.5×、1.0×、1.5×、2.0×")
        self.event_speed_combo.setAccessibleName("播放速度")
        self.event_speed_combo.setEnabled(False)
        self.event_speed_combo.currentTextChanged.connect(self._on_event_speed_changed)
        transport_layout.addWidget(self.event_speed_combo)
        self.event_speed_btn = self.event_speed_combo

        self.event_time_frame_btn = QPushButton("时间")
        self.event_time_frame_btn.setObjectName("eventPage5TimeFrameToggle")
        self.event_time_frame_btn.setFixedHeight(30)
        self.event_time_frame_btn.setCheckable(True)
        self.event_time_frame_btn.setToolTip("切换时间或帧数显示")
        self.event_time_frame_btn.toggled.connect(self._on_event_time_frame_toggled)
        transport_layout.addWidget(self.event_time_frame_btn)
        controls.addWidget(transport)
        video_layout.addWidget(controls_row)
        layout.addWidget(video_card)
        self._page5_video_card = video_card
        return column

    def _build_page5_timeline_card(self) -> QWidget:
        """Bottom card spanning the recording rail and the video column."""
        timeline_card = QFrame()
        timeline_card.setObjectName("eventPage5TimelineCard")
        timeline_card.setFixedHeight(PAGE5_TIMELINE_CARD_HEIGHT)
        self._apply_page5_shadow(timeline_card)
        timeline_layout = QVBoxLayout(timeline_card)
        # Reclaim six vertical pixels from unused card padding/spacing so the
        # fixed-height Golden lanes and ruler fit without an inner scroll range.
        timeline_layout.setContentsMargins(12, 4, 12, 4)
        timeline_layout.setSpacing(2)
        # Toolbar: title + zoom tools left, live time readout right.  Every
        # button operates the canvas' real viewport-time model.
        timeline_toolbar = QWidget(timeline_card)
        timeline_toolbar.setObjectName("eventPage5TimelineToolbar")
        timeline_toolbar.setFixedHeight(34)
        timeline_header = QHBoxLayout(timeline_toolbar)
        timeline_header.setContentsMargins(0, 0, 0, 0)
        timeline_header.setSpacing(8)
        timeline_header.addWidget(QLabel("时间轴 / 事件区", objectName="eventPage5SectionTitle"))
        self.event_timeline_zoom_in_btn = TimelineToolButton(
            "放大", "放大时间轴区域", timeline_toolbar
        )
        self.event_timeline_zoom_in_btn.setObjectName("eventPage5TimelineTool")
        self.event_timeline_zoom_in_btn.setFixedHeight(28)
        self.event_timeline_zoom_in_btn.clicked.connect(
            lambda: self._on_page5_timeline_zoom(1.0 / 1.5)
        )
        timeline_header.addWidget(self.event_timeline_zoom_in_btn)
        self.event_timeline_zoom_out_btn = TimelineToolButton(
            "缩小", "缩小时间轴区域", timeline_toolbar
        )
        self.event_timeline_zoom_out_btn.setObjectName("eventPage5TimelineTool")
        self.event_timeline_zoom_out_btn.setFixedHeight(28)
        self.event_timeline_zoom_out_btn.clicked.connect(
            lambda: self._on_page5_timeline_zoom(1.5)
        )
        timeline_header.addWidget(self.event_timeline_zoom_out_btn)
        self.event_timeline_fit_btn = TimelineToolButton(
            "适配", "适配时间轴区域（显示完整时间范围）", timeline_toolbar
        )
        self.event_timeline_fit_btn.setObjectName("eventPage5TimelineTool")
        self.event_timeline_fit_btn.setFixedHeight(28)
        self.event_timeline_fit_btn.clicked.connect(self._on_page5_timeline_fit)
        timeline_header.addWidget(self.event_timeline_fit_btn)
        timeline_header.addStretch(1)
        self.event_timeline_current_lbl = QLabel("当前 —")
        self.event_timeline_current_lbl.setObjectName("eventPage5TimelineReadout")
        timeline_header.addWidget(self.event_timeline_current_lbl)
        self.event_timeline_range_lbl = QLabel("总长 —")
        self.event_timeline_range_lbl.setObjectName("eventPage5TimelineReadout")
        timeline_header.addWidget(self.event_timeline_range_lbl)
        self.event_timeline_visible_lbl = QLabel("可视 —")
        self.event_timeline_visible_lbl.setObjectName("eventPage5TimelineReadout")
        timeline_header.addWidget(self.event_timeline_visible_lbl)
        timeline_layout.addWidget(timeline_toolbar)
        self.event_timeline_board = _Page5TimelineCanvas()
        self.event_timeline_board.setProperty("page5Theme", True)
        # Golden Page lane scale and scientific event colors are applied on
        # this instance only so inherited timelines keep their 22 px lanes.
        self.event_timeline_board.setProperty("page5Golden", True)
        self.event_timeline_board._PAGE5_EVENT_COLORS = {
            "fixation": QColor(PAGE5_COLOR_EVENT_FIXATION),
            "blink": QColor(PAGE5_COLOR_EVENT_BLINK),
            "saccade": QColor(PAGE5_COLOR_EVENT_SACCADE),
        }
        self.event_timeline_board.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.event_timeline_board.LANE_EVENT_BAR_HEIGHT = PAGE5_TIMELINE_EVENT_BAR_HEIGHT
        self.event_timeline_board.LANE_EVENT_BAR_TOP_OFFSET = (
            PAGE5_TIMELINE_LANE_HEIGHT - PAGE5_TIMELINE_EVENT_BAR_HEIGHT
        ) // 2
        self.event_timeline_board.setFixedHeight(PAGE5_TIMELINE_CANVAS_HEIGHT)
        self.event_timeline_board.seek_requested.connect(self._on_page5_timeline_seek)
        self.event_timeline_board.playhead_moved.connect(
            self._update_page5_timeline_current
        )
        self.event_timeline_board.time_range_changed.connect(
            lambda _start, _end: self._update_page5_timeline_range()
        )
        self.event_timeline_board.viewport_us_changed.connect(
            lambda _viewport: self._update_page5_timeline_range()
        )
        self.event_timeline_content = _Page5TimelineContent(self.event_timeline_board)
        self.event_timeline_content.ruler.setProperty("page5Golden", True)
        self.event_timeline_board.playhead_position_changed.connect(
            lambda _previous, timestamp: self.event_timeline_content.ruler.update_playhead(timestamp)
        )
        self.event_timeline_board.time_range_changed.connect(
            lambda _start, _end: self.event_timeline_content.ruler.update()
        )
        self.event_timeline_content.sync_width()
        self.event_timeline_scroll = _Page5TimelineScrollArea()
        self.event_timeline_scroll.setWidget(self.event_timeline_content)
        self.event_timeline_scroll.viewport_width_changed.connect(
            self.event_timeline_board.set_viewport_width
        )
        self.event_timeline_board.width_changed.connect(
            self.event_timeline_content.sync_width
        )
        self.event_timeline_board.width_changed.connect(
            lambda _width: self._update_page5_timeline_visible_window()
        )
        self.event_timeline_scroll.horizontalScrollBar().valueChanged.connect(
            lambda _value: self._update_page5_timeline_visible_window()
        )
        self.event_timeline_scroll.viewport_width_changed.connect(
            lambda _width: self._update_page5_timeline_visible_window()
        )
        timeline_body = QWidget()
        timeline_body.setObjectName("eventPage5TimelineBody")
        timeline_body_layout = QHBoxLayout(timeline_body)
        timeline_body_layout.setContentsMargins(0, 0, 0, 0)
        timeline_body_layout.setSpacing(0)
        timeline_label_column = QWidget()
        timeline_label_column.setObjectName("eventPage5TimelineLabelColumn")
        timeline_label_column.setFixedWidth(_Page5TimelineCanvas.TRACK_LABEL_WIDTH)
        timeline_label_layout = QVBoxLayout(timeline_label_column)
        timeline_label_layout.setContentsMargins(0, 0, 0, 0)
        timeline_label_layout.setSpacing(0)
        timeline_label_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        timeline_label_layout.addSpacing(self.event_timeline_content.ruler.height())
        self.event_timeline_labels = _Page5TimelineLabels()
        self.event_timeline_labels.setProperty("page5Theme", True)
        self.event_timeline_labels.setProperty("page5Golden", True)
        self.event_timeline_labels.LANE_ROW_HEIGHT = PAGE5_TIMELINE_LANE_HEIGHT
        self.event_timeline_labels.setFixedSize(
            _Page5TimelineCanvas.TRACK_LABEL_WIDTH, PAGE5_TIMELINE_CANVAS_HEIGHT
        )
        timeline_label_layout.addWidget(self.event_timeline_labels)
        timeline_label_layout.addStretch(1)
        timeline_body_layout.addWidget(timeline_label_column)
        timeline_body_layout.addWidget(self.event_timeline_scroll, 1)
        timeline_layout.addWidget(timeline_body, 1)
        self._update_page5_timeline_visible_window()
        self._update_page5_timeline_current(None)
        self._update_page5_timeline_range()
        return timeline_card

    def _update_page5_timeline_visible_window(self) -> None:
        board = getattr(self, "event_timeline_board", None)
        scroll = getattr(self, "event_timeline_scroll", None)
        content = getattr(self, "event_timeline_content", None)
        if board is None or scroll is None or content is None:
            return
        scroll_x = scroll.horizontalScrollBar().value()
        viewport_width = scroll.viewport().width()
        board.set_visible_window(scroll_x, viewport_width)
        content.ruler.set_visible_window(scroll_x, viewport_width)

    def _on_page5_timeline_zoom(self, factor: float) -> None:
        """Rescale the viewport time window and keep the playhead in view."""
        board = self.event_timeline_board
        if board.zoom_viewport(factor):
            self._update_page5_timeline_range()
            playhead = board.playhead_us
            if playhead is not None:
                self.event_timeline_scroll.follow_x(board.x_for_timestamp(playhead))

    def _on_page5_timeline_fit(self) -> None:
        board = self.event_timeline_board
        if board.fit_viewport():
            self._update_page5_timeline_range()

    def _update_page5_timeline_current(self, timestamp_us: int | None) -> None:
        board = getattr(self, "event_timeline_board", None)
        label = getattr(self, "event_timeline_current_lbl", None)
        if board is None or label is None:
            return
        value = board.playhead_us if timestamp_us is None else timestamp_us
        text = "当前 —" if value is None else f"当前 {board._format_tick(value)}"
        if label.text() != text:
            label.setText(text)

    def _update_page5_timeline_range(self) -> None:
        board = getattr(self, "event_timeline_board", None)
        label = getattr(self, "event_timeline_range_lbl", None)
        if board is None or label is None:
            return
        duration_us = board._end_us - board._start_us
        duration_text = (
            _Page5TimelineCanvas._format_tick(duration_us) if duration_us > 1 else "—"
        )
        visible_seconds = board._viewport_us / 1_000_000.0
        duration_label = getattr(self, "event_timeline_range_lbl", label)
        visible_label = getattr(self, "event_timeline_visible_lbl", None)
        duration_text = f"总长 {duration_text}"
        visible_text = f"可视 {visible_seconds:.1f} s"
        if duration_label.text() != duration_text:
            duration_label.setText(duration_text)
        if visible_label is not None and visible_label.text() != visible_text:
            visible_label.setText(visible_text)

    def _build_page5_controls_card(self) -> QWidget:
        """Right rail: warm-paper operation card above the statistics card."""
        card = QFrame()
        card.setObjectName("eventPage5ControlsCard")
        card.setFixedWidth(PAGE5_INSPECTOR_WIDTH)
        card.setFixedHeight(770 + _PAGE5_SHADOW_GUTTER)
        column = QVBoxLayout(card)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(PAGE5_SPACING)

        group = QFrame()
        group.setObjectName("eventPage5OperationCard")
        self._apply_page5_shadow(group)
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(12, 12, 12, 12)
        group_layout.setSpacing(8)
        group_layout.addWidget(QLabel("事件划分", objectName="eventPage5SectionTitle"))

        # The event source is selected once in the video header. Keep the
        # legacy model-bound combo alive for integrations, but do not expose a
        # second source selector in the right workspace.
        self.visual_alg_label = QLabel("算法选择", objectName="eventPage5FieldLabel")
        self.visual_alg_label.hide()
        self.visual_alg_combo = QComboBox()
        self.visual_alg_combo.setObjectName("eventPage5AlgorithmCombo")
        self.visual_alg_combo.addItem("IVT")
        self.visual_alg_combo.setEnabled(False)
        self.visual_alg_combo.currentIndexChanged.connect(self._on_visual_algorithm_changed)
        self.visual_alg_combo.hide()

        # Segmented detection-scope selector shares the AOI Definition /
        # Mapping Review pill toggle: same capsule track, sliding indicator,
        # glow and OutBack animation, extended to three segments.  The
        # QButtonGroup ids stay 0/1/2 so `_on_page5_scope_clicked` and the
        # scope-popover anchoring keep their existing contract.
        self.visual_scope_toggle = AoiSegmentedPillToggle(
            self,
            items=(("all", "全部被试"), ("selected", "选中被试"), ("custom", "自定义运行")),
            width=PAGE5_INSPECTOR_WIDTH - 24,
        )
        self.visual_scope_group = self.visual_scope_toggle.button_group
        for scope_button in self.visual_scope_group.buttons():
            scope_button.clicked.connect(
                lambda _checked=False, btn=scope_button: self._on_page5_scope_clicked(
                    self.visual_scope_group.id(btn)
                )
            )
        self.visual_scope_toggle.set_mode("custom", animated=False)
        self.visual_scope_toggle.hide()
        self.visual_scope_layout = self.visual_scope_toggle
        self._page5_operation_card = group
        group_layout.addWidget(self.visual_scope_toggle)

        self.visual_parameters_btn = QPushButton("参数设置")
        self.visual_parameters_btn.setObjectName("eventPage5ParameterButton")
        self.visual_parameters_btn.setFixedHeight(34)
        self.visual_parameters_btn.setToolTip("打开事件检测参数设置")
        self.visual_parameters_btn.clicked.connect(self._show_page5_settings_dialog)
        group_layout.addWidget(self.visual_parameters_btn)

        self.visual_run_btn = RecordingBatchRunButton(
            "运行事件检测",
            group,
            object_name="eventPage5RunButton",
        )
        self.visual_run_btn.setFixedHeight(PAGE5_HEIGHT_BTN_PRIMARY)
        self.visual_run_btn.runRequested.connect(self.start_btn.click)
        self.visual_run_btn.selectionChanged.connect(self._on_visual_batch_selection_changed)
        group_layout.addWidget(self.visual_run_btn)

        self.visual_run_status = _Page5StatusBadge("Ready")
        group_layout.addWidget(self.visual_run_status)
        column.addWidget(group)

        # Statistics card shares the timeline card's warm-paper treatment and
        # owns its own header row plus the two diagnostic charts.
        self.event_page5_stats = _Page5StatisticsPanel()
        self.event_page5_stats.setMinimumHeight(300)
        self._apply_page5_shadow(self.event_page5_stats)
        column.addWidget(self.event_page5_stats, 1)

        # Keep the compatibility action available to existing integrations,
        # but remove the old lower-right button stack from the visible card.
        self.visual_continue_btn = QPushButton("进入 AOI 分析  →", card)
        self.visual_continue_btn.setObjectName("eventPage5SecondaryAction")
        self.visual_continue_btn.setEnabled(False)
        self.visual_continue_btn.hide()
        self.visual_continue_btn.clicked.connect(self.continue_to_preview_requested.emit)
        return card

    def _update_page5_viewport_metrics(self, *, force: bool = False) -> None:
        """Fit the Golden Page grid inside the viewport without scrolling.

        The full vertical budget is the 12 px content inset plus the shadow
        gutter below the cards; both are subtracted so the workspace always
        ends flush with the viewport bottom instead of overflowing by 24 px.
        Only windows shorter than the compression floor fall back to scroll.
        """
        viewport_height = self.scroll.viewport().height()
        if viewport_height <= 0:
            return

        workspace_height = max(
            PAGE5_WORKSPACE_MIN_HEIGHT,
            viewport_height - 12 - _PAGE5_SHADOW_GUTTER,
        )
        header_height = PAGE5_HEIGHT_HEADER
        header_gap = PAGE5_HEADER_GAP
        # Timeline targets ~22% of the workspace but never below the 184 px
        # its ruler + three lanes + marker band need to stay fully visible.
        timeline_height = min(196, max(184, round(workspace_height * 0.22)))
        timeline_gap = PAGE5_TIMELINE_GAP
        top_row_height = workspace_height - timeline_height - timeline_gap
        video_height = top_row_height - header_height - header_gap
        # Card margins (8+6), one 40 px toolbar, one 40 px control bar, two
        # 4 px gaps, and the 2 px border are the fixed video-card overhead.
        canvas_height = max(200, video_height - 104)
        content_height = 12 + workspace_height + _PAGE5_SHADOW_GUTTER
        vertical_policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if content_height > viewport_height
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        if self.scroll.verticalScrollBarPolicy() != vertical_policy:
            self.scroll.setVerticalScrollBarPolicy(vertical_policy)
        metrics = (
            workspace_height,
            header_height,
            header_gap,
            timeline_height,
            timeline_gap,
            top_row_height,
            video_height,
            canvas_height,
        )
        if not force and metrics == self._last_page5_viewport_metrics:
            return
        self._last_page5_viewport_metrics = metrics

        shadowed_workspace_height = workspace_height + _PAGE5_SHADOW_GUTTER
        self._page5_workspace.setFixedHeight(shadowed_workspace_height)
        self._page5_recordings_card.setFixedHeight(top_row_height)
        self._page5_center_column.setFixedHeight(top_row_height)
        self._page5_controls_card.setFixedHeight(shadowed_workspace_height)
        self._page5_center_header.setFixedHeight(header_height)
        self._page5_header_gap.setFixedHeight(header_gap)
        self._page5_video_card.setFixedHeight(video_height)
        self.event_video_canvas.setFixedHeight(canvas_height)
        self._page5_timeline_card.setFixedHeight(timeline_height)
        self._resize_visible_recording_rows()

    def _show_page5_settings_dialog(self) -> None:
        """Expose the existing parameter widgets without duplicating their state."""
        dialog = QDialog(self)
        dialog.setObjectName("eventPage5SettingsDialog")
        dialog.setWindowTitle("事件检测参数")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(4)
        layout.addWidget(QLabel("事件检测参数", objectName="eventPage5DialogTitle"))
        layout.addWidget(QLabel("这里复用同一组后端绑定控件；页面主视图只负责展示当前分析状态。", objectName="eventPage5DialogHint"))
        self._legacy_content_layout.removeWidget(self.configuration_card)
        self.configuration_card.setParent(dialog)
        self.configuration_card.show()
        layout.addSpacing(6)
        layout.addWidget(self.configuration_card)
        # Size to content: a fixed tall dialog hands the spare height to labels.
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetMinimumSize)
        dialog.resize(760, dialog.sizeHint().height())

        def restore() -> None:
            self.configuration_card.setParent(self._legacy_controls)
            self._legacy_content_layout.addWidget(self.configuration_card)
            self.configuration_card.hide()

        dialog.finished.connect(lambda _result: restore())
        dialog.exec()

    def _populate_visual_recordings(
        self,
        items: list[Any],
        *,
        activate_event_source: bool = False,
    ) -> None:
        """Populate the visible browser without forcing an overlay reload.

        The browser is also used for the early, lightweight recording-choice
        payload.  A programmatic selection must not behave like an operator
        click: the normal context loader will publish gaze/events separately.
        """
        self._visual_recording_items = list(items)
        selected = self._visual_recording_id or self._current_recording_id or (
            str(getattr(items[0], "recording_id", "")) if items else ""
        )
        selected_index = next(
            (
                index
                for index, item in enumerate(items)
                if str(getattr(item, "recording_id", "")) == selected
            ),
            0 if items else -1,
        )
        if selected_index >= 0:
            # Preserve the former list behaviour: when a refreshed payload
            # does not contain the previously selected recording, make its
            # first entry the new local selection instead of retaining an
            # invalid id that would reject the next scene-video update.
            selected = str(getattr(items[selected_index], "recording_id", ""))
            self._visual_recording_id = selected
            self._current_recording_id = selected
            self._inspected_recording_id = selected
            self._visual_recording_page = selected_index // self.RECORDINGS_PER_PAGE
        self._render_visual_recording_page(
            activate_event_source=activate_event_source,
        )

    def _recording_row_height(self) -> int:
        """Use the same row density as the sibling recording browsers."""
        return self._page5_recordings_card._recording_row_height()

    def _resize_visible_recording_rows(self) -> None:
        if not hasattr(self, "visual_recording_list"):
            return
        row_height = self._recording_row_height()
        for index in range(self.visual_recording_list.count()):
            item = self.visual_recording_list.item(index)
            row = self.visual_recording_list.itemWidget(item)
            item.setSizeHint(QSize(0, row_height))
            if isinstance(row, _Page5RecordingRow):
                row.setFixedHeight(row_height)

    def _render_visual_recording_page(
        self,
        *,
        activate_event_source: bool,
        update_event_selector: bool = True,
    ) -> None:
        items = self._visual_recording_items
        total_pages = max(1, (len(items) + self.RECORDINGS_PER_PAGE - 1) // self.RECORDINGS_PER_PAGE)
        self._visual_recording_page = max(0, min(self._visual_recording_page, total_pages - 1))
        start = self._visual_recording_page * self.RECORDINGS_PER_PAGE
        page_items = items[start : start + self.RECORDINGS_PER_PAGE]
        self.visual_recording_list.blockSignals(True)
        row_height = self._recording_row_height()
        target_count = len(page_items)
        # 1. Update existing items and add new ones if needed
        for i, item in enumerate(page_items):
            recording_id = str(getattr(item, "recording_id", ""))
            subject = self._display_subject(item)
            ready = bool(
                getattr(item, "is_ready", getattr(item, "video_available", False))
            )
            gaze_available = bool(
                getattr(
                    item,
                    "gaze_available",
                    getattr(item, "event_run_available", False),
                )
            )
            gaze = "Gaze Event: 有" if gaze_available else "Gaze Event: 无"
            tooltip = f"{subject} · {recording_id}"

            if i < self.visual_recording_list.count():
                list_item = self.visual_recording_list.item(i)
                list_item.setData(Qt.ItemDataRole.UserRole, recording_id)
                list_item.setToolTip(tooltip)
                list_item.setSizeHint(QSize(0, row_height))
                row = self.visual_recording_list.itemWidget(list_item)
                if isinstance(row, _Page5RecordingRow):
                    row.update_data(subject, gaze, ready)
                    row.setToolTip(tooltip)
                    row.setFixedHeight(row_height)
                else:
                    new_row = _Page5RecordingRow(subject, gaze, ready)
                    new_row.setFixedHeight(row_height)
                    new_row.setToolTip(tooltip)
                    self.visual_recording_list.setItemWidget(list_item, new_row)
            else:
                list_item = QListWidgetItem(self.visual_recording_list)
                list_item.setData(Qt.ItemDataRole.UserRole, recording_id)
                list_item.setToolTip(tooltip)
                list_item.setSizeHint(QSize(0, row_height))
                row = _Page5RecordingRow(subject, gaze, ready)
                row.setFixedHeight(row_height)
                row.setToolTip(tooltip)
                self.visual_recording_list.setItemWidget(list_item, row)

        # 2. Trim excess items from the end
        while self.visual_recording_list.count() > target_count:
            last_idx = self.visual_recording_list.count() - 1
            last_item = self.visual_recording_list.item(last_idx)
            self.visual_recording_list.removeItemWidget(last_item)
            taken = self.visual_recording_list.takeItem(last_idx)
            del taken
        selected = self._visual_recording_id or self._current_recording_id or (
            str(getattr(items[0], "recording_id", "")) if items else ""
        )
        index = next(
            (
                row
                for row in range(self.visual_recording_list.count())
                if str(
                    self.visual_recording_list.item(row).data(Qt.ItemDataRole.UserRole)
                    or ""
                ) == selected
            ),
            -1,
        )
        if index >= 0:
            self.visual_recording_list.setCurrentRow(index)
            selected_item = page_items[index]
            selected_id = str(getattr(selected_item, "recording_id", ""))
            self._visual_recording_id = selected_id
            self._current_recording_id = selected_id
            self._inspected_recording_id = selected_id
            self.visual_gaze_status.setText(
                "Gaze Event: 有"
                if getattr(
                    selected_item,
                    "gaze_available",
                    getattr(selected_item, "event_run_available", False),
                )
                else "Gaze Event: 无"
            )
        else:
            self.visual_recording_list.setCurrentRow(-1)
        # The left browser owns recording selection; the header selector owns
        # event-source selection and is rebuilt from the recording's run cache.
        self.visual_recording_list.blockSignals(False)
        self._sync_visual_recording_rows()
        self.visual_recording_page_label.setText(f"{self._visual_recording_page + 1} / {total_pages}")
        show_pager = total_pages > 1
        self.visual_recording_prev_btn.setVisible(show_pager)
        self.visual_recording_next_btn.setVisible(show_pager)
        self.visual_recording_prev_btn.setEnabled(self._visual_recording_page > 0)
        self.visual_recording_next_btn.setEnabled(self._visual_recording_page < total_pages - 1)
        if not update_event_selector:
            return
        selected_recording = (self._visual_recording_id or selected) if items else None
        if activate_event_source:
            self._populate_visual_event_options(
                selected_recording,
                preserve_selection=False,
            )
        else:
            # Show the default source immediately, but reserve actual event
            # reads for the normal context loader or an explicit selection.
            self.visual_event_combo.blockSignals(True)
            self.visual_event_combo.clear()
            if selected_recording:
                self.visual_event_combo.addItem("原厂 Event", NATIVE_EVENT_RUN_ID)
                self._visual_event_run_id = NATIVE_EVENT_RUN_ID
            else:
                self._visual_event_run_id = None
            self.visual_event_combo.blockSignals(False)

    def _change_visual_recording_page(self, delta: int) -> None:
        total_pages = max(
            1,
            (len(self._visual_recording_items) + self.RECORDINGS_PER_PAGE - 1)
            // self.RECORDINGS_PER_PAGE,
        )
        next_page = max(0, min(total_pages - 1, self._visual_recording_page + delta))
        if next_page == self._visual_recording_page:
            return
        self._visual_recording_page = next_page
        # Pagination is display-only; it must not re-open scene video or
        # query event overlays for the already selected recording.
        self._render_visual_recording_page(
            activate_event_source=False,
            update_event_selector=False,
        )

    @staticmethod
    def _is_native_event_run(run: EventRunDetailView) -> bool:
        mode = getattr(run, "source_mode", None)
        mode = getattr(mode, "value", mode)
        algorithm_id = str(getattr(run, "algorithm_id", "") or "").casefold()
        return mode == EventSourceMode.DEVICE_NATIVE.value or algorithm_id in {
            "vendor",
            "vendor_events",
        }

    def _visual_event_runs(self, recording_id: str | None) -> list[EventRunDetailView]:
        if not recording_id:
            return []
        return list(self._visual_runs_by_recording.get(recording_id, ()))

    def _native_event_run(self, recording_id: str | None) -> EventRunDetailView | None:
        return next(
            (
                run
                for run in self._visual_event_runs(recording_id)
                if self._is_native_event_run(run)
                and str(getattr(run, "status", "completed")).casefold()
                in {"completed", "succeeded"}
            ),
            None,
        )

    def _populate_visual_event_options(
        self,
        recording_id: str | None,
        *,
        preserve_selection: bool,
        activate_selection: bool = True,
    ) -> None:
        """Show native Event first, followed by completed local event runs."""
        if not hasattr(self, "visual_event_combo"):
            return
        if not recording_id:
            self.visual_event_combo.blockSignals(True)
            self.visual_event_combo.clear()
            self.visual_event_combo.blockSignals(False)
            self._visual_event_run_id = None
            return
        if preserve_selection:
            previous = self._visual_event_run_id
        else:
            # Each recording remembers its last chosen event source; a
            # recording switch restores it and falls back to the native
            # entry when nothing was stored.
            previous = self._visual_source_preferences.get(recording_id)
        runs = [
            run
            for run in self._visual_event_runs(recording_id)
            if not self._is_native_event_run(run)
            and str(getattr(run, "status", "completed")).casefold()
            in {"completed", "succeeded"}
        ]
        self.visual_event_combo.blockSignals(True)
        self.visual_event_combo.clear()
        self.visual_event_combo.addItem("原厂 Event", NATIVE_EVENT_RUN_ID)
        self.visual_event_combo.setItemData(
            0,
            "使用导入 recording 中的设备/厂商原始事件。",
            Qt.ItemDataRole.ToolTipRole,
        )
        for index, run in enumerate(runs, start=1):
            created = str(getattr(run, "created_at_utc", "") or "")[:19]
            algorithm = str(getattr(run, "algorithm_id", "") or "event")
            self.visual_event_combo.addItem(
                f"本地 Run · {algorithm} · {created}",
                run.event_run_id,
            )
            self.visual_event_combo.setItemData(
                index,
                f"事件结果 {run.event_run_id} · {run.total_events:,} events",
                Qt.ItemDataRole.ToolTipRole,
            )

        target = self.visual_event_combo.findData(previous)
        if target < 0:
            target = 0
        next_selection = str(
            self.visual_event_combo.itemData(target) or ""
        )
        self.visual_event_combo.setCurrentIndex(target)
        self.visual_event_combo.blockSignals(False)
        if activate_selection and (next_selection != previous or not preserve_selection):
            self._on_visual_event_changed(target)

    def _sync_visual_recording_rows(self) -> None:
        current = self.visual_recording_list.currentRow()
        for index in range(self.visual_recording_list.count()):
            item = self.visual_recording_list.item(index)
            row = self.visual_recording_list.itemWidget(item)
            if isinstance(row, _Page5RecordingRow):
                row.set_active(index == current)

    def select_recording(self, recording_id: str) -> None:
        """Public alias to select a recording across Analysis pages."""
        self.select_visual_recording(recording_id)

    def select_visual_recording(self, recording_id: str, force: bool = False) -> None:
        """Select a recording by its recording_id string and trigger scene/QA loads."""
        target = str(recording_id or "").strip()
        if not target:
            return
        same_recording = (target == getattr(self, "_visual_recording_id", None))
        self._visual_recording_id = target
        self._current_recording_id = target
        self._inspected_recording_id = target
        if hasattr(self, "visual_recording_list"):
            self.visual_recording_list.blockSignals(True)
            for row in range(self.visual_recording_list.count()):
                item = self.visual_recording_list.item(row)
                if str(item.data(Qt.ItemDataRole.UserRole) or "") == target:
                    self.visual_recording_list.setCurrentRow(row)
                    break
            self.visual_recording_list.blockSignals(False)
        self._sync_visual_recording_rows()
        if same_recording and not force:
            return
        self._populate_visual_event_options(
            target,
            preserve_selection=False,
            activate_selection=False,
        )
        self._sync_visual_recording_rows()
        selected = next((x for x in self._eligibility_items if str(getattr(x, "recording_id", "")) == target), None)
        if hasattr(self, "visual_gaze_status"):
            self.visual_gaze_status.setText(
                "Gaze Event: 有" if selected is not None and getattr(selected, "gaze_available", False) else "Gaze Event: 无"
            )
        self.begin_scene_recording_load(target)
        self.scene_recording_selected.emit(target)
        if hasattr(self, "visual_event_combo"):
            self._on_visual_event_changed(self.visual_event_combo.currentIndex())

    def _on_visual_recording_changed(self, row_index: int) -> None:
        if row_index < 0 or row_index >= self.visual_recording_list.count():
            return
        item = self.visual_recording_list.item(row_index)
        recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self.select_visual_recording(recording_id, force=True)

    def _on_visual_combo_changed(self, index: int) -> None:
        self._on_visual_event_changed(index)

    def _sync_visual_event_selection(self, run: EventRunDetailView) -> None:
        """Reflect a result-workspace run selection in the video selector."""
        recording_id = self._recording_id_for_run(run)
        if recording_id != self._visual_recording_id:
            return
        index = self.visual_event_combo.findData(run.event_run_id)
        if index < 0:
            return
        self._visual_event_run_id = run.event_run_id
        self._visual_source_preferences[recording_id] = run.event_run_id
        self.visual_event_combo.blockSignals(True)
        self.visual_event_combo.setCurrentIndex(index)
        self.visual_event_combo.blockSignals(False)

    def _on_visual_event_changed(self, index: int) -> None:
        if index < 0 or index >= self.visual_event_combo.count():
            return
        selection_id = str(self.visual_event_combo.itemData(index) or "")
        recording_id = self._visual_recording_id or self._current_recording_id
        project_id = getattr(self, "_current_project_id", None)
        if not selection_id or not recording_id:
            return
        self._visual_event_run_id = selection_id
        if recording_id:
            self._visual_source_preferences[recording_id] = selection_id
        if selection_id == NATIVE_EVENT_RUN_ID:
            # Native Event is a first-class source, not a fallback to an
            # optional materialized run.  Load both its playback events and
            # canonical vendor QA so every recording can show fixation and
            # main-sequence diagnostics immediately after selection.  The
            # player and the loading status are owned by
            # begin_event_source_load, which runs only when the request is
            # accepted; a deduplicated request must leave the current
            # picture and status untouched.
            if project_id:
                self.event_overlay_requested.emit(
                    project_id,
                    recording_id,
                    NATIVE_EVENT_RUN_ID,
                )
                self.qa_requested.emit(
                    project_id,
                    recording_id,
                    NATIVE_EVENT_RUN_ID,
                )
            else:
                self.visual_run_status.setText("原厂 Event · 正在加载")
            return

        run = next(
            (
                item
                for item in self._visual_event_runs(recording_id)
                if item.event_run_id == selection_id
            ),
            None,
        )
        if run is not None:
            self._activate_run(run, sync_visual=False)

    @staticmethod
    def _display_subject(item: Any) -> str:
        """Use the imported participant/folder label in visible selectors."""
        subject = str(getattr(item, "subject_id", "") or "").strip()
        if not subject:
            subject = str(getattr(item, "display_label", "") or "").strip()
        recording_id = str(getattr(item, "recording_id", "") or "").strip()
        return subject or recording_id or "—"

    def _on_visual_algorithm_changed(self, index: int) -> None:
        if index < 0 or not self.visual_alg_combo.isEnabled():
            return
        selected = self.visual_alg_combo.itemData(index)
        if selected == EventSourceMode.DEVICE_NATIVE:
            native_index = self.source_mode_combo.findData(EventSourceMode.DEVICE_NATIVE)
            if native_index >= 0 and self.source_mode_combo.currentIndex() != native_index:
                self.source_mode_combo.setCurrentIndex(native_index)
            return

        recompute_index = self.source_mode_combo.findData(EventSourceMode.RECOMPUTE)
        if recompute_index >= 0 and self.source_mode_combo.currentIndex() != recompute_index:
            self.source_mode_combo.setCurrentIndex(recompute_index)
        algorithm_index = self.alg_combo.findData(selected)
        if algorithm_index >= 0 and self.alg_combo.currentIndex() != algorithm_index:
            self.alg_combo.setCurrentIndex(algorithm_index)

    def _sync_visual_algorithm_from_model(self, *_args) -> None:
        if not hasattr(self, "visual_alg_combo"):
            return
        self.visual_alg_combo.blockSignals(True)
        self.visual_alg_combo.clear()
        self.visual_alg_combo.addItem(
            "原始事件（厂商 Event）",
            EventSourceMode.DEVICE_NATIVE,
        )
        self.visual_alg_combo.setItemData(
            0,
            "使用设备/厂商已经写入的 event，不重新计算 gaze 事件。",
            Qt.ItemDataRole.ToolTipRole,
        )
        for index in range(self.alg_combo.count()):
            visual_index = self.visual_alg_combo.count()
            self.visual_alg_combo.addItem(
                self.alg_combo.itemText(index), self.alg_combo.itemData(index)
            )
            self.visual_alg_combo.setItemData(
                visual_index,
                self.alg_combo.itemData(index),
                Qt.ItemDataRole.ToolTipRole,
            )

        native_mode = self.source_mode_combo.currentData() == EventSourceMode.DEVICE_NATIVE
        if native_mode:
            self.visual_alg_combo.setCurrentIndex(0)
        elif self.alg_combo.count() == 0:
            self.visual_alg_combo.addItem("暂无可用算法", None)
            empty_item = self.visual_alg_combo.model().item(self.visual_alg_combo.count() - 1)
            if empty_item is not None:
                empty_item.setEnabled(False)
            self.visual_alg_combo.setCurrentIndex(1)
        else:
            current_algorithm = self.alg_combo.currentData()
            current_index = self.visual_alg_combo.findData(current_algorithm)
            if current_index >= 1:
                self.visual_alg_combo.setCurrentIndex(current_index)
            else:
                self.visual_alg_combo.setCurrentIndex(0)
        self.visual_alg_combo.setEnabled(
            self._active_task_id is None and self.source_mode_combo.isEnabled()
        )
        self.visual_alg_combo.blockSignals(False)

    def _on_page5_scope_clicked(self, scope: int) -> None:
        if scope == 0:
            self._select_all_scope_recordings()
        elif scope == 1:
            self._clear_scope_recordings()
            current = self.visual_recording_list.currentItem()
            if current is not None:
                current_id = str(current.data(Qt.ItemDataRole.UserRole) or "")
                self._checked_recording_ids.add(current_id)
                row = self.scope_recordings_table.findItems(current_id, Qt.MatchFlag.MatchExactly)
                if row:
                    source_row = row[0].row()
                    item = self.scope_recordings_table.item(source_row, 0)
                    if item is not None:
                        item.setCheckState(Qt.CheckState.Checked)
        else:
            self._show_scope_popover()
        self._update_scope_summary()
        self._sync_visual_controls()

    def _show_scope_popover(self) -> None:
        popup = getattr(self, "_scope_popover", None)
        if popup is None:
            popup = QFrame(self, Qt.WindowType.Popup)
            popup.setObjectName("eventPage5ScopePopover")
            popup.setFixedWidth(184)
            popup_layout = QVBoxLayout(popup)
            popup_layout.setContentsMargins(12, 10, 12, 10)
            popup_layout.setSpacing(6)
            popup_layout.addWidget(QLabel("选择运行被试", objectName="eventPage5PopoverTitle"))
            self._scope_popover_checks: list[QCheckBox] = []
            for item in self._eligibility_items:
                recording_id = str(getattr(item, "recording_id", ""))
                check = QCheckBox(self._display_subject(item))
                check.setToolTip(recording_id)
                check.setChecked(recording_id in self._checked_recording_ids)
                check.toggled.connect(
                    lambda checked, rid=recording_id: self._toggle_visual_scope_recording(rid, checked)
                )
                popup_layout.addWidget(check)
                self._scope_popover_checks.append(check)
            close = QPushButton("完成")
            close.setObjectName("eventPage5PopoverConfirm")
            close.clicked.connect(popup.close)
            popup_layout.addWidget(close)
            self._scope_popover = popup
        popup.adjustSize()
        button = self.visual_scope_group.button(2)
        popup.move(button.mapToGlobal(QPointF(0, button.height()).toPoint()))
        popup.show()

    def _toggle_visual_scope_recording(self, recording_id: str, checked: bool) -> None:
        item = next((self.scope_recordings_table.item(row, 0) for row in range(self.scope_recordings_table.rowCount()) if self.scope_recordings_table.item(row, 0) and self.scope_recordings_table.item(row, 0).data(Qt.ItemDataRole.UserRole) == recording_id), None)
        if item is not None and item.flags() & Qt.ItemFlag.ItemIsEnabled:
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._update_scope_summary()

    def _toggle_event_playback(self) -> None:
        if self._scene_playback_state == PlaybackState.PLAYING:
            self.pause_requested.emit()
        else:
            self.play_requested.emit()

    def _on_event_overlay_toggled(self, _checked: bool = False) -> None:
        self._apply_event_video_overlays()

    def _on_page5_seek_changed(self, value: int) -> None:
        # ``set_scene_frame_presentation`` synchronizes this slider from an
        # already decoded frame.  Do not round that frame's precise timestamp
        # back through the slider's 0–1000 display range.
        if self._event_seek_sync:
            return
        source = self._scene_source
        if source is None or source.duration_us <= 0:
            self._update_event_progress_labels()
            self.event_timeline_board.set_playhead(None)
            self._update_page5_timeline_current(None)
            return
        timestamp_us = int(source.duration_us * max(0, min(1000, value)) / 1000)
        frame_index = round(
            max(0, min(1000, value)) * max(0, source.total_frames - 1) / 1000
        )
        self._update_event_progress_labels(timestamp_us, frame_index)
        self.event_timeline_board.set_playhead(timestamp_us)
        self._follow_event_timeline_playhead(
            self.event_timeline_board.x_for_timestamp(timestamp_us)
        )

    def _on_event_time_frame_toggled(self, show_frames: bool) -> None:
        """Switch only the local progress-label representation."""
        self._event_time_display_mode = "frame" if show_frames else "time"
        self.event_time_frame_btn.setText("帧数" if show_frames else "时间")
        self._update_event_progress_labels()

    def _update_event_progress_labels(
        self,
        timestamp_us: int | None = None,
        frame_index: int | None = None,
    ) -> None:
        """Render the seek endpoints as time or frame counts without I/O."""
        source = self._scene_source
        if timestamp_us is None:
            timestamp_us = self._event_current_timestamp_us
        if frame_index is None:
            frame_index = self._event_current_frame_index
        self._event_current_timestamp_us = max(0, int(timestamp_us))
        self._event_current_frame_index = max(0, int(frame_index))
        if self._event_time_display_mode == "frame":
            total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
            current = min(self._event_current_frame_index + 1, total_frames) if total_frames else 0
            self.event_time_lbl.setText(str(current))
            self.event_duration_lbl.setText(str(total_frames))
            return
        self.event_time_lbl.setText(self._format_time_us(self._event_current_timestamp_us))
        duration_us = int(getattr(source, "duration_us", 0) or 0)
        self.event_duration_lbl.setText(self._format_time_us(duration_us))

    def _seek_page5_frame(self) -> None:
        source = self._scene_source
        if source is None or source.total_frames <= 0:
            return
        frame_index = round(
            max(0, min(1000, self.event_seek_slider.value()))
            * max(0, source.total_frames - 1)
            / 1000
        )
        self.seek_frame_requested.emit(frame_index)

    def _on_page5_timeline_seek(self, frame_idx: int) -> None:
        source = self._scene_source
        if source is None or source.total_frames <= 0:
            return
        total_frames = max(1, source.total_frames)
        clamped_frame = max(0, min(total_frames - 1, int(frame_idx)))
        slider_value = (
            round(clamped_frame * 1000 / (total_frames - 1))
            if total_frames > 1
            else 0
        )
        self._event_seek_sync = True
        try:
            self.event_seek_slider.setValue(slider_value)
        finally:
            self._event_seek_sync = False
        duration_us = int(getattr(source, "duration_us", 0) or 0)
        if duration_us <= 0:
            duration_us = max(
                1,
                self.event_timeline_board.time_range_us[1]
                - self.event_timeline_board.time_range_us[0],
            )
        timestamp_us = (
            round(clamped_frame * duration_us / (total_frames - 1))
            if total_frames > 1
            else 0
        )
        self._update_event_progress_labels(timestamp_us, clamped_frame)
        self.event_timeline_board.set_playhead(timestamp_us)
        self._follow_event_timeline_playhead(
            self.event_timeline_board.x_for_timestamp(timestamp_us)
        )
        self.seek_frame_requested.emit(clamped_frame)

    @staticmethod
    def _format_time_us(timestamp_us: int) -> str:
        # Kept off the shared widgets.time_format formatter on purpose: this
        # site formats the millisecond field from a float (`:03.0f`), so it
        # rounds instead of truncating and can emit a four-digit "1000" field
        # in the last half-millisecond of a second. Consolidating would change
        # current output; fixing the rounding is out of scope for this cleanup.
        total_ms = max(0, int(timestamp_us)) / 1000.0
        total_seconds = int(total_ms // 1000)
        milliseconds = total_ms - total_seconds * 1000
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03.0f}"

    def _follow_event_timeline_playhead(self, target_x: int | None = None) -> None:
        """Keep the event timeline playhead in view during playback and seeking."""
        scroll = getattr(self, "event_timeline_scroll", None)
        board = getattr(self, "event_timeline_board", None)
        if scroll is None or board is None:
            return
        if target_x is None:
            playhead_us = getattr(board, "_playhead_us", None)
            if playhead_us is None:
                return
            target_x = board.x_for_timestamp(playhead_us)

        if self._scene_playback_state == PlaybackState.PLAYING:
            bar = scroll.horizontalScrollBar()
            if bar.maximum() > 0:
                vw = max(1, scroll.viewport().width())
                left_safe = bar.value() + vw * 0.15
                right_safe = bar.value() + vw * 0.85
                if target_x < left_safe or target_x > right_safe:
                    scroll.follow_x(target_x)
        else:
            scroll.follow_x(target_x)

    def set_scene_video_source(self, source: SceneVideoDescriptorView | None) -> None:
        """Render the selected recording's scene-video metadata."""
        if (
            source is not None
            and getattr(source, "analysis_source_id", "original_scene") != "original_scene"
        ):
            return
        expected_recording_id = self._visual_recording_id or self._current_recording_id
        if (
            source is not None
            and expected_recording_id
            and source.recording_id != expected_recording_id
        ):
            return
        if source is not self._scene_source:
            self._playback_shadow_controller.restore()
        self._scene_source = source
        self._scene_frame_time_ms = 0.0
        self.event_timeline_board.set_source(source)
        if source is None:
            self.event_timeline_board.set_frame_timeline(None)
        self._refresh_event_timeline()
        self.event_seek_slider.blockSignals(True)
        self.event_seek_slider.setValue(0)
        self.event_seek_slider.blockSignals(False)
        self.event_video_canvas.clear_frame()
        if source is None or not getattr(source, "video_available", False):
            reason = getattr(source, "unavailable_reason", None) if source is not None else None
            self.event_video_canvas.set_placeholder(reason or "Scene video preview unavailable")
            self._update_event_progress_labels(0, 0)
            self.event_video_state_lbl.setText("视频不可用")
            self.event_timeline_board.set_playhead(None)
            self._update_page5_timeline_current(None)
            self._set_event_playback_controls_enabled(False)
            return
        self.event_video_canvas.set_placeholder(
            f"Loading {getattr(source, 'file_name', '') or 'scene video'}…"
        )
        self._update_event_progress_labels(0, 0)
        self.event_seek_slider.setEnabled(source.total_frames > 0)
        self.event_timeline_board.set_playhead(0)
        self._follow_event_timeline_playhead(0)
        self.event_video_state_lbl.setText("视频已加载")
        self._set_event_playback_controls_enabled(
            self._scene_playback_state not in {PlaybackState.LOADING, PlaybackState.ERROR}
        )

    def set_scene_frame_timeline(self, timeline: VideoFrameTimeline | None) -> None:
        """Apply the decoder's display-order media-time index to Page5."""
        self._scene_frame_timeline = timeline
        self.event_timeline_board.set_frame_timeline(timeline)
        if timeline is not None and self._scene_source is not None:
            self._update_event_progress_labels(
                self.event_timeline_board.playhead_us or 0,
                self._event_current_frame_index,
            )

    def begin_scene_recording_load(self, recording_id: str) -> None:
        """Clear prior-recording visuals before the shared decoder responds."""
        if recording_id != (self._visual_recording_id or self._current_recording_id):
            return
        self._playback_shadow_controller.restore()
        self._scene_source = None
        self._scene_frame_timeline = None
        self._scene_frame_time_ms = None
        self._scene_events = []
        self._scene_gaze_samples = []
        self._scene_gaze_timestamps = ()
        self._scene_event_frame_ranges = ()
        self._scene_event_frame_starts = ()
        self.event_video_canvas.clear_frame()
        self.event_video_canvas.set_placeholder("正在加载 Scene video…")
        self.event_video_state_lbl.setText("正在加载…")
        self.event_page5_stats.clear()
        self.event_timeline_board.clear()
        self.event_timeline_content.ruler.update()
        self.event_seek_slider.setValue(0)
        self._update_event_progress_labels(0, 0)
        self._set_event_playback_controls_enabled(False)

    def begin_event_source_load(
        self,
        project_id: str | None,
        recording_id: str | None,
        event_run_id: str | None,
    ) -> None:
        """Clear the player only when the load targets the visible source.

        Late or foreign responses (another project, recording, or event
        source) must never wipe the picture the user is currently watching.
        """
        current_project = getattr(self, "_current_project_id", None)
        current_recording = self._visual_recording_id or self._current_recording_id
        if (project_id, recording_id, event_run_id) != (
            current_project,
            current_recording,
            self._visual_event_run_id,
        ):
            return
        self._playback_shadow_controller.restore()
        self._scene_events = []
        self._cache_event_frame_ranges()
        self.event_page5_stats.clear()
        self.event_timeline_board.clear()
        self.event_timeline_content.ruler.update()
        self._apply_event_video_overlays()
        self.visual_run_status.setText("正在加载事件…")

    def set_event_playback_failed(
        self,
        project_id: str | None,
        recording_id: str | None,
        event_run_id: str | None,
    ) -> None:
        """Surface a playback failure only for the currently visible source."""
        current_project = getattr(self, "_current_project_id", None)
        current_recording = self._visual_recording_id or self._current_recording_id
        if (project_id, recording_id, event_run_id) != (
            current_project,
            current_recording,
            self._visual_event_run_id,
        ):
            return
        self.visual_run_status.setText("事件加载失败 · 可重试")

    def set_scene_frame_presentation(self, presentation: AoiFramePresentationView) -> None:
        """Paint a decoded scene frame and keep the Page5 controls in sync."""
        self._scene_frame_time_ms = presentation.frame_time_us / 1000.0
        self.event_video_canvas.set_frame(presentation.frame)
        slider_is_dragging = self.event_seek_slider.isSliderDown()
        if not slider_is_dragging:
            self._update_event_progress_labels(
                presentation.frame_time_us,
                presentation.frame.frame_index,
            )
        source = self._scene_source
        if source is not None and source.total_frames > 1 and not slider_is_dragging:
            self._event_seek_sync = True
            try:
                self.event_seek_slider.setValue(
                    round(presentation.frame.frame_index * 1000 / (source.total_frames - 1))
                )
            finally:
                self._event_seek_sync = False
        if not slider_is_dragging:
            self.event_timeline_board.set_playhead(presentation.frame_time_us)
            target_x = self.event_timeline_board.x_for_timestamp(
                presentation.frame_time_us
            )
            self._follow_event_timeline_playhead(target_x)
        self._apply_event_video_overlays(presentation.frame_time_us / 1000.0)

    def set_scene_playback_state(self, state: PlaybackState) -> None:
        self._scene_playback_state = state
        self._playback_shadow_controller.set_playing(state is PlaybackState.PLAYING)
        labels = {
            PlaybackState.EMPTY: "未加载视频",
            PlaybackState.LOADING: "正在加载…",
            PlaybackState.READY: "已暂停",
            PlaybackState.PAUSED: "已暂停",
            PlaybackState.PLAYING: "播放中",
            PlaybackState.SEEKING: "定位中…",
            PlaybackState.ENDED: "播放结束",
            PlaybackState.ERROR: "播放失败",
        }
        self.event_video_state_lbl.setText(labels.get(state, "未加载视频"))
        set_playback_icon(
            self.event_play_btn,
            "pause" if state == PlaybackState.PLAYING else "play",
            primary=True,
        )
        enabled = (
            self._scene_source is not None
            and getattr(self._scene_source, "video_available", False)
            and getattr(self._scene_source, "total_frames", 0) > 0
            and state not in {PlaybackState.EMPTY, PlaybackState.LOADING, PlaybackState.ERROR}
        )
        self._set_event_playback_controls_enabled(enabled)

    def set_scene_video_error(self, error: object) -> None:
        self._playback_shadow_controller.restore()
        message = getattr(error, "message", str(error))
        self.event_video_canvas.set_placeholder(message)
        self.event_video_state_lbl.setText("播放失败")
        self.event_seek_slider.setEnabled(False)
        self._set_event_playback_controls_enabled(False)

    def _set_event_playback_controls_enabled(self, enabled: bool) -> None:
        for button in (
            getattr(self, "event_jump_start_btn", None),
            getattr(self, "event_step_back_btn", None),
            getattr(self, "event_play_btn", None),
            getattr(self, "event_step_forward_btn", None),
            getattr(self, "event_jump_end_btn", None),
        ):
            if button is not None:
                button.setEnabled(bool(enabled))
        slider = getattr(self, "event_seek_slider", None)
        if slider is not None:
            slider.setEnabled(bool(enabled))
        speed_combo = getattr(self, "event_speed_combo", None)
        if speed_combo is not None:
            speed_combo.setEnabled(bool(enabled))

    def _on_event_speed_changed(self, text: str) -> None:
        try:
            factor = float(str(text).replace("×", "").replace("x", "").strip())
        except ValueError:
            factor = 1.0
        self.playback_rate_changed.emit(factor)

    def set_playback_rate(self, rate: float) -> None:
        text = f"{float(rate):.1f}×"
        index = self.event_speed_combo.findText(text)
        if index >= 0:
            self.event_speed_combo.setCurrentIndex(index)

    set_speed = set_playback_rate

    def _seek_event_video_end(self) -> None:
        source = getattr(self, "_scene_source", None)
        total_frames = int(getattr(source, "total_frames", 0) or 0)
        if total_frames > 0:
            self.seek_frame_requested.emit(total_frames - 1)

    def set_gaze_samples(
        self,
        samples: list[object],
        *,
        has_gaze_data: bool | None = None,
    ) -> None:
        timed_samples: list[tuple[float, object]] = []
        for sample in samples:
            try:
                timed_samples.append((float(getattr(sample, "timestamp_ms", 0.0)), sample))
            except (TypeError, ValueError):
                continue
        timed_samples.sort(key=lambda item: item[0])
        self._scene_gaze_timestamps = tuple(item[0] for item in timed_samples)
        self._scene_gaze_samples = [item[1] for item in timed_samples]
        self.visual_gaze_status.setText(
            "Gaze Event: 有"
            if (bool(self._scene_gaze_samples) if has_gaze_data is None else has_gaze_data)
            else "Gaze Event: 无"
        )
        self._apply_event_video_overlays()

    def set_events(self, events: list[object]) -> None:
        self._scene_events = list(events)
        self._cache_event_frame_ranges()
        self.event_page5_stats.set_events(self._scene_events)
        self._refresh_event_timeline()
        recording_id = self._visual_recording_id or self._current_recording_id
        if self._visual_event_run_id == NATIVE_EVENT_RUN_ID:
            has_local_completed_run = any(
                not self._is_native_event_run(run)
                and str(getattr(run, "status", "completed")).casefold()
                in {"completed", "succeeded"}
                for run in self._visual_event_runs(recording_id)
            )
            if not self._scene_events and has_local_completed_run:
                # The source identity stays on native Event; only guide the
                # user toward the existing local result.
                self.visual_run_status.setText(
                    "此记录没有可用的原厂事件；已有本地 IVT 结果，可切换来源"
                )
                self.visual_run_status.setToolTip(
                    "可在播放器上方“当前事件”选择器中切换到本地 IVT 结果。"
                )
            else:
                self.visual_run_status.setText(
                    f"原厂 Event · {len(self._scene_events):,} 个事件"
                )
                self.visual_run_status.setToolTip("")
        else:
            selected_run = next(
                (
                    run
                    for run in self._visual_event_runs(recording_id)
                    if run.event_run_id == self._visual_event_run_id
                ),
                None,
            )
            algorithm = str(
                getattr(selected_run, "algorithm_id", "") or "Event"
            )
            self.visual_run_status.setText(
                f"本地 Run · {algorithm} · {len(self._scene_events):,} 个事件"
            )
            self.visual_run_status.setToolTip(
                f"事件来源 {self._visual_event_run_id or '—'}"
            )
        self._apply_event_video_overlays()

    def _refresh_event_timeline(self) -> None:
        """Keep the visible timeline on the same event stream as the video."""
        board = getattr(self, "event_timeline_board", None)
        if board is None:
            return
        source = self._scene_source
        board.set_source(source)
        duration_us = int(getattr(source, "duration_us", 0) or 0) if source else 0
        board.set_events(
            self._scene_events,
            start_us=0,
            end_us=duration_us if duration_us > 0 else None,
        )
        # The range can change without a width change for short recordings;
        # repaint just the compact ruler, not the surrounding layout.
        self.event_timeline_content.ruler.update()

    def _apply_event_video_overlays(self, frame_time_ms: float | None = None) -> None:
        canvas = getattr(self, "event_video_canvas", None)
        if canvas is None:
            return
        show_gaze = self.event_show_gaze_btn.isChecked()
        show_trail = self.event_show_gaze_trail_btn.isChecked()
        canvas.set_show_gaze_trail(show_trail)
        canvas.set_overlay_options(
            show_mapping_mask=False,
            show_aoi_labels=False,
            show_gaze=show_gaze,
            # Event type remains available in the timeline and result plots,
            # but Page5's player must stay free of textual labels such as
            # ``saccade`` over the video frame.
            show_events=False,
            mask_opacity=0.0,
        )
        frame = canvas.current_frame
        if frame is None:
            canvas.set_gaze_overlay(None, None)
            canvas.set_gaze_trail(())
            canvas.set_event_overlay(None)
            return
        if frame_time_ms is None:
            frame_time_ms = self._scene_frame_time_ms
        if frame_time_ms is None:
            source = self._scene_source
            if self._scene_frame_timeline is not None:
                frame_time_ms = (
                    self._scene_frame_timeline.time_for_frame(frame.frame_index) or 0
                ) / 1000.0
            else:
                fps = float(getattr(source, "fps", 0.0) or 0.0)
                frame_time_ms = (frame.frame_index / fps * 1000.0) if 0 < fps <= 480 else 0.0

        def _extract_sample_point(sample: object | None) -> tuple[float | None, float | None, bool]:
            if sample is None:
                return None, None, True
            if hasattr(sample, "x_px") and getattr(sample, "x_px") is not None:
                x = getattr(sample, "x_px")
                y = getattr(sample, "y_px", None)
            elif hasattr(sample, "gaze_x") and getattr(sample, "gaze_x") is not None:
                x = getattr(sample, "gaze_x")
                y = getattr(sample, "gaze_y", None)
            elif hasattr(sample, "gaze_x_px") and getattr(sample, "gaze_x_px") is not None:
                x = getattr(sample, "gaze_x_px")
                y = getattr(sample, "gaze_y_px", None)
            elif isinstance(sample, dict):
                x = sample.get("gaze_x_px") or sample.get("x_px") or sample.get("gaze_x")
                y = sample.get("gaze_y_px") or sample.get("y_px") or sample.get("gaze_y")
            elif isinstance(sample, (tuple, list)) and len(sample) >= 2:
                x, y = sample[0], sample[1]
            else:
                x, y = None, None
            valid = bool(
                getattr(sample, "valid", True)
                if hasattr(sample, "valid")
                else getattr(sample, "gaze_valid", True)
            )
            return (float(x) if x is not None else None, float(y) if y is not None else None, valid)

        nearest = self._nearest_gaze_sample(float(frame_time_ms))
        if nearest is None:
            canvas.set_gaze_overlay(None, None)
        else:
            nx, ny, nvalid = _extract_sample_point(nearest)
            canvas.set_gaze_overlay(nx, ny, nvalid)
        start_index = bisect_left(
            self._scene_gaze_timestamps,
            float(frame_time_ms) - 500.0,
        )
        end_index = bisect_right(
            self._scene_gaze_timestamps,
            float(frame_time_ms),
        )
        trail: list[tuple[float, float]] = []
        for sample in self._scene_gaze_samples[start_index:end_index]:
            sx, sy, svalid = _extract_sample_point(sample)
            if sx is not None and sy is not None and svalid:
                trail.append((sx, sy))
        canvas.set_gaze_trail(trail[-24:])
        # Keep the renderer's event-label state clear as well as hidden.  The
        # event stream itself is unchanged and continues to drive the timeline
        # and diagnostics below the player.
        canvas.set_event_overlay(None)

    def _nearest_gaze_sample(self, frame_time_ms: float) -> object | None:
        """Return the nearest sample using the time index built at load time."""
        if not self._scene_gaze_samples:
            return None
        index = bisect_left(self._scene_gaze_timestamps, frame_time_ms)
        candidates = []
        if index < len(self._scene_gaze_samples):
            candidates.append(index)
        if index:
            candidates.append(index - 1)
        return min(
            (
                self._scene_gaze_samples[item]
                for item in candidates
                if abs(self._scene_gaze_timestamps[item] - frame_time_ms) <= 100.0
            ),
            key=lambda sample: abs(
                float(getattr(sample, "timestamp_ms", 0.0)) - frame_time_ms
            ),
            default=None,
        )

    def _cache_event_frame_ranges(self) -> None:
        ranges: list[tuple[int, int, str]] = []
        for event in self._scene_events:
            try:
                start = int(getattr(event, "start_frame", None))
                end = int(getattr(event, "end_frame", None))
            except (TypeError, ValueError):
                continue
            if end < start:
                continue
            ranges.append((start, end, str(getattr(event, "event_type", ""))))
        ranges.sort(key=lambda item: item[0])
        self._scene_event_frame_ranges = tuple(ranges)
        self._scene_event_frame_starts = tuple(item[0] for item in ranges)

    def _on_visual_batch_selection_changed(self, selected_ids: list[str]) -> None:
        selected_set = {str(rid) for rid in selected_ids if str(rid).strip()}
        self._user_cleared_scope = len(selected_set) == 0
        self._checked_recording_ids = set(selected_set)
        if hasattr(self, "scope_recordings_table"):
            self.scope_recordings_table.blockSignals(True)
            for row in range(self.scope_recordings_table.rowCount()):
                item = self.scope_recordings_table.item(row, 0)
                if item is None:
                    continue
                rid = str(item.data(Qt.ItemDataRole.UserRole) or "")
                can_check = bool(item.flags() & Qt.ItemFlag.ItemIsEnabled)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if (can_check and rid in selected_set)
                    else Qt.CheckState.Unchecked
                )
            self.scope_recordings_table.blockSignals(False)
        self._update_scope_summary()
        self._update_checks()

    def _sync_visual_controls(self) -> None:
        if not hasattr(self, "visual_run_btn"):
            return
        count = len(self._checked_recording_ids)
        busy = self._active_task_id is not None
        if not busy:
            self.visual_run_btn.set_selected_recording_ids(
                self._checked_recording_ids, emit_signal=False
            )
            self.visual_run_btn.setSelectionCount(count)
        self.visual_run_btn.setBusy(busy)
        disabled_reason = getattr(self, "_last_disabled_reason", "")
        self.visual_run_btn.setRunEnabled(self.start_btn.isEnabled(), disabled_reason)
        self.visual_run_btn.setText(f"运行事件检测 · {count} 条" if count else "运行事件检测")
        if self._active_task_id:
            self.visual_run_status.setText(self.status_lbl.text())
        elif hasattr(self, "status_lbl"):
            self.visual_run_status.setText(self.status_lbl.text())


    def _on_smoothing_toggled(self, _checked: bool) -> None:
        self._update_preprocessing_enabled()

    def _on_validity_toggled(self, _checked: bool) -> None:
        self._update_preprocessing_enabled()

    def _on_interpolation_toggled(self, _checked: bool) -> None:
        self._update_preprocessing_enabled()

    def _update_preprocessing_enabled(self) -> None:
        native_mode = self.source_mode_combo.currentData() == EventSourceMode.DEVICE_NATIVE
        running = self._active_task_id is not None
        editable = not native_mode and not running

        self.source_mode_combo.setEnabled(not running)
        self.alg_combo.setEnabled(not running and self.alg_combo.count() > 0)
        self.reset_btn.setEnabled(not running)
        self.save_draft_btn.setEnabled(not running)
        self.load_draft_btn.setEnabled(not running)
        self.scope_recordings_table.setEnabled(not running)
        self.scope_search.setEnabled(not running)
        self.scope_select_all_btn.setEnabled(not running)
        self.scope_clear_all_btn.setEnabled(not running)

        self.validity_cb.setEnabled(editable)
        self.smoothing_cb.setEnabled(editable)
        self.interpolation_cb.setEnabled(editable)

        self.smooth_combo.setEnabled(editable and self.smoothing_cb.isChecked())
        self.smooth_window_spin.setEnabled(editable and self.smoothing_cb.isChecked())
        self.filter_combo.setEnabled(editable and self.validity_cb.isChecked())
        self.interpolation_combo.setEnabled(editable and self.interpolation_cb.isChecked())
        self.interpolation_max_gap_spin.setEnabled(editable and self.interpolation_cb.isChecked())
        self._sync_visual_algorithm_from_model()
        self._sync_visual_controls()

    def _show_help_dialog(self) -> None:
        """Show the short, task-oriented help promised by the page header."""
        QMessageBox.information(
            self,
            "事件检测帮助",
            "先在第 1 步勾选包含 gaze 数据的 Recording，再在第 2 步配置预处理和事件算法。\n\n"
            "处理完成后，在第 4 步选择 Recording 与 Processing Run 查看时间线和统计图。"
            "导出范围会在第 5 步明确显示。",
        )

    def _toggle_advanced_parameters(self, expanded: bool) -> None:
        self.advanced_btn.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.advanced_parameters_container.setVisible(expanded)

    @staticmethod
    def _is_advanced_parameter(name: str, index: int) -> bool:
        """Keep the common detector fields visible and defer the rest."""
        lowered = name.casefold()
        advanced_tokens = ("advanced", "window", "amplitude", "saccade", "blink", "velocity")
        return index >= 2 or any(token in lowered for token in advanced_tokens)




    @staticmethod
    def _section_heading(number: int | str, title: str, description: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(12)
        badge = QLabel(str(number))
        badge.setObjectName("eventStepBadge")
        badge.setFixedSize(26, 26)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label = QLabel(title)
        title_label.setObjectName("eventSectionTitle")
        description_label = QLabel(description)
        description_label.setObjectName("eventSectionDescription")
        layout.addWidget(badge)
        layout.addWidget(title_label)
        layout.addWidget(description_label)
        layout.addStretch()
        return row

    @staticmethod
    def _preprocessing_row(
        layout: QVBoxLayout,
        title: str,
        enabled: QCheckBox,
        description: str,
        method: QWidget,
        value: QWidget | None = None,
    ) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("eventOptionTitle")
        title_label.setMinimumWidth(72)
        enabled.setAccessibleName(f"Enable {title}")
        row.addWidget(title_label)
        row.addWidget(enabled)
        if description:
            description_label = QLabel(description)
            description_label.setObjectName("eventOptionDescription")
            row.addWidget(description_label, 1)
        else:
            row.addStretch()
        method.setMinimumWidth(120)
        row.addWidget(method)
        if value is not None:
            value.setMinimumWidth(100)
            row.addWidget(value)
        layout.addLayout(row)

    def _build_scope_and_preview_row(self) -> None:
        scope_card = QFrame()
        scope_card.setObjectName("eventScopeCard")
        self.scope_card = scope_card
        layout = QVBoxLayout(scope_card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        layout.addWidget(self._section_heading("1", "选择处理数据", "选择要进行事件检测的 Recording。"))

        toolbar = QHBoxLayout()
        self.scope_search = QLineEdit()
        self.scope_search.setPlaceholderText("搜索被试或 Recording…")
        self.scope_search.setObjectName("eventScopeSearch")
        self.scope_search.textChanged.connect(self._filter_scope_rows)
        toolbar.addWidget(self.scope_search, 1)

        self.scope_select_ready_btn = QPushButton("全选可处理")
        self.scope_select_ready_btn.setObjectName("eventSecondaryButton")
        self.scope_select_ready_btn.setAccessibleName("Select all processable recordings")
        self.scope_select_ready_btn.clicked.connect(self._select_all_scope_recordings)
        self.scope_select_all_btn = self.scope_select_ready_btn
        toolbar.addWidget(self.scope_select_ready_btn)

        self.scope_clear_all_btn = QPushButton("清除选择")
        self.scope_clear_all_btn.setObjectName("eventTertiaryButton")
        self.scope_clear_all_btn.clicked.connect(self._clear_scope_recordings)
        toolbar.addWidget(self.scope_clear_all_btn)
        layout.addLayout(toolbar)

        self.scope_recordings_table = QTableWidget(0, 5)
        self.scope_recordings_table.setObjectName("eventScopeRecordingsTable")
        self.scope_recordings_table.setHorizontalHeaderLabels(
            ["选择", "被试 (Subject)", "Recording", "数据状态", "处理历史"]
        )
        self.scope_recordings_table.verticalHeader().hide()
        self.scope_recordings_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.scope_recordings_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.scope_recordings_table.setMinimumHeight(170)
        self.scope_recordings_table.setAlternatingRowColors(False)
        self.scope_recordings_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.scope_recordings_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.scope_recordings_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.scope_recordings_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.scope_recordings_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.scope_recordings_table.itemChanged.connect(self._on_scope_item_changed)
        layout.addWidget(self.scope_recordings_table)

        counts_row = QHBoxLayout()
        self.scope_subjects_lbl = QLabel("— Subjects")
        self.scope_recordings_lbl = QLabel("— Recordings")
        self.scope_ready_lbl = QLabel("— Ready")
        self.scope_attention_lbl = QLabel("— Attention")
        self.scope_failed_lbl = QLabel("— Not processed")
        for lbl in (
            self.scope_subjects_lbl,
            self.scope_recordings_lbl,
            self.scope_ready_lbl,
            self.scope_attention_lbl,
            self.scope_failed_lbl,
        ):
            lbl.setObjectName("eventScopeStatItem")
            counts_row.addWidget(lbl)
        counts_row.addStretch()
        self.scope_status_lbl = QLabel("已选择 0 条 Recording")
        self.scope_status_lbl.setObjectName("eventScopeSelectionStatus")
        counts_row.addWidget(self.scope_status_lbl)
        layout.addLayout(counts_row)
        self.pre_run_layout.addWidget(scope_card, 1)


    def _build_configuration_card(self) -> None:
        card = QFrame()
        card.setObjectName("eventConfigurationCard")
        self.configuration_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        heading = self._section_heading("2", "处理设置", "配置事件检测参数")
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        top.addWidget(heading)
        top.addStretch()
        self.save_draft_btn = QPushButton("保存为预设")
        self.save_draft_btn.setObjectName("eventDraftButton")
        self.save_draft_btn.clicked.connect(self._on_save_draft)
        self.load_draft_btn = QPushButton("读取预设")
        self.load_draft_btn.setObjectName("eventDraftButton")
        self.load_draft_btn.clicked.connect(self._on_load_draft)
        self.draft_status_lbl = QLabel("尚未保存草稿")
        self.draft_status_lbl.setObjectName("eventDraftStatus")

        self.save_preset_btn = self.save_draft_btn
        self.load_preset_btn = self.load_draft_btn
        top.addWidget(self.save_draft_btn)
        top.addWidget(self.load_draft_btn)
        top.addWidget(self.draft_status_lbl)
        layout.addLayout(top)
        self.draft_status_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)


        cols = QHBoxLayout()
        cols.setSpacing(12)

        # Col 1: Common preprocessing settings
        col1 = QFrame()
        col1.setObjectName("eventConfigSubcard")
        c1_layout = QVBoxLayout(col1)
        c1_layout.setContentsMargins(0, 4, 0, 0)
        c1_layout.setSpacing(8)
        c1_layout.addWidget(QLabel("预处理", objectName="eventSubcardTitle"))

        self.smoothing_cb = ToggleSwitch(show_state_text=True)
        self.smoothing_cb.setChecked(False)
        self.smooth_combo = _Page5SettingsComboBox()
        self.smooth_combo.addItems(["Moving Average", "Savitzky-Golay", "Median", "None"])
        self.smooth_window_spin = QSpinBox()
        self.smooth_window_spin.setRange(1, 1000)
        self.smooth_window_spin.setValue(20)
        self.smooth_window_spin.setSuffix(" ms")
        self.validity_cb = ToggleSwitch(show_state_text=True)
        self.validity_cb.setChecked(True)
        self.filter_combo = _Page5SettingsComboBox()
        self.filter_combo.addItems(["Validity filter", "None"])
        self._preprocessing_row(c1_layout, "有效性过滤", self.validity_cb, "", self.filter_combo, None)

        self.interpolation_cb = ToggleSwitch(show_state_text=True)
        self.interpolation_cb.setChecked(True)
        self.interpolation_combo = _Page5SettingsComboBox()
        self.interpolation_combo.addItems(["Linear", "Cubic Spline (三次样条)", "None"])
        self.interpolation_max_gap_spin = QSpinBox()
        self.interpolation_max_gap_spin.setRange(10, 2000)
        self.interpolation_max_gap_spin.setValue(500)
        self.interpolation_max_gap_spin.setSuffix(" ms")
        self._preprocessing_row(c1_layout, "缺失值插值", self.interpolation_cb, "", self.interpolation_combo, None)
        self._preprocessing_row(c1_layout, "插值窗口", self.interpolation_cb, "", self.interpolation_max_gap_spin, None)

        self.smoothing_cb.toggled.connect(self._on_smoothing_toggled)
        self.smoothing_cb.toggled.connect(self._mark_dirty)
        self.smooth_combo.currentIndexChanged.connect(self._mark_dirty)
        self.smooth_window_spin.valueChanged.connect(self._mark_dirty)

        self.validity_cb.toggled.connect(self._on_validity_toggled)
        self.validity_cb.toggled.connect(self._mark_dirty)

        self.filter_combo.currentIndexChanged.connect(self._mark_dirty)

        self.interpolation_cb.toggled.connect(self._on_interpolation_toggled)
        self.interpolation_cb.toggled.connect(self._mark_dirty)
        self.interpolation_combo.currentIndexChanged.connect(self._mark_dirty)
        self.interpolation_max_gap_spin.valueChanged.connect(self._mark_dirty)

        # Disable Savitzky-Golay until implemented
        sg_index = self.smooth_combo.findText("Savitzky-Golay")
        if sg_index >= 0:
            item = self.smooth_combo.model().item(sg_index)
            item.setEnabled(False)
            item.setToolTip("Savitzky-Golay 尚未实现，当前版本暂不可用。")

        c1_layout.addStretch(1)
        cols.addWidget(col1, 1)


        # Col 2: Event detection settings
        col2 = QFrame()
        col2.setObjectName("eventConfigSubcard")
        c2_layout = QVBoxLayout(col2)
        c2_layout.setContentsMargins(0, 4, 0, 0)
        c2_layout.setSpacing(8)
        c2_layout.addWidget(QLabel("事件检测", objectName="eventSubcardTitle"))

        mode_row = QHBoxLayout()
        mode_label = QLabel("事件来源")
        mode_label.setMinimumWidth(56)
        mode_row.addWidget(mode_label)
        self.source_mode_combo = _Page5SettingsComboBox()
        self.source_mode_combo.addItem("重新计算（算法）", EventSourceMode.RECOMPUTE)
        self.source_mode_combo.addItem("使用设备原生事件", EventSourceMode.DEVICE_NATIVE)
        self.source_mode_combo.currentIndexChanged.connect(self._on_source_mode_changed)
        mode_row.addWidget(self.source_mode_combo)
        c2_layout.addLayout(mode_row)

        alg_row = QHBoxLayout()
        alg_label = QLabel("算法")
        alg_label.setMinimumWidth(56)
        alg_row.addWidget(alg_label)
        self.alg_combo = _Page5SettingsComboBox()
        self.alg_combo.setMinimumWidth(210)
        self.alg_combo.currentIndexChanged.connect(self._rebuild_parameter_form)
        self.alg_combo.currentIndexChanged.connect(self._mark_dirty)
        alg_row.addWidget(self.alg_combo)
        c2_layout.addLayout(alg_row)



        self.alg_desc_lbl = QLabel("")
        self.alg_desc_lbl.hide()

        self.parameters_container = QWidget()
        self.parameters_form = QVBoxLayout(self.parameters_container)
        self.parameters_form.setContentsMargins(0, 0, 0, 0)
        self.parameters_form.setSpacing(6)
        c2_layout.addWidget(self.parameters_container)

        self.advanced_btn = QToolButton()
        self.advanced_btn.setText("高级参数")
        self.advanced_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_btn.setCheckable(True)
        self.advanced_btn.setObjectName("eventAdvancedLink")
        self.advanced_btn.toggled.connect(self._toggle_advanced_parameters)
        c2_layout.addWidget(self.advanced_btn)
        self.advanced_parameters_container = QWidget()
        self.advanced_parameters_form = QVBoxLayout(self.advanced_parameters_container)
        self.advanced_parameters_form.setContentsMargins(0, 0, 0, 0)
        self.advanced_parameters_form.setSpacing(6)
        self.advanced_parameters_container.hide()
        c2_layout.addWidget(self.advanced_parameters_container)
        c2_layout.addStretch(1)
        cols.addWidget(col2, 1)

        layout.addLayout(cols)
        self.cfg_summary_layout = QVBoxLayout()
        self.cfg_summary_items = []
        self._update_configuration_summary()

        actions = QHBoxLayout()
        self.reset_btn = QPushButton("恢复默认")
        self.reset_btn.setObjectName("eventSecondaryButton")
        self.reset_btn.clicked.connect(self.reset_form)
        actions.addWidget(self.reset_btn)
        actions.addStretch()
        self.start_btn = QPushButton("开始处理")
        self.start_btn.setObjectName("eventRunButton")
        self.start_btn.setAccessibleName("开始事件检测")
        self.start_btn.setToolTip("请至少选择一条包含 gaze 数据的 Recording")
        self.start_btn.clicked.connect(self._on_start)
        actions.addWidget(self.start_btn)
        layout.addLayout(actions)

        self.ready_to_process_lbl = QLabel("请选择包含 gaze 数据的 Recording")
        self.ready_to_process_lbl.setObjectName("eventReadyStatus")
        self.ready_to_process_lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout.addWidget(self.ready_to_process_lbl)

        status_frame = QFrame()
        status_frame.setObjectName("eventProcessingStatusCard")
        status_layout = QVBoxLayout(status_frame)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(6)
        status_layout.addWidget(self._section_heading("3", "处理状态", "查看当前批处理进度。"))
        status_row = QHBoxLayout()
        self.progress_lbl = QLabel("Processing 0 / 0 recordings")
        self.progress_lbl.setObjectName("eventProgressLabel")
        status_row.addWidget(self.progress_lbl, 1)
        self.status_lbl = QLabel("Ready")
        self.status_lbl.setObjectName("eventStatusLabel")
        status_row.addWidget(self.status_lbl)
        self.cancel_btn = QPushButton("停止")
        self.cancel_btn.setObjectName("eventDangerButton")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel)
        status_row.addWidget(self.cancel_btn)
        status_layout.addLayout(status_row)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        status_layout.addWidget(self.progress_bar)
        # Step 3 is a full-width workflow status band below the two setup
        # cards, matching the reference information hierarchy.
        self.content_layout.addWidget(status_frame)

        self._validation_compat = QWidget()
        compat_layout = QVBoxLayout(self._validation_compat)
        self.check_params_lbl = QLabel("— Parameters validated")
        self.check_inputs_lbl = QLabel("— Inputs validated")
        self.check_all_lbl = QLabel("— All checks passed")
        for label in (self.check_params_lbl, self.check_inputs_lbl, self.check_all_lbl):
            compat_layout.addWidget(label)
        self._validation_compat.hide()

        self.run_target_lbl = QLabel("处理目标：请选择至少一条 Recording")
        self.run_cfg_lbl = QLabel("Configuration: —")
        self.run_workload_lbl = QLabel("Estimated workload: —")
        self.error_lbl = QLabel("")
        self.error_lbl.setObjectName("eventErrorLabel")
        self.error_lbl.hide()
        self.pre_run_layout.addWidget(card, 1)

    def _build_results_and_side_panel(self) -> None:
        card = QFrame()
        card.setObjectName("eventResultsCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Compatibility label retained for older integrations. The visible
        # section heading below uses the concise new title.
        self.results_header = QLabel("运行结果与事件统计")
        self.results_header.setObjectName("eventResultsSectionTitle")
        layout.addWidget(self._section_heading("4", "结果检查", "选择 Recording 和 Processing Run 查看结果。"))

        context_row = QHBoxLayout()
        recording_box = QVBoxLayout()
        recording_box.addWidget(QLabel("Recording", objectName="eventFieldLabel"))
        self.result_recording_combo = ChevronComboBox()
        self.result_recording_combo.setObjectName("eventResultRecordingCombo")
        self.result_recording_combo.currentIndexChanged.connect(self._on_result_recording_changed)
        recording_box.addWidget(self.result_recording_combo)
        self.result_context_lbl = QLabel("— / —")
        self.result_context_lbl.setObjectName("eventResultContext")
        recording_box.addWidget(self.result_context_lbl)
        context_row.addLayout(recording_box, 2)

        run_box = QVBoxLayout()
        run_box.addWidget(QLabel("Processing Run", objectName="eventFieldLabel"))
        self.result_run_combo = ChevronComboBox()
        self.result_run_combo.setObjectName("eventResultRunCombo")
        self.result_run_combo.currentIndexChanged.connect(self._on_result_run_changed)
        run_select_row = QHBoxLayout()
        run_select_row.setSpacing(6)
        run_select_row.addWidget(self.result_run_combo, 1)
        run_box.addLayout(run_select_row)
        self.result_status_lbl = QLabel("尚未生成结果")
        self.result_status_lbl.setObjectName("eventResultStatus")
        run_box.addWidget(self.result_status_lbl)
        context_row.addLayout(run_box, 2)

        meta_box = QVBoxLayout()
        self.result_duration_lbl = QLabel("Duration: —")
        self.result_algorithm_lbl = QLabel("Algorithm: —")
        self.result_event_count_lbl = QLabel("Events: —")
        self.qa_run_id_lbl = QLabel("Run ID: —")
        for label in (self.result_duration_lbl, self.result_algorithm_lbl, self.result_event_count_lbl, self.qa_run_id_lbl):
            label.setObjectName("eventResultMeta")
            meta_box.addWidget(label)
        context_row.addLayout(meta_box, 2)
        layout.addLayout(context_row)

        self.result_state_stack = QStackedWidget()
        self.result_state_stack.setMinimumHeight(180)
        self.result_state_stack.setMaximumHeight(430)
        self.result_empty_lbl = QLabel("尚未生成事件检测结果\n\n运行事件检测后，结果将在这里显示。")
        self.result_empty_lbl.setObjectName("eventEmptyState")
        self.result_empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_loading_lbl = QLabel("正在加载结果…")
        self.result_loading_lbl.setObjectName("eventLoadingState")
        self.result_loading_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_failed_lbl = QLabel("Run failed\n\n请查看错误信息。")
        self.result_failed_lbl.setObjectName("eventFailedState")
        self.result_failed_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_visuals = QWidget()
        visuals_layout = QVBoxLayout(self.result_visuals)
        visuals_layout.setContentsMargins(0, 0, 0, 0)
        self.timeline_preview = EventTimelinePreview()
        visuals_layout.addWidget(self.timeline_preview)
        self.statistics_widget = EventStatisticsPreview()
        visuals_layout.addWidget(self.statistics_widget)
        self.qa_summary_lbl = QLabel("Event summary: --")
        self.qa_summary_lbl.setObjectName("eventResultSummary")
        visuals_layout.addWidget(self.qa_summary_lbl)
        for widget in (self.result_empty_lbl, self.result_loading_lbl, self.result_failed_lbl, self.result_visuals):
            self.result_state_stack.addWidget(widget)
        self.result_state_stack.setCurrentWidget(self.result_empty_lbl)
        layout.addWidget(self.result_state_stack)
        self.content_layout.addWidget(card)

        self._build_output_card_in_layout(self.content_layout)
        self._build_result_footer()

        # Compatibility data views are retained as non-visible models for callers
        # and older integrations; the primary UI uses the two selectors above.
        self._compatibility_result_container = QWidget()
        self._compatibility_result_container.hide()
        compat_layout = QVBoxLayout(self._compatibility_result_container)
        self.result_subject_table = QTableWidget(0, 4)
        self.recordings_table = QTableWidget(0, 9)
        self.runs_table = QTableWidget(0, 7)
        for table in (self.result_subject_table, self.recordings_table, self.runs_table):
            compat_layout.addWidget(table)
        self.result_subject_table.itemSelectionChanged.connect(self._on_result_subject_selection)
        self.runs_table.itemSelectionChanged.connect(self._on_run_table_selection)
        self.table_footer = QLabel("Showing 0 recordings")
        self.rec_results_title = QLabel("Recording results")
        self.selected_result_subject_lbl = QLabel("Subject: —")
        self.selected_result_recording_lbl = QLabel("Recording: —")
        self.selected_result_time_lbl = QLabel("Processed: —")
        self.selected_result_events_lbl = QLabel("Events: —")
        self._build_notes_card_in_layout(compat_layout)
        self.content_layout.addWidget(self._compatibility_result_container)


    def _build_output_card_in_layout(self, layout: QVBoxLayout) -> None:
        out_card = QFrame()
        out_card.setObjectName("eventOutputCard")
        out_layout = QVBoxLayout(out_card)
        out_layout.setContentsMargins(16, 16, 20, 16)
        out_layout.setSpacing(10)
        out_layout.addWidget(self._section_heading("5", "导出数据", "明确导出范围和文件类型。"))

        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("导出范围", objectName="eventFieldLabel"))
        self.export_selected_scope_radio = QRadioButton("本次任务中的 Recording")
        self.export_current_recording_radio = QRadioButton("当前 Recording")
        self.export_current_run_radio = QRadioButton("当前 Processing Run")
        self.export_selected_scope_radio.setChecked(True)
        self.export_selected_scope_radio.toggled.connect(self._update_export_enabled)
        self.export_current_recording_radio.toggled.connect(self._update_export_enabled)
        self.export_current_run_radio.toggled.connect(self._update_export_enabled)
        for radio in (
            self.export_selected_scope_radio,
            self.export_current_recording_radio,
            self.export_current_run_radio,
        ):
            scope_row.addWidget(radio)
        scope_row.addStretch()
        out_layout.addLayout(scope_row)

        content_title = QLabel("导出内容", objectName="eventFieldLabel")
        out_layout.addWidget(content_title)
        content_grid = QGridLayout()
        content_grid.setHorizontalSpacing(14)
        content_grid.setVerticalSpacing(8)
        self.output_checks = []
        for index, (text, key) in enumerate((
            ("Fixations CSV", "fixations_csv"),
            ("Fixations JSON", "fixations_json"),
            ("Saccades CSV", "saccades_csv"),
            ("Blinks CSV", "blinks_csv"),
            ("Labeled gaze Parquet", "gaze_labeled_parquet"),
            ("Vendor events CSV", "vendor_events_csv"),
            ("Summary PDF", "summary_pdf"),
        )):
            check = QCheckBox(text)
            check.setChecked(False)
            check.setEnabled(False)
            check.setProperty("artifact_type", key)
            check.setAccessibleName(text)
            check.stateChanged.connect(lambda _state: self._update_export_enabled())
            self.output_checks.append(check)
            content_grid.addWidget(check, index // 4, index % 4, alignment=Qt.AlignmentFlag.AlignLeft)
        out_layout.addLayout(content_grid)

        self.export_btn = QPushButton("导出结果")
        self.export_btn.setObjectName("eventExportButton")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._on_export_clicked)
        content_grid.addWidget(self.export_btn, 1, 3, alignment=Qt.AlignmentFlag.AlignRight)
        self.export_status_lbl = QLabel("尚未导出")
        self.export_status_lbl.setObjectName("eventExportStatus")
        out_layout.addWidget(self.export_status_lbl)
        layout.addWidget(out_card)
        self._selected_event_run_id = None
        self._export_output_dir = ""

    def _build_result_footer(self) -> None:
        footer = QWidget()
        footer.setObjectName("eventWorkflowFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(0, 0, 0, 0)
        self.back_to_project_btn = QPushButton("返回项目")
        self.back_to_project_btn.setObjectName("eventTertiaryButton")
        self.back_to_project_btn.clicked.connect(self.manage_inputs_requested.emit)
        row.addWidget(self.back_to_project_btn)
        row.addStretch()
        self.continue_btn = QPushButton("下一步：AOI Analysis  →")
        self.continue_btn.setObjectName("eventNextButton")
        self.continue_btn.setEnabled(False)
        self.continue_btn.clicked.connect(self.continue_to_preview_requested.emit)
        row.addWidget(self.continue_btn)
        self.content_layout.addWidget(footer)



    def _build_notes_card_in_layout(self, layout: QVBoxLayout) -> None:
        row = QHBoxLayout()
        self.notes_edit = QTextEdit()
        self.notes_edit.setMaximumHeight(80)
        self.notes_edit.setEnabled(False)
        row.addWidget(self.notes_edit, 2)
        actions = QVBoxLayout()
        self.save_note_btn = QPushButton("保存备注")
        self.save_note_btn.setEnabled(False)
        self.save_note_btn.clicked.connect(self._on_save_note)
        actions.addWidget(self.save_note_btn)

        self.review_btn = QPushButton("Review (after full pipeline)")
        self.review_btn.setEnabled(False)
        self.review_btn.clicked.connect(self._on_review_clicked)
        actions.addWidget(self.review_btn)
        self.compare_btn = QPushButton("Compare with previous runs")
        self.compare_btn.setEnabled(False)
        self.compare_btn.setToolTip("Run comparison is reserved until a comparison API is available.")
        actions.addWidget(self.compare_btn)
        self.export_results_btn = QPushButton("Export results and share")
        self.export_results_btn.setEnabled(False)
        self.export_results_btn.clicked.connect(lambda: self.export_btn.click())
        actions.addWidget(self.export_results_btn)
        self.compat_continue_btn = QPushButton("Continue to preview")
        self.compat_continue_btn.setEnabled(False)
        self.compat_continue_btn.clicked.connect(self.continue_to_preview_requested.emit)
        actions.addWidget(self.compat_continue_btn)
        self.note_status_lbl = QLabel("")
        actions.addWidget(self.note_status_lbl)
        row.addLayout(actions, 1)
        layout.addLayout(row)


    def _set_scope_mode(self, mode: str) -> None:
        """Compatibility entry point; the page now has one checkbox scope."""
        self._update_checks()

    def _on_scope_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not recording_id:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_recording_ids.add(recording_id)
        else:
            self._checked_recording_ids.discard(recording_id)
        self._user_cleared_scope = len(self._checked_recording_ids) == 0
        self._update_scope_summary()
        self._update_checks()

    def _select_all_scope_recordings(self) -> None:
        self.scope_recordings_table.blockSignals(True)
        for row in range(self.scope_recordings_table.rowCount()):
            item = self.scope_recordings_table.item(row, 0)
            if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(Qt.CheckState.Checked)
                recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if recording_id:
                    self._checked_recording_ids.add(recording_id)
        self.scope_recordings_table.blockSignals(False)
        self._user_cleared_scope = len(self._checked_recording_ids) == 0
        self._update_scope_summary()
        self._update_checks()

    def _clear_scope_recordings(self) -> None:
        self.scope_recordings_table.blockSignals(True)
        for row in range(self.scope_recordings_table.rowCount()):
            item = self.scope_recordings_table.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Unchecked)
        self.scope_recordings_table.blockSignals(False)
        self._checked_recording_ids.clear()
        self._user_cleared_scope = True
        self._update_scope_summary()
        self._update_checks()

    def _update_scope_summary(self) -> None:
        selected_count = len(self._checked_recording_ids)
        ready_count = sum(1 for item in self._eligibility_items if getattr(item, "is_ready", False))
        self.scope_status_lbl.setText(f"已选择 {selected_count} 条 Recording")
        self.run_target_lbl.setText(
            f"处理目标：{selected_count} 条 Recording"
            if selected_count else "处理目标：请选择至少一条 Recording"
        )
        self.start_btn.setText(
            f"开始处理 {selected_count} 条 Recording"
            if selected_count else "开始处理"
        )
        self.ready_to_process_lbl.setText(
            "Ready to process" if selected_count and ready_count else "请选择包含 gaze 数据的 Recording"
        )

    def _filter_scope_rows(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self.scope_recordings_table.rowCount()):
            values = [
                self.scope_recordings_table.item(row, col).text()
                if self.scope_recordings_table.item(row, col) is not None else ""
                for col in (1, 2, 3, 4)
            ]
            self.scope_recordings_table.setRowHidden(
                row, bool(needle) and not any(needle in value.casefold() for value in values)
            )

    def _populate_result_recordings(self, items: list[Any]) -> None:
        """Populate the single source of truth for result context selection."""
        self._result_recording_items = list(items)
        self.result_recording_combo.blockSignals(True)
        self.result_recording_combo.clear()
        for item in self._result_recording_items:
            subject = str(getattr(item, "subject_id", "") or "—")
            recording = str(getattr(item, "recording_id", ""))
            self.result_recording_combo.addItem(f"{subject} / {recording}", recording)
        self.result_recording_combo.blockSignals(False)
        if self._result_recording_items:
            index = next(
                (
                    i for i, item in enumerate(self._result_recording_items)
                    if getattr(item, "recording_id", None) == self._current_recording_id
                ),
                0,
            )
            self.result_recording_combo.setCurrentIndex(index)
            self._update_result_context(self._result_recording_items[index])
        else:
            self.result_context_lbl.setText("— / —")
            self.result_run_combo.clear()
            self.result_state_stack.setCurrentWidget(self.result_empty_lbl)

    def _update_result_context(self, item: Any | None) -> None:
        if item is None:
            self.result_context_lbl.setText("— / —")
            return
        self.result_context_lbl.setText(
            f"{getattr(item, 'subject_id', '—')} / {getattr(item, 'recording_id', '—')}"
        )

    def _on_result_recording_changed(self, index: int) -> None:
        if index < 0 or index >= len(self._result_recording_items):
            return
        item = self._result_recording_items[index]
        recording_id = str(getattr(item, "recording_id", ""))
        self._current_recording_id = recording_id
        self._inspected_recording_id = recording_id
        self._update_result_context(item)
        self.result_run_combo.blockSignals(True)
        self.result_run_combo.clear()
        self.result_run_combo.blockSignals(False)
        self._runs_cache = []
        self._selected_event_run_id = None
        self._selected_run_identity = None
        self.result_state_stack.setCurrentWidget(self.result_empty_lbl)
        self.result_status_lbl.setText("正在加载 Processing Run…")
        self._reset_artifact_controls()
        if self._current_project_id and recording_id:
            self.inspect_recording_requested.emit(self._current_project_id, recording_id)

    def _on_result_run_changed(self, index: int) -> None:
        if index < 0 or index >= len(getattr(self, "_runs_cache", ())):
            return
        self._activate_run(self._runs_cache[index])

    def _activate_run(
        self,
        run: EventRunDetailView,
        *,
        sync_visual: bool = True,
        request_playback: bool = True,
    ) -> None:
        """Make one run the active result context and request all dependent data."""
        context = (
            getattr(getattr(run, "provenance", None), "project_id", None)
            or getattr(self, "_current_project_id", None)
        )
        rec = self._recording_id_for_run(run)
        if not context or not rec:
            return
        if sync_visual:
            self._sync_visual_event_selection(run)
        # The player canvas is owned by the selected event source; refreshing
        # result metadata must never wipe the events already painted for it.
        # Source switches are cleared by begin_event_source_load instead.
        self._selected_run_identity = (context, rec, run.event_run_id)
        self._selected_event_run_id = run.event_run_id
        self.result_context_lbl.setText(
            f"{self.result_recording_combo.currentText().split(' · ')[0] if self.result_recording_combo.currentText() else '—'}"
        )
        self.result_status_lbl.setText(self._run_status_text(run.status))
        self.result_duration_lbl.setText(
            f"Duration: {self._duration_for_recording(rec)}"
        )
        self.result_algorithm_lbl.setText(f"Algorithm: {run.algorithm_id}")
        self.result_event_count_lbl.setText(f"Events: {run.total_events:,}")
        self.qa_run_id_lbl.setText(f"Run ID: {run.event_run_id}")
        self.provenance_bar.set_provenance(run.provenance)
        self.context_values["Provenance"].setText(run.event_run_id)
        self.context_values["Source recording"].setText(rec)
        self.context_values["Backend version"].setText(run.provenance.version)
        self.context_values["Data status"].setText(self._run_status_text(run.status))

        if str(run.status).casefold() in {"failed", "cancelled"}:
            self.result_state_stack.setCurrentWidget(self.result_failed_lbl)
            self.result_failed_lbl.setText(
                f"{self._run_status_text(run.status)}\n\n请查看错误信息。"
            )
        else:
            self.result_state_stack.setCurrentWidget(self.result_loading_lbl)
        self.timeline_preview.set_window(None)
        self.qa_summary_lbl.setText("正在加载事件结果…")
        self.notes_edit.clear()
        self.note_status_lbl.setText("加载中…")
        self.export_status_lbl.setText("")
        if request_playback:
            self.run_selected.emit(context, rec, run.event_run_id)
        self.preview_requested.emit(context, rec, run.event_run_id, 0, 10_000_000)
        self.qa_requested.emit(context, rec, run.event_run_id)
        self.artifact_availability_requested.emit(context, rec, run.event_run_id)
        self.note_load_requested.emit(context, rec, run.event_run_id)
        completed = str(run.status).casefold() == "completed"
        self.save_note_btn.setEnabled(completed)
        self.review_btn.setEnabled(False)
        self.review_btn.setToolTip("完整跨管线审核工作区尚未开放")
        self.continue_btn.setEnabled(completed)
        self.notes_edit.setEnabled(completed)
        self._update_export_enabled()

    @staticmethod
    def _run_status_text(status: str) -> str:
        labels = {
            "completed": "Completed",
            "failed": "Failed",
            "running": "Processing",
            "queued": "Queued",
            "cancelled": "Cancelled",
        }
        return labels.get(str(status).casefold(), str(status).title())

    @staticmethod
    def _event_run_sort_key(run: EventRunDetailView) -> tuple[datetime, str]:
        """Return a stable chronological key for backend run summaries.

        Event run IDs are opaque and may be UUIDs, so they must never determine
        which run is treated as the latest result.  Older stores can contain a
        malformed timestamp; those entries remain visible but sort before valid
        timestamps instead of breaking the result page.
        """
        raw_timestamp = str(getattr(run, "created_at_utc", "") or "")
        try:
            timestamp = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            timestamp = timestamp.astimezone(timezone.utc)
        except (TypeError, ValueError):
            timestamp = datetime.min.replace(tzinfo=timezone.utc)
        return timestamp, raw_timestamp

    def _duration_for_recording(self, recording_id: str) -> str:
        item = next(
            (x for x in self._result_recording_items if getattr(x, "recording_id", None) == recording_id),
            None,
        )
        return str(getattr(item, "video_duration_str", "—") or "—")

    def _on_source_mode_changed(self) -> None:

        self._filter_detectors_by_mode()
        self._update_preprocessing_enabled()

    def _filter_detectors_by_mode(self) -> None:
        mode = self.source_mode_combo.currentData() or EventSourceMode.RECOMPUTE
        self.alg_combo.clear()
        
        filtered = []
        for d in self._all_detectors:
            if mode == EventSourceMode.DEVICE_NATIVE and d.detector_kind == "device_native_converter":
                filtered.append(d)
            elif mode == EventSourceMode.RECOMPUTE and d.detector_kind == "algorithm":
                filtered.append(d)

        available_indices: list[int] = []
        for detector in filtered:
            display = f"{detector.display_name} ({detector.algorithm_id} {detector.version})"
            if detector.availability == "unavailable":
                display += " [Unavailable]"
            self.alg_combo.addItem(display, detector.algorithm_id)
            item = self.alg_combo.model().item(self.alg_combo.count() - 1) if self.alg_combo.model() else None
            if item is not None and detector.availability == "unavailable":
                item.setEnabled(False)
                item.setToolTip(detector.unavailable_reason or "该算法在当前 recording 中不可用。")
            else:
                available_indices.append(self.alg_combo.count() - 1)

        if available_indices:
            # Prefer a real V01 I-VT algorithm when one is available.
            preferred_ids = ("ivt_spatial", "ivt_angular")
            preferred_index = next(
                (idx for idx in available_indices if self.alg_combo.itemData(idx) in preferred_ids),
                None,
            )
            self.alg_combo.setCurrentIndex(
                preferred_index if preferred_index is not None else available_indices[0]
            )

        if not self._all_detectors:
            # Detectors have not been loaded yet; keep the page truthful.
            if mode == EventSourceMode.DEVICE_NATIVE:
                self.alg_desc_lbl.setText("设备自带事件列表暂不可用：当前录制尚未提供可用 detector。")
            else:
                self.alg_desc_lbl.setText("检测算法暂不可用：请先确认当前录制包含可用 gaze 数据。")
        elif not filtered:
            if mode == EventSourceMode.DEVICE_NATIVE:
                self.alg_desc_lbl.setText("本记录不包含设备自带事件，无法使用设备原生事件模式。")
            else:
                self.alg_desc_lbl.setText("当前模式下无可用算法。")
        else:
            current_id = self.alg_combo.currentData()
            current_det = next((d for d in filtered if d.algorithm_id == current_id), None)
            if current_det and current_det.availability == "unavailable":
                self.alg_desc_lbl.setText(current_det.unavailable_reason or "本算法不可用。")
            elif not any(d.availability == "available" for d in filtered):
                reasons = "; ".join(
                    d.unavailable_reason or "不可用" for d in filtered if d.availability == "unavailable"
                )
                self.alg_desc_lbl.setText(f"当前模式下没有可用算法。可用性原因：{reasons}")
            else:
                self.alg_desc_lbl.setText("Parameters and units below are supplied by the V01 detector schema.")
        
        self._rebuild_parameter_form()
        self._update_checks()

    def set_detectors(self, detectors: list[DetectorDescriptorView]) -> None:
        self._all_detectors = list(detectors)
        self._detector_schemas = {
            detector.algorithm_id: detector.parameter_schema for detector in detectors
        }
        self._filter_detectors_by_mode()
        self._update_preprocessing_enabled()

    def set_context(self, recording_id: str | None, *, data_ready: bool = True) -> None:
        """Show truthful current-recording context without reading backend files."""
        self._current_recording_id = recording_id
        self._data_ready = data_ready
        win = self.window()
        context = win.bootstrap.project_context.current_context if win and hasattr(win, 'bootstrap') else None
        if context is not None:
            self._current_project_id = context.project_id
        elif not hasattr(self, "_current_project_id"):
            self._current_project_id = None
        self.context_values["Source recording"].setText(recording_id or "Not available")
        self.context_values["Data status"].setText("Ready" if data_ready else "Not ready")
        self._update_checks()


    def _rebuild_parameter_form(self) -> None:
        def clear_layout(target) -> None:
            while target.count():
                item = target.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
                child_layout = item.layout()
                if child_layout is not None:
                    clear_layout(child_layout)
                    child_layout.deleteLater()

        for form in (self.parameters_form, self.advanced_parameters_form):
            clear_layout(form)
        self._parameter_widgets.clear()
        self._parameter_labels.clear()
        self._parameter_units.clear()
        self._parameter_errors.clear()
        schema = self._detector_schemas.get(self.alg_combo.currentData(), {})
        if not schema:
            self.parameters_form.addWidget(QLabel("No configurable detector parameters."))
            return
        for index, (name, spec) in enumerate(schema.items()):
            widget = self._parameter_widget(spec)
            readable_name = spec.get("display_name") or name.replace("_", " ").title()
            unit = spec.get("unit")
            label = QLabel(readable_name)
            label.setToolTip(str(spec.get("description", "")))
            label.setAccessibleName(f"{readable_name} field label")
            label.setWordWrap(True)
            field_box = QVBoxLayout()
            field_box.setSpacing(2)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(label, 1)
            if unit:
                unit_label = QLabel(unit)
                unit_label.setObjectName("eventParameterUnit")
                unit_label.setEnabled(False)
                row.addWidget(unit_label)
                self._parameter_units[name] = unit_label
            row.addWidget(widget)
            field_box.addLayout(row)
            error_lbl = QLabel("")
            error_lbl.setObjectName("eventParameterError")
            error_lbl.setWordWrap(True)
            error_lbl.hide()
            field_box.addWidget(error_lbl)
            if isinstance(widget, (QDoubleSpinBox, QSpinBox)):
                widget.valueChanged.connect(self._mark_dirty)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._mark_dirty)
            elif isinstance(widget, (QComboBox, ChevronComboBox)):
                widget.currentIndexChanged.connect(self._mark_dirty)
            elif isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._mark_dirty)

            target_form = self.advanced_parameters_form if self._is_advanced_parameter(name, index) else self.parameters_form
            target_form.addLayout(field_box)
            self._parameter_widgets[name] = widget
            self._parameter_labels[name] = label
            self._parameter_errors[name] = error_lbl

        self._update_checks()


    @staticmethod
    def _parameter_widget(spec: dict) -> QWidget:
        field_type = spec.get("type", "string")
        if spec.get("enum"):
            widget = _Page5SettingsComboBox()
            widget.addItems([str(value) for value in spec["enum"]])
            widget.setCurrentIndex(max(widget.findText(str(spec.get("default", ""))), 0))
        elif field_type in {"float", "number"}:
            widget = QDoubleSpinBox()
            widget.setRange(float(spec.get("minimum", -1_000_000)), float(spec.get("maximum", 1_000_000)))
            step = float(spec.get("step", 0.1))
            widget.setSingleStep(step)
            decimals = len(str(step).rstrip('0').split('.')[-1]) if '.' in str(step) and step != int(step) else 0
            widget.setDecimals(max(0, min(6, decimals)))
            widget.setValue(float(spec.get("default", 0.0)))
        elif field_type == "integer":
            widget = QSpinBox()
            widget.setRange(int(spec.get("minimum", -1_000_000)), int(spec.get("maximum", 1_000_000)))
            widget.setSingleStep(int(spec.get("step", 1)))
            widget.setValue(int(spec.get("default", 0)))
        elif field_type == "boolean":
            widget = QCheckBox()
            widget.setChecked(bool(spec.get("default", False)))
        else:
            widget = QLineEdit(str(spec.get("default", "")))
        widget.setToolTip(str(spec.get("description", "")))
        widget.setMinimumWidth(120)
        return widget

    def _validate_parameters(self) -> bool:
        """Validate detector parameter fields before constructing a command."""
        schema = self._detector_schemas.get(self.alg_combo.currentData(), {})
        valid = True
        for name, widget in self._parameter_widgets.items():
            spec = schema.get(name, {})
            error_lbl = self._parameter_errors.get(name)
            message = ""
            if spec.get("required") and isinstance(widget, QLineEdit) and not widget.text().strip():
                message = "该参数为必填项。"
            if isinstance(widget, QDoubleSpinBox):
                if widget.value() < widget.minimum() or widget.value() > widget.maximum():
                    message = f"数值必须在 {widget.minimum():g} 到 {widget.maximum():g} 之间。"
            if isinstance(widget, QSpinBox):
                if widget.value() < widget.minimum() or widget.value() > widget.maximum():
                    message = f"数值必须在 {widget.minimum()} 到 {widget.maximum()} 之间。"
            if error_lbl is not None:
                error_lbl.setText(message)
                error_lbl.setVisible(bool(message))
            validation_state = "error" if message else ""
            if widget.property("validationState") != validation_state:
                widget.setProperty("validationState", validation_state)
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()
            if message:
                valid = False
        return valid

    def _collect_parameters(self) -> dict:
        parameters = {}
        for name, widget in self._parameter_widgets.items():
            if isinstance(widget, QDoubleSpinBox):
                parameters[name] = widget.value()
            elif isinstance(widget, QSpinBox):
                parameters[name] = widget.value()
            elif isinstance(widget, QCheckBox):
                parameters[name] = widget.isChecked()
            elif isinstance(widget, (QComboBox, ChevronComboBox)):
                parameters[name] = widget.currentText()
            elif isinstance(widget, QLineEdit):
                parameters[name] = widget.text()
        return parameters

    def _collect_preprocessing_config(self) -> PreprocessingConfigView:
        smoothing = self.smooth_combo.currentText().lower().replace(" ", "_").replace("-", "_")
        interp_text = self.interpolation_combo.currentText()
        if interp_text == "Linear":
            interpolation_method = "linear"
        elif interp_text.startswith("Cubic"):
            interpolation_method = "cubic_spline"
        else:
            interpolation_method = "none"
        return PreprocessingConfigView(
            validity_filter_enabled=self.validity_cb.isChecked(),
            validity_filter_method="gaze_valid" if self.filter_combo.currentText() == "Validity filter" else "none",
            smoothing_enabled=self.smoothing_cb.isChecked(),
            smoothing_filter=smoothing,
            smoothing_window_ms=self.smooth_window_spin.value(),
            interpolation_enabled=self.interpolation_cb.isChecked(),
            interpolation_method=interpolation_method,
            interpolation_max_gap_ms=self.interpolation_max_gap_spin.value(),
        )

    def _update_configuration_summary(self) -> None:
        """Update the configuration summary from the current draft."""
        for i in reversed(range(self.cfg_summary_layout.count())):
            widget = self.cfg_summary_layout.itemAt(i).widget()
            if widget is not None:
                widget.deleteLater()
        
        items = []
        if self.smoothing_cb.isChecked():
            idx = self.smooth_combo.currentIndex()
            item = self.smooth_combo.model().item(idx) if idx >= 0 else None
            status_prefix = "⚠" if item and not item.isEnabled() else "✔"
            suffix = " (不可用)" if item and not item.isEnabled() else f" ({self.smooth_window_spin.value()} ms)"
            items.append(f"{status_prefix}  Smoothing: {self.smooth_combo.currentText()}{suffix}")
        else:
            items.append("—  Smoothing: Disabled")
            
        if self.validity_cb.isChecked():
            items.append(f"✔  Filtering: {self.filter_combo.currentText()}")
        else:
            items.append("—  Filtering: Disabled")
            
        if self.interpolation_cb.isChecked():
            idx = self.interpolation_combo.currentIndex()
            item = self.interpolation_combo.model().item(idx) if idx >= 0 else None
            status_prefix = "⚠" if item and not item.isEnabled() else "✔"
            suffix = " (不可用)" if item and not item.isEnabled() else f" (max gap {self.interpolation_max_gap_spin.value()} ms)"
            items.append(f"{status_prefix}  Interpolation: {self.interpolation_combo.currentText()}{suffix}")
        else:
            items.append("—  Interpolation: Disabled")
            
        items.append(f"✔  Algorithm: {self.alg_combo.currentText()}")
        
        for text in items:
            lbl = QLabel(text)
            lbl.setObjectName("eventSummaryCheckItem")
            self.cfg_summary_layout.addWidget(lbl)

    def _update_checks(self) -> None:
        if not hasattr(self, "check_params_lbl"):
            return
        current_id = self.alg_combo.currentData()
        current_det = next((d for d in self._all_detectors if d.algorithm_id == current_id), None)
        det_available = bool(current_det and getattr(current_det, "availability", "available") == "available")
        params_ok = self._validate_parameters() and det_available

        source_mode = self.source_mode_combo.currentData() or EventSourceMode.RECOMPUTE
        prep_ok = True
        if source_mode == EventSourceMode.RECOMPUTE:
            if self.smoothing_cb.isChecked():
                idx = self.smooth_combo.currentIndex()
                item = self.smooth_combo.model().item(idx) if idx >= 0 else None
                if item and not item.isEnabled():
                    prep_ok = False
            if self.interpolation_cb.isChecked():
                idx = self.interpolation_combo.currentIndex()
                item = self.interpolation_combo.model().item(idx) if idx >= 0 else None
                if item and not item.isEnabled():
                    prep_ok = False

        self.check_params_lbl.setText(f"{'✔' if (params_ok and prep_ok) else '—'}  Parameters validated")

        if not self._eligibility_items:
            inputs_ok = False
        else:
            ready_lookup = {
                str(getattr(item, "recording_id", "")): bool(getattr(item, "is_ready", False))
                for item in self._eligibility_items
            }

            checked = self._checked_recording_ids or set()
            inputs_ok = bool(checked) and all(
                ready_lookup.get(str(recording_id), False)
                for recording_id in checked
            )

        self.check_inputs_lbl.setText(f"{'✔' if inputs_ok else '—'}  Inputs validated")

        all_ok = params_ok and inputs_ok and prep_ok
        if not self._eligibility_items:
            self._last_disabled_reason = "当前项目暂无可运行的 recording"
        elif not self._checked_recording_ids:
            self._last_disabled_reason = "请先选择至少 1 条可运行的 recording"
        elif not inputs_ok:
            self._last_disabled_reason = "所选 recording 包含未就绪项"
        elif not (params_ok and prep_ok):
            self._last_disabled_reason = "当前检测算法或参数不可用"
        else:
            self._last_disabled_reason = ""
        self.check_all_lbl.setText(f"{'✔' if all_ok else '—'}  All checks passed")
        self.start_btn.setEnabled(all_ok and self._active_task_id is None)
        self._sync_visual_controls()

    def _mark_dirty(self, *_args) -> None:
        self._update_configuration_summary()
        self._update_checks()
        """Mark the preprocessing draft as dirty when the user edits controls."""
        if self._active_task_id is None:
            self._draft_dirty = True
            self.draft_status_lbl.setText("有未保存修改")

    def _on_save_draft(self) -> None:
        """Emit the current form as a recording-scoped draft."""
        self.draft_status_lbl.setText("正在保存草稿…")
        self.save_draft_requested.emit(self._collect_preprocessing_config())

    def set_draft_saved(self, _provenance) -> None:
        """Called only after the controller/store confirms the draft was written."""
        self._draft_dirty = False
        self.draft_status_lbl.setText("草稿已保存")

    def _on_load_draft(self) -> None:
        """Ask the controller to load the persisted draft for the current recording."""
        self.load_draft_requested.emit()

    def set_config_from_draft(self, config: PreprocessingConfigView) -> None:
        """Restore the form controls from a loaded preprocessing config."""
        self.validity_cb.setChecked(config.validity_filter_enabled)
        self.filter_combo.setCurrentText(
            "Validity filter" if config.validity_filter_enabled and config.validity_filter_method == "gaze_valid" else "None"
        )
        self.smoothing_cb.setChecked(config.smoothing_enabled)
        smoothing_names = {
            "moving_average": "Moving Average",
            "savitzky_golay": "Savitzky-Golay",
            "median": "Median",
            "none": "None",
        }
        self.smooth_combo.setCurrentText(smoothing_names.get(config.smoothing_filter, "Moving Average"))
        self.smooth_window_spin.setValue(config.smoothing_window_ms)
        self.interpolation_cb.setChecked(config.interpolation_enabled)
        interpolation_names = {
            "linear": "Linear",
            "cubic_spline": "Cubic Spline (三次样条)",
            "none": "None",
        }
        self.interpolation_combo.setCurrentText(interpolation_names.get(config.interpolation_method, "Linear"))
        self.interpolation_max_gap_spin.setValue(config.interpolation_max_gap_ms)
        self._draft_dirty = False
        self.draft_status_lbl.setText("已读取草稿")

    def _on_start(self) -> None:
        algorithm_id = self.alg_combo.currentData()
        if not algorithm_id:
            return
        current_det = next((d for d in self._all_detectors if d.algorithm_id == algorithm_id), None)
        if current_det and getattr(current_det, "availability", "available") != "available":
            self.error_lbl.setText(current_det.unavailable_reason or "当前所选算法不可用。")
            self.error_lbl.show()
            return
        if not self._validate_parameters():
            self.status_lbl.setText("Status   ● 参数校验失败")
            return

        source_mode = self.source_mode_combo.currentData() or EventSourceMode.RECOMPUTE
        if source_mode == EventSourceMode.RECOMPUTE:
            if self.smoothing_cb.isChecked():
                idx = self.smooth_combo.currentIndex()
                item = self.smooth_combo.model().item(idx) if idx >= 0 else None
                if item and not item.isEnabled():
                    self.error_lbl.setText(item.toolTip() or "所选平滑算法不可用，请重新选择。")
                    self.error_lbl.show()
                    return
            if self.interpolation_cb.isChecked():
                idx = self.interpolation_combo.currentIndex()
                item = self.interpolation_combo.model().item(idx) if idx >= 0 else None
                if item and not item.isEnabled():
                    self.error_lbl.setText(item.toolTip() or "所选插值算法不可用，请重新选择。")
                    self.error_lbl.show()
                    return

        prep_config = copy.deepcopy(self._collect_preprocessing_config())
        params = copy.deepcopy(self._collect_parameters())

        pipeline_prep = (
            PreprocessingConfigView(
                validity_filter_enabled=False,
                smoothing_enabled=False,
                interpolation_enabled=False,
            )
            if source_mode == EventSourceMode.DEVICE_NATIVE
            else prep_config
        )

        selected_ids = tuple(
            str(getattr(item, "recording_id", ""))
            for item in self._eligibility_items
            if str(getattr(item, "recording_id", "")) in self._checked_recording_ids
        )
        if not selected_ids:
            self.error_lbl.setText("请选择至少一个包含 gaze 数据的录制。")
            self.error_lbl.show()
            return
        scope = ProcessingScope(mode=ProcessingScopeMode.SELECTED, recording_ids=selected_ids)
        command_recording_id = selected_ids[0]

        cmd = EventExtractionCommand(
            project_id="",  # will be populated by controller / bootstrap
            recording_id=command_recording_id,
            source_mode=source_mode,
            detector_id=algorithm_id,
            parameters=params,
            preprocessing_config=pipeline_prep,
            processing_scope=scope,
        )
        self.pipeline_requested.emit(cmd)

    def _on_cancel(self) -> None:
        if self._active_task_id is not None:
            self.cancel_requested.emit(self._active_task_id)

    def reset_form(self) -> None:
        if self._draft_dirty:
            answer = QMessageBox.question(
                self,
                "恢复默认值",
                "当前有未保存的草稿修改。确定要恢复 V01 默认值吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.validity_cb.setChecked(True)
        self.filter_combo.setCurrentIndex(0)
        self.smoothing_cb.setChecked(False)
        self.smooth_combo.setCurrentIndex(0)
        self.smooth_window_spin.setValue(20)
        self.blink_cb.setChecked(False)
        self.interpolation_combo.setCurrentIndex(0)
        self.interpolation_max_gap_spin.setValue(500)
        self.source_mode_combo.setCurrentIndex(0)
        self._filter_detectors_by_mode()
        self._draft_dirty = False
        self.draft_status_lbl.setText("已恢复默认值")

    def set_event_runs(self, runs: list[EventRunDetailView], preferred_run_id: str | None = None) -> None:
        ordered_runs = sorted(runs, key=self._event_run_sort_key)
        self._runs_cache = ordered_runs
        grouped_runs: dict[str, list[EventRunDetailView]] = {}
        for run in ordered_runs:
            recording_id = str(
                getattr(getattr(run, "provenance", None), "recording_id", "")
                or self._inspected_recording_id
                or self._current_recording_id
                or ""
            )
            if recording_id:
                grouped_runs.setdefault(recording_id, []).append(run)
        if self._inspected_recording_id:
            grouped_runs.setdefault(self._inspected_recording_id, [])
        self._visual_runs_by_recording.update(
            {recording_id: tuple(items) for recording_id, items in grouped_runs.items()}
        )
        self._selected_event_run_id = None
        self._selected_run_identity = None
        self._reset_artifact_controls()
        self.result_run_combo.blockSignals(True)
        self.result_run_combo.clear()
        latest_index = len(ordered_runs) - 1
        for index, run in enumerate(ordered_runs):
            status = self._run_status_text(run.status)
            latest = " · Latest" if index == latest_index else ""
            self.result_run_combo.addItem(
                f"Run #{index + 1}{latest} · {status} · {run.created_at_utc[:19]}",
                run.event_run_id,
            )
        self.result_run_combo.blockSignals(False)
        self.runs_table.setRowCount(len(ordered_runs))
        target_row = latest_index
        for row, run in enumerate(ordered_runs):
            status_text = run.status.capitalize() if getattr(run, "status", None) else "Completed"
            ver = getattr(getattr(run, "provenance", None), "version", None)
            alg_display = f"{run.algorithm_id} ({ver})" if ver else run.algorithm_id
            input_kind = getattr(run, "input_data_kind", "canonical_raw")
            prep_id = getattr(run, "input_preprocess_run_id", None) or "—"
            self.runs_table.setItem(row, 0, QTableWidgetItem(run.event_run_id))
            self.runs_table.setItem(row, 1, QTableWidgetItem(alg_display))
            self.runs_table.setItem(row, 2, QTableWidgetItem(run.created_at_utc))
            self.runs_table.setItem(row, 3, QTableWidgetItem(input_kind))
            self.runs_table.setItem(row, 4, QTableWidgetItem(prep_id))
            self.runs_table.setItem(row, 5, QTableWidgetItem(f"{run.total_events:,}"))
            self.runs_table.setItem(row, 6, QTableWidgetItem(status_text))
            self.runs_table.item(row, 0).setData(Qt.ItemDataRole.UserRole, run.event_run_id)
            if preferred_run_id and run.event_run_id == preferred_run_id:
                target_row = row
        self.runs_table.setVisible(bool(ordered_runs))
        if ordered_runs and target_row >= 0:
            selected_run = ordered_runs[target_row]
            provenance = ordered_runs[target_row].provenance
            self.provenance_bar.set_provenance(provenance)
            self.context_values["Provenance"].setText(provenance.run_id or "Available")
            self.context_values["Source recording"].setText(provenance.recording_id)
            self.context_values["Backend version"].setText(provenance.version)
            self.context_values["Data status"].setText("Ready")
            self.selected_result_recording_lbl.setText(f"Recording: {provenance.recording_id}")
            self.selected_result_time_lbl.setText(f"Processed: {selected_run.created_at_utc}")
            self.selected_result_events_lbl.setText(f"Events: {selected_run.total_events:,}")
            self.runs_table.blockSignals(True)
            self.runs_table.selectRow(target_row)
            self.runs_table.blockSignals(False)
            self.result_run_combo.blockSignals(True)
            self.result_run_combo.setCurrentIndex(target_row)
            self.result_run_combo.blockSignals(False)
            # Result details still load immediately, but the video selector
            # keeps its own default (native Event) until the user chooses a
            # local result from the event-source combo.
            self._activate_run(
                selected_run,
                sync_visual=False,
                request_playback=False,
            )
        else:
            self.result_status_lbl.setText("尚未生成结果")
            self.result_state_stack.setCurrentWidget(self.result_empty_lbl)
        visual_recording_id = self._visual_recording_id or self._current_recording_id
        if visual_recording_id and self._eligibility_items:
            self._populate_visual_event_options(
                visual_recording_id,
                preserve_selection=True,
            )
        if preferred_run_id and visual_recording_id and hasattr(self, "visual_event_combo"):
            # A freshly completed run may belong to the recording the player
            # is currently showing; switch the visible source to that exact
            # event run.  Runs of other recordings must not steal the view.
            preferred_run = next(
                (run for run in ordered_runs if run.event_run_id == preferred_run_id),
                None,
            )
            if (
                preferred_run is not None
                and self._recording_id_for_run(preferred_run) == visual_recording_id
            ):
                combo_index = self.visual_event_combo.findData(preferred_run_id)
                if combo_index >= 0 and combo_index != self.visual_event_combo.currentIndex():
                    self.visual_event_combo.blockSignals(True)
                    self.visual_event_combo.setCurrentIndex(combo_index)
                    self.visual_event_combo.blockSignals(False)
                    self._on_visual_event_changed(combo_index)

    def set_visual_event_runs(
        self,
        project_id: str,
        recording_id: str,
        runs: list[EventRunDetailView],
        preferred_run_id: str | None = None,
    ) -> None:
        """Update one recording's Page5 source cache without touching results."""
        current_project = getattr(self, "_current_project_id", None)
        target_recording = str(recording_id or "").strip()
        if (
            not target_recording
            or (current_project is not None and project_id != current_project)
        ):
            return

        ordered_runs = sorted(runs, key=self._event_run_sort_key)
        self._visual_runs_by_recording[target_recording] = tuple(ordered_runs)
        selected_run = next(
            (
                run
                for run in ordered_runs
                if preferred_run_id
                and run.event_run_id == preferred_run_id
                and not self._is_native_event_run(run)
                and str(getattr(run, "status", "completed")).casefold()
                in {"completed", "succeeded"}
            ),
            None,
        )
        if selected_run is not None:
            self._visual_source_preferences[target_recording] = selected_run.event_run_id

        visible_recording = self._visual_recording_id or self._current_recording_id
        if visible_recording != target_recording:
            return
        previous_source_id = self._visual_event_run_id

        self._populate_visual_event_options(
            target_recording,
            preserve_selection=False,
            activate_selection=False,
        )
        selected_source_id = str(self.visual_event_combo.currentData() or "")
        if not selected_source_id or previous_source_id == selected_source_id:
            return
        self._on_visual_event_changed(self.visual_event_combo.currentIndex())

    def set_visual_event_runs_failed(
        self,
        project_id: str,
        recording_id: str,
        error: object,
    ) -> None:
        """Show a source-list failure only for the visible recording."""
        current_project = getattr(self, "_current_project_id", None)
        current_recording = self._visual_recording_id or self._current_recording_id
        if project_id != current_project or recording_id != current_recording:
            return
        self.visual_run_status.setText("事件来源加载失败 · 可重试")
        self.visual_run_status.setToolTip(
            str(getattr(error, "message", error) or "")
        )

    def _on_run_table_selection(self, *_) -> None:
        rows = self.runs_table.selectionModel().selectedRows()
        if not rows or not self._runs_cache:
            return
        row = rows[0].row()
        if row >= len(self._runs_cache):
            return
        run = self._runs_cache[row]
        context = (
            getattr(getattr(run, "provenance", None), "project_id", None)
            or getattr(self, "_current_project_id", None)
        )
        rec = self._recording_id_for_run(run)
        if context and rec:
            self._sync_visual_event_selection(run)
            # Clear old state before issuing new query requests
            self.timeline_preview.set_window(None)
            self.qa_summary_lbl.setText("Event summary: Loading...")
            self.notes_edit.clear()
            self.note_status_lbl.setText("加载中...")
            self.export_status_lbl.setText("")
            self._selected_run_identity = (context, rec, run.event_run_id)

            self.run_selected.emit(context, rec, run.event_run_id)
            self.preview_requested.emit(context, rec, run.event_run_id, 0, 10_000_000)
            self.qa_requested.emit(context, rec, run.event_run_id)
            self.artifact_availability_requested.emit(context, rec, run.event_run_id)
            self.note_load_requested.emit(context, rec, run.event_run_id)
            self._selected_event_run_id = run.event_run_id
            completed = run.status == "completed"
            self.save_note_btn.setEnabled(completed)
            # Event detection alone is not sufficient to enter the final
            # cross-pipeline Review workspace.
            self.review_btn.setEnabled(False)
            self.review_btn.setToolTip("完整跨管线审核工作区尚未开放")
            self.continue_btn.setEnabled(completed)
            self.export_results_btn.setEnabled(False)
            self.compare_btn.setEnabled(False)
            self.compare_btn.setToolTip("Run comparison is reserved until a comparison API is available.")
            self.notes_edit.setEnabled(completed)
            self._update_export_enabled()

    def _on_result_subject_selection(self) -> None:
        rows = self.result_subject_table.selectionModel().selectedRows()
        if not rows:
            return
        row = rows[0].row()
        recording_item = self.result_subject_table.item(row, 1)
        subject_item = self.result_subject_table.item(row, 0)
        if recording_item is None:
            return
        recording_id = recording_item.text()
        self._inspected_recording_id = recording_id
        self.selected_result_subject_lbl.setText(
            f"Subject: {subject_item.text() if subject_item else '—'}"
        )
        self.selected_result_recording_lbl.setText(f"Recording: {recording_id}")
        context = getattr(self, "_current_project_id", None)
        if context:
            self.inspect_recording_requested.emit(context, recording_id)

    def set_event_query_state(self, key: str, state: TaskState) -> None:
        if state == TaskState.RUNNING:
            if "artifact" in key.lower():
                self._reset_artifact_controls()
                self.export_status_lbl.setText("正在检查可导出工件…")
            elif "Loading" not in self.qa_summary_lbl.text():
                self.result_state_stack.setCurrentWidget(self.result_loading_lbl)
                self.qa_summary_lbl.setText("Event summary: Loading...")

    def set_event_query_failed(self, key: str, error: UserError) -> None:
        msg = getattr(error, "message", str(error))
        k = key.lower()
        if "preview" in k:
            self.timeline_preview.title_lbl.setText(f"预览加载失败: {msg}")
            self.result_state_stack.setCurrentWidget(self.result_failed_lbl)
            self.result_failed_lbl.setText(f"结果加载失败\n\n{msg}")
        elif "qa" in k or "summary" in k:
            self.qa_summary_lbl.setText(f"QA 加载失败: {msg}")
        elif "note" in k:
            self.note_status_lbl.setText(f"备注加载失败: {msg}")
        elif "artifact" in k:
            self.export_status_lbl.setText(f"可导出工件加载失败: {msg}")
        else:
            self.qa_summary_lbl.setText(f"查询失败: {msg}")

    def set_artifact_availability(self, availability: EventArtifactAvailabilityView) -> None:
        """Update output checkboxes according to available artifacts for the selected run."""
        identity = (
            availability.project_id,
            availability.recording_id,
            availability.event_run_id,
        )
        if identity != self._selected_run_identity:
            return
        avail_map = {
            item.artifact_type: item
            for item in getattr(availability, "items", ())
        }
        for check in self.output_checks:
            key = check.property("artifact_type")
            item = avail_map.get(key)
            is_avail = bool(item and item.available)
            check.setEnabled(is_avail)
            check.setChecked(is_avail)
            if item is not None and not is_avail:
                check.setToolTip(item.reason or "该工件在当前事件 run 中不可用。")
            elif is_avail:
                check.setToolTip(f"{item.display_name} 可用")
            else:
                check.setToolTip("未返回该工件的可用性信息。")
        self._artifact_availability_loaded = True
        self._update_export_enabled()

    def _reset_artifact_controls(self) -> None:
        self._artifact_availability_loaded = False
        for check in getattr(self, "output_checks", ()):
            check.setChecked(False)
            check.setEnabled(False)
            check.setToolTip("正在等待工件可用性查询。")
        if hasattr(self, "export_btn"):
            self.export_btn.setEnabled(False)
        if hasattr(self, "export_results_btn"):
            self.export_results_btn.setEnabled(False)

    def _update_export_enabled(self) -> None:
        if not hasattr(self, "export_btn"):
            return
        selected = next(
            (
                run for run in getattr(self, "_runs_cache", ())
                if getattr(run, "event_run_id", None) == self._selected_event_run_id
            ),
            None,
        )
        has_checked_available = any(
            check.isEnabled() and check.isChecked()
            for check in getattr(self, "output_checks", ())
        )
        enabled = bool(
            self._artifact_availability_loaded
            and selected is not None
            and getattr(selected, "status", "") == "completed"
            and has_checked_available
        )
        # The current application port exports one recording/run per command.
        # Keep the scope selector truthful instead of silently exporting only
        # the first recording from a multi-recording task.
        batch_scope = getattr(self, "export_selected_scope_radio", None)
        if batch_scope is not None and batch_scope.isChecked() and len(self._checked_recording_ids) > 1:
            enabled = False
            self.export_status_lbl.setText("当前后端导出接口一次支持一个 Recording；请选择当前 Recording 或仅选择一条任务记录。")
        self.export_btn.setEnabled(enabled)
        if hasattr(self, "export_results_btn"):
            self.export_results_btn.setEnabled(enabled)

    def set_preview(self, window: EventTimelineWindow) -> None:
        # The result-detail preview belongs to the selected run; a late
        # response for another project/recording/run must not replace it.
        selected_identity = self._selected_run_identity
        if selected_identity is None or selected_identity == (
            window.project_id,
            window.recording_id,
            window.event_run_id,
        ):
            self.timeline_preview.set_window(window)
        # The result workspace may still be resolving its automatically
        # selected local run while the Page5 selector is on native Event.
        # Only the selected source is allowed to replace the visible timeline.
        if self._visual_event_source_matches(window):
            self.event_timeline_board.set_window(window)
            self.event_timeline_content.ruler.update()
        self.result_state_stack.setCurrentWidget(self.result_visuals)
        self.result_status_lbl.setText("Completed")

    def _visual_event_source_matches(self, window: EventTimelineWindow) -> bool:
        selected_id = self._visual_event_run_id
        selected_recording = self._visual_recording_id or self._current_recording_id
        current_project = getattr(self, "_current_project_id", None)
        if current_project and window.project_id != current_project:
            return False
        if selected_recording and window.recording_id != selected_recording:
            return False
        if selected_id is None or selected_id == window.event_run_id:
            return True
        if selected_id != NATIVE_EVENT_RUN_ID:
            return False
        native_run = self._native_event_run(selected_recording)
        return native_run is not None and native_run.event_run_id == window.event_run_id

    def set_qa_summary(self, summary: EventQASummaryView) -> None:
        # The result-detail statistics belong to the selected run; a late QA
        # response for another project/recording/run must not overwrite them.
        selected_identity = self._selected_run_identity
        if selected_identity is None or selected_identity == (
            summary.project_id,
            summary.recording_id,
            summary.event_run_id,
        ):
            self.statistics_widget.set_summary(summary)
        # The result workspace may continue loading the automatically selected
        # latest local run while the video selector is already on native Event.
        # Do not let that asynchronous QA response overwrite the selected
        # event-source plots.
        selected_visual_id = self._visual_event_run_id
        native_run = self._native_event_run(self._visual_recording_id)
        current_project = getattr(self, "_current_project_id", None)
        show_in_visual_stats = (
            (current_project is None or summary.project_id == current_project)
            and (
                selected_visual_id is None
                or selected_visual_id == summary.event_run_id
                or (
                    selected_visual_id == NATIVE_EVENT_RUN_ID
                    and summary.event_run_id == NATIVE_EVENT_RUN_ID
                )
                or (
                    selected_visual_id == NATIVE_EVENT_RUN_ID
                    and native_run is not None
                    and native_run.event_run_id == summary.event_run_id
                )
            )
        )
        if show_in_visual_stats:
            self.event_page5_stats.set_summary(summary)
        lines = [f"Event summary: {summary.total_events} total events"]
        for name, count in summary.event_counts.items():
            lines.append(f"{name}: {count}")
        unavailable = "; ".join(
            m.metric_name for m in summary.quality_metrics if not m.available
        ) or "none"
        lines.append(f"Unavailable: {unavailable}")
        self.qa_summary_lbl.setText(" | ".join(lines))

    def set_run_note(self, note: RunNoteView | None) -> None:
        if note is not None:
            self.notes_edit.setPlainText(note.text)
            run_tag = f" [Run {note.run_id}]" if getattr(note, "run_id", None) else ""
            self.note_status_lbl.setText(f"已保存{run_tag} 于 {note.updated_at_utc[:19]}")
            self._note_dirty = False
        else:
            self.notes_edit.clear()
            self.note_status_lbl.setText("暂无备注")
            self._note_dirty = False

    def set_export_completed(self, receipt) -> None:
        if getattr(receipt, "event_run_id", None) != self._selected_event_run_id:
            return
        files = getattr(receipt, "exported_files", ())
        self.export_status_lbl.setText(
            f"导出完成: {', '.join(files)} → {getattr(receipt, 'output_dir', '')}"
        )

    def set_export_failed(self, error) -> None:
        msg = getattr(error, "message", str(error))
        self.export_status_lbl.setText(f"导出失败: {msg}")

    def _on_export_clicked(self) -> None:
        if not self._selected_event_run_id or not self._runs_cache:
            return
        if (
            self.export_selected_scope_radio.isChecked()
            and len(self._checked_recording_ids) > 1
        ):
            self.export_status_lbl.setText("当前后端导出接口一次支持一个 Recording，请缩小导出范围。")
            return
        run = next((r for r in self._runs_cache if r.event_run_id == self._selected_event_run_id), None)
        if run is None:
            return
        context = (
            getattr(getattr(run, "provenance", None), "project_id", None)
            or getattr(self, "_current_project_id", None)
        )
        rec = self._recording_id_for_run(run)
        if not context or not rec:
            return
        options = {}
        for check in self.output_checks:
            options[check.property("artifact_type")] = check.isChecked()
        if not any(options.values()):
            self.export_status_lbl.setText("请至少选择一个导出选项。")
            return
        from hmet_analyzer.application.dto.analysis import EventOutputOptions
        command = ExportEventArtifactsCommand(
            project_id=context,
            recording_id=rec,
            event_run_id=run.event_run_id,
            output_dir=self._export_output_dir or self._default_export_dir(),
            options=EventOutputOptions(**options),
        )
        self.export_requested.emit(command)

    def _on_save_note(self) -> None:
        if not self._selected_event_run_id:
            return
        run = next((r for r in self._runs_cache if r.event_run_id == self._selected_event_run_id), None) if self._runs_cache else None
        context = (
            getattr(getattr(run, "provenance", None), "project_id", None)
            or getattr(self, "_current_project_id", None)
        )
        rec = self._recording_id_for_run(run)
        if context and rec:
            self.note_save_requested.emit(
                context, rec, self._selected_event_run_id, self.notes_edit.toPlainText()
            )

    def _on_review_clicked(self) -> None:
        if self._selected_event_run_id:
            run = next((r for r in self._runs_cache if r.event_run_id == self._selected_event_run_id), None) if self._runs_cache else None
            context = (
                getattr(getattr(run, "provenance", None), "project_id", None)
                or getattr(self, "_current_project_id", None)
            )
            rec = self._recording_id_for_run(run)
            if context and rec:
                self.review_requested.emit(context, rec, self._selected_event_run_id)

    def _default_export_dir(self) -> str:
        # Settings batch A: the saved default export root wins over the
        # temp-dir fallback; an explicit per-export choice still wins over
        # everything (checked by the caller via ``_export_output_dir``).
        provider = getattr(self, "default_export_root_provider", None)
        if provider is not None:
            preferred = str(provider() or "").strip()
            if preferred:
                return preferred
        import tempfile
        return str(Path(tempfile.gettempdir()) / "hmet_exports")

    def _recording_id_for_run(self, run: EventRunDetailView | None) -> str | None:
        if run is None:
            return None
        return (
            getattr(getattr(run, "provenance", None), "recording_id", None)
            or self._inspected_recording_id
            or self._current_recording_id
        )

    def set_error(self, error) -> None:
        """Display a structured task error on the EVT page."""
        title = getattr(error, "title", "运行失败")
        message = getattr(error, "message", str(error))
        self.error_lbl.setText(f"{title}：{message}")
        self.error_lbl.setVisible(True)
        self.status_lbl.setText("Failed")
        self.result_state_stack.setCurrentWidget(self.result_failed_lbl)
        self.result_failed_lbl.setText(f"处理失败\n\n{message}")

    def set_task_state(self, task_id: str, state: TaskState) -> None:
        if not task_id.startswith(("pipeline_", "event_detect_", "batch_evt_")):
            return
        if state is TaskState.RUNNING:
            self._active_task_id = task_id
            self.error_lbl.hide()
        elif task_id != self._active_task_id:
            return
        if state not in {TaskState.RUNNING, TaskState.CANCELLING}:
            self._active_task_id = None
        labels = {
            TaskState.RUNNING: "Processing",
            TaskState.CANCELLING: "Stopping",
            TaskState.CANCELLED: "Cancelled",
            TaskState.SUCCEEDED: "Completed",
            TaskState.FAILED: "Failed",
            TaskState.READY: "Ready",
            TaskState.VALIDATING: "Validating",
            TaskState.IDLE: "Ready",
        }
        self.progress_lbl.setText(f"{labels.get(state, state.value.title())}")
        self.status_lbl.setText(labels.get(state, state.value.title()))
        self.start_btn.setEnabled(state not in {TaskState.RUNNING, TaskState.CANCELLING})
        self.cancel_btn.setEnabled(state is TaskState.RUNNING)
        self._update_preprocessing_enabled()

    def set_progress(self, view: ProgressView) -> None:
        if view.task_id == self._active_task_id:
            self.progress_bar.setValue(round(view.percent))
            self.progress_lbl.setText(
                f"{view.stage}: {view.percent:.0f}% — {view.message}"
            )

    def set_project_context(self, project_id: str | None, recording_id: str | None) -> None:
        previous_project_id = getattr(self, "_current_project_id", None)
        if previous_project_id != project_id:
            self._visual_source_preferences.clear()
        self._current_project_id = project_id
        self._current_recording_id = recording_id
        self._visual_recording_id = recording_id
        self._user_cleared_scope = False
        if hasattr(self, "visual_run_btn"):
            self.visual_run_btn.set_project_id(project_id)
        self._scene_source = None
        self._scene_frame_timeline = None
        self._scene_frame_time_ms = None
        self._scene_playback_state = PlaybackState.EMPTY
        self._scene_gaze_samples = []
        self._scene_gaze_timestamps = ()
        self._scene_events = []
        self._scene_event_frame_ranges = ()
        self._scene_event_frame_starts = ()
        if hasattr(self, "event_video_canvas"):
            self.event_video_canvas.clear_frame()
            self.event_video_canvas.set_placeholder("Scene video preview unavailable")
            self.event_video_state_lbl.setText("未加载视频")
            self._set_event_playback_controls_enabled(False)
        self._checked_recording_ids = set()
        # Clear state when context changes
        self.set_eligibility([])
        self.recordings_table.setRowCount(0)
        self.result_subject_table.setRowCount(0)
        self.table_footer.setText("Showing 0 recordings")
        self.selected_result_subject_lbl.setText("Subject: —")
        self.selected_result_recording_lbl.setText("Recording: —")
        self.selected_result_time_lbl.setText("Processed: —")
        self.selected_result_events_lbl.setText("Events: —")
        self.qa_run_id_lbl.setText("Run ID: —")
        self.result_duration_lbl.setText("Duration: —")
        self.result_algorithm_lbl.setText("Algorithm: —")
        self.result_event_count_lbl.setText("Events: —")
        self.result_status_lbl.setText("尚未生成结果")
        self.result_state_stack.setCurrentWidget(self.result_empty_lbl)
        self.qa_summary_lbl.setText("Event summary: --")
        self._selected_event_run_id = None
        self._selected_run_identity = None
        self._runs_cache = []
        self._visual_runs_by_recording.clear()
        self._visual_event_run_id = None
        self._reset_artifact_controls()
        self.visual_recording_list.clear()
        self.visual_event_combo.clear()
        self.visual_gaze_status.setText("Gaze Event: —")
        self.event_page5_stats.clear()
        self.event_timeline_board.clear()
        if hasattr(self, "export_btn"):
            self.export_btn.setEnabled(False)
        if hasattr(self, "notes_edit"):
            self.notes_edit.clear()
            self.notes_edit.setEnabled(False)

    def set_recording_choices(
        self,
        choices: list[Any] | tuple[Any, ...],
        active_recording_id: str | None = None,
    ) -> None:
        """Render the fast recording browser payload before analysis metadata.

        This is deliberately presentation-only: it does not infer
        eligibility, start a detector, or emit a recording-selection signal.
        The regular ``set_eligibility`` call remains the source of truth for
        operational readiness once the complete analysis snapshot arrives.
        """
        if active_recording_id:
            self._visual_recording_id = active_recording_id
            self._current_recording_id = active_recording_id
            self._inspected_recording_id = active_recording_id
        self._populate_visual_recordings(list(choices))

    def set_eligibility(self, items: list[Any]) -> None:
        self._eligibility_items = list(items)
        self._eligibility_known = True
        self._update_checks()
        if not items:
            if hasattr(self, "visual_run_btn"):
                self.visual_run_btn.set_recordings(
                    [],
                    default_recording_id=None,
                    selected_ids=[],
                )
            self.scope_subjects_lbl.setText("— Subjects")
            self.scope_recordings_lbl.setText("— Recordings")
            self.scope_ready_lbl.setText("— Ready")
            self.scope_attention_lbl.setText("— Attention")
            self.scope_failed_lbl.setText("— Not processed")
            self.scope_recordings_table.setRowCount(0)
            self._populate_result_recordings([])
            self.run_target_lbl.setText("处理目标：暂无 Recording")
            self.start_btn.setText("开始处理")
            self.start_btn.setEnabled(False)
            self.scope_status_lbl.setText("暂无 Recording")
            self._populate_visual_recordings([])
            self._sync_visual_controls()
            return
        total = len(items)
        subjects = len({getattr(x, "subject_id", "") for x in items if getattr(x, "subject_id", "")})
        ready_cnt = sum(1 for x in items if getattr(x, "is_ready", False))
        attention_cnt = sum(1 for x in items if not getattr(x, "is_ready", False))

        if not self._checked_recording_ids and not getattr(self, "_user_cleared_scope", False):
            self._checked_recording_ids = {
                str(getattr(item, "recording_id", ""))
                for item in items
                if getattr(item, "is_ready", False) and getattr(item, "recording_id", "")
            }

        self.scope_subjects_lbl.setText(f"{subjects} Subjects")
        self.scope_recordings_lbl.setText(f"{total} Recordings")
        self.scope_ready_lbl.setText(f"{ready_cnt} Ready")
        self.scope_attention_lbl.setText(f"{attention_cnt} Attention")
        self.scope_failed_lbl.setText("Not processed")

        self.scope_recordings_table.blockSignals(True)
        self.scope_recordings_table.setRowCount(len(items))
        for row, rec in enumerate(items):
            r_id = str(getattr(rec, "recording_id", ""))
            s_id = str(getattr(rec, "subject_id", "") or r_id[:8])
            ready = bool(getattr(rec, "is_ready", False))
            gaze = "Available" if getattr(rec, "gaze_available", False) else "Missing"
            reason = str(getattr(rec, "status_reason", "") or ("Ready" if ready else "Not ready"))
            check = QTableWidgetItem()
            check.setData(Qt.ItemDataRole.UserRole, r_id)
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled if ready else Qt.ItemFlag.NoItemFlags)
            check.setCheckState(Qt.CheckState.Checked if ready and r_id in self._checked_recording_ids else Qt.CheckState.Unchecked)
            self.scope_recordings_table.setItem(row, 0, check)
            self.scope_recordings_table.setItem(row, 1, QTableWidgetItem(s_id))
            self.scope_recordings_table.setItem(row, 2, QTableWidgetItem(r_id))
            self.scope_recordings_table.setItem(row, 3, QTableWidgetItem(gaze))
            self.scope_recordings_table.setItem(row, 4, QTableWidgetItem(reason))
        self.scope_recordings_table.blockSignals(False)
        self._checked_recording_ids = {
            str(self.scope_recordings_table.item(row, 0).data(Qt.ItemDataRole.UserRole))
            for row in range(self.scope_recordings_table.rowCount())
            if self.scope_recordings_table.item(row, 0)
            and self.scope_recordings_table.item(row, 0).checkState() == Qt.CheckState.Checked
        }
        if hasattr(self, "visual_run_btn"):
            self.visual_run_btn.set_recordings(
                items,
                default_recording_id=self._visual_recording_id or self._current_recording_id,
                selected_ids=self._checked_recording_ids,
            )
        self._populate_result_recordings(items)
        self._populate_visual_recordings(items)
        self._update_scope_summary()
        self._update_checks()


    def set_group_qa(self, qa: Any) -> None:
        if not qa:
            return
        if getattr(qa, "batch_run_id", None):
            self.qa_run_id_lbl.setText(f"Run ID: {qa.batch_run_id}")
        comp = getattr(qa, "completed_count", 0)
        warn = getattr(qa, "warning_count", 0)
        fail = getattr(qa, "failed_count", 0)
        total_value = getattr(qa, "total_recordings", None)
        tot = int(total_value) if total_value is not None else 0
        self.result_status_lbl.setText(
            f"{comp} Completed · {warn} Warning · {fail} Failed"
            if tot else "尚未生成结果"
        )

        # Populate recordings table
        recs = getattr(qa, "recordings", ()) or getattr(qa, "recordings_needing_review", ())
        recs = tuple(sorted(
            recs,
            key=lambda row: ({
                "Failed": 0,
                "Cancelled": 1,
                "Pending": 2,
                "Running": 2,
                "Warning": 3,
                "Completed": 4,
            }.get(getattr(row, "status", "Warning"), 2), getattr(row, "recording_id", "")),
        ))
        if recs:
            self._populate_result_recordings(list(recs))
            self.result_subject_table.setRowCount(len(recs))
            self.recordings_table.setRowCount(len(recs))
            self.table_footer.setText(f"Showing {len(recs)} recordings")
            for row, r in enumerate(recs):
                rec_id = str(getattr(r, "recording_id", ""))
                self.result_subject_table.setItem(row, 0, QTableWidgetItem(getattr(r, "subject_id", "")))
                self.result_subject_table.setItem(row, 1, QTableWidgetItem(rec_id))
                self.result_subject_table.setItem(row, 2, QTableWidgetItem(getattr(r, "event_run_id", "") or "—"))
                self.result_subject_table.setItem(row, 3, QTableWidgetItem(getattr(r, "status", "Completed")))
                self.recordings_table.setItem(row, 0, QTableWidgetItem(getattr(r, "subject_id", "")))
                self.recordings_table.setItem(row, 1, QTableWidgetItem(getattr(r, "recording_id", "")))
                self.recordings_table.setItem(row, 2, QTableWidgetItem(getattr(r, "duration_str", "—") or "—"))
                self.recordings_table.setItem(row, 3, QTableWidgetItem(str(getattr(r, "fixations_count", 0))))
                self.recordings_table.setItem(row, 4, QTableWidgetItem(str(getattr(r, "saccades_count", 0))))
                self.recordings_table.setItem(row, 5, QTableWidgetItem(f"{getattr(r, 'mean_fix_dur_ms', 0):.0f}"))
                self.recordings_table.setItem(row, 6, QTableWidgetItem(f"{getattr(r, 'invalid_percent', 0):.1f}%"))
                self.recordings_table.setItem(row, 7, QTableWidgetItem(getattr(r, "status", "Completed")))
                inspect_btn = QPushButton("Inspect")
                inspect_btn.clicked.connect(lambda _, rid=rec_id: self._inspect_recording(rid))
                self.recordings_table.setCellWidget(row, 8, inspect_btn)
            first = recs[0]
            self.selected_result_subject_lbl.setText(f"Subject: {getattr(first, 'subject_id', '—')}")
            self.selected_result_recording_lbl.setText(f"Recording: {getattr(first, 'recording_id', '—')}")

            # The visible result selector is the source of truth.  The legacy
            # compatibility table above is sorted by issue status and must not
            # silently redirect the detail query to a different recording.
            selected_recording_id = str(self.result_recording_combo.currentData() or "")
            selected_row = next(
                (
                    result_row for result_row in recs
                    if str(getattr(result_row, "recording_id", "")) == selected_recording_id
                ),
                None,
            )
            expected_run_id = str(getattr(selected_row, "event_run_id", "") or "")
            loaded_for_selected_recording = any(
                getattr(run, "event_run_id", None) == expected_run_id
                and self._recording_id_for_run(run) == selected_recording_id
                for run in getattr(self, "_runs_cache", ())
            )
            if (
                self._current_project_id
                and selected_recording_id
                and expected_run_id
                and not loaded_for_selected_recording
            ):
                self.result_status_lbl.setText("正在加载 Processing Run…")
                self.inspect_recording_requested.emit(
                    self._current_project_id,
                    selected_recording_id,
                )
        else:
            self.result_subject_table.setRowCount(0)
            self.recordings_table.setRowCount(0)
            self.table_footer.setText("Showing 0 recordings")

    def _inspect_recording(self, recording_id: str) -> None:
        """Switch inspected single-recording preview without changing scope mode or draft."""
        if not recording_id:
            return
        self._inspected_recording_id = recording_id
        context = getattr(self, "_current_project_id", None)
        if context:
            self.inspect_recording_requested.emit(context, recording_id)



    def reset_task_view(self) -> None:
        self._active_task_id = None
        self.progress_bar.setValue(0)
        self.progress_lbl.setText("Event task: Idle")
        self.status_lbl.setText("Status   ● Ready")
        self.error_lbl.hide()
        self.start_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self._update_preprocessing_enabled()
