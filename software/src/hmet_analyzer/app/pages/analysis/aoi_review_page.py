"""AOI Mapping Review route backed by the shared AOI Define Page6 surface."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timezone

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QKeyEvent, QPainter, QPen, QPolygonF, QWindow
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTextEdit,
    QToolTip,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from hmet_analyzer.application.dto.review import (
    MappingAssignmentView,
    ReviewFixationView,
)
from hmet_analyzer.app.pages.analysis.aoi_page import (
    AOIPage,
    AoiRunComboBox,
    MappingAvailabilityState,
    PAGE5_TIMELINE_CANVAS_HEIGHT,
    PAGE5_TIMELINE_EVENT_BAR_HEIGHT,
    PAGE5_TIMELINE_LANE_HEIGHT,
    PlaybackState,
    _Page6TimelineCanvas,
)
from hmet_analyzer.app.pages.analysis.run_monitor_page import _Page7FilmstripCanvas
from hmet_analyzer.app.pages.analysis.review_fixation_index import (
    build_fixation_frame_index,
    fixation_identity,
    select_fixation_for_frame,
)
from hmet_analyzer.app.pages.analysis.timeline_render_cache import TimelineIntervalIndex
from hmet_analyzer.app.themes.analysis_light_theme import (
    ANALYSIS_LIGHT_ACCENT,
    is_analysis_light_widget,
    prepare_translucent_popup_window,
)
from hmet_analyzer.app.widgets.aoi_mapping_timeline import (
    CONFIDENCE_LEVEL_COLORS,
    confidence_level_color,
    manual_review_color,
)
from hmet_analyzer.infrastructure.logging.logger import log_event


# Page7's single-fixation confirmation covers exactly these fixation keyed
# decisions; each confirmation is staged and the recording-level publish turns
# all staged decisions into one version.  The former object-level
# UNASSIGN/REBUILD operations keep their own pending-queue/batch path.
FIXATION_REVIEW_OPERATIONS = frozenset(
    {
        "ASSIGN_FIXATION_AOI",
        # Fixation-level clear: the fixation keeps existing but loses its AOI
        # attribution.  It is a different operation from MARK_NON_FIXATION and
        # from the legacy object-level UNASSIGN.
        "UNASSIGN_FIXATION_AOI",
        "MARK_NON_FIXATION",
        "RESTORE_AUTO_DECISION",
    }
)
LEGACY_REVIEW_OPERATIONS = frozenset({"UNASSIGN", "REBUILD"})


class _ReviewSelectorDelegate(QStyledItemDelegate):
    """Render Review selector rows with the Golden Page popup rhythm."""

    ROW_HEIGHT = 34

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        base = super().sizeHint(option, index)
        return QSize(max(120, int(base.width())), self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        light_theme = is_analysis_light_widget(self._combo)
        row = option.rect.adjusted(4, 1, -4, -1)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        current = index.row() == self._combo.currentIndex()
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if enabled and (current or hovered):
            painter.setPen(Qt.PenStyle.NoPen)
            row_fill = (
                ("#EAF1FD" if current else "#F7F5EF")
                if light_theme
                else ("#EFF6FF" if current else "#F8FAFC")
            )
            painter.setBrush(QColor(row_fill))
            painter.drawRoundedRect(row, 6, 6)

        text_left = row.left() + 12
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if icon is not None and not icon.isNull():
            icon_rect = QRectF(row.left() + 12, row.center().y() - 6, 12, 12)
            icon.paint(painter, icon_rect.toRect())
            text_left = icon_rect.right() + 8

        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        text_rect = row.adjusted(int(text_left - row.left()), 0, -30, 0)
        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        label = QFontMetrics(font).elidedText(
            label,
            Qt.TextElideMode.ElideRight,
            max(0, text_rect.width()),
        )
        label_color = (
            ("#3B82F6" if current and enabled else "#3D3B35")
            if light_theme
            else ("#2563EB" if current and enabled else "#3D3B35")
        )
        painter.setPen(QColor(label_color))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )
        if current and enabled:
            painter.setPen(QColor("#3B82F6" if light_theme else "#2563EB"))
            painter.drawText(
                row.adjusted(0, 0, -10, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                "✓",
            )
        painter.restore()


def _same_objects(left: tuple, right: tuple) -> bool:
    """True when both sequences hold the very same objects in order."""
    return len(left) == len(right) and all(a is b for a, b in zip(left, right))


def _configure_review_selector(combo: QComboBox) -> None:
    """Apply the Review-local trigger and popup behavior without changing Page6."""
    combo.setFixedHeight(36)
    combo.setProperty("reviewSelector", True)
    light_theme = is_analysis_light_widget(combo)
    combo.setProperty("analysisLightTheme", light_theme)
    combo.setItemDelegate(_ReviewSelectorDelegate(combo))
    # A compact row height shows more entries per popup without scrolling.
    combo.setMaxVisibleItems(12)
    popup_view = combo.view()
    popup_view.setProperty("analysisLightTheme", light_theme)
    popup_view.viewport().setProperty("analysisLightTheme", light_theme)
    popup_view.setFrameShape(QFrame.Shape.NoFrame)
    popup_view.setSpacing(2)
    popup_window = popup_view.window()
    if popup_window is not None:
        popup_window.setProperty("reviewSelector", True)
        popup_window.setProperty("analysisLightTheme", light_theme)
    # Qt stylesheets do not consistently repolish widgets after a dynamic
    # property changes, so refresh only these Review selector surfaces.
    for widget in (combo, popup_window):
        if widget is None:
            continue
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()


class _ReviewVersionSelectorDelegate(_ReviewSelectorDelegate):
    """Render Mapping Version selector rows with a right-aligned delete button."""

    delete_requested = Signal(int)  # row index

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._hovered_btn_row: int | None = None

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

        light_theme = is_analysis_light_widget(self._combo)
        row = self._row_rect(option.rect)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        try:
            current = index.row() == self._combo.currentIndex()
            total_items = self._combo.count()
        except RuntimeError:
            current = False
            total_items = 0
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if enabled and (current or hovered):
            painter.setPen(Qt.PenStyle.NoPen)
            row_fill = (
                ("#EAF1FD" if current else "#F7F5EF")
                if light_theme
                else ("#EFF6FF" if current else "#F8FAFC")
            )
            painter.setBrush(QColor(row_fill))
            painter.drawRoundedRect(row, 6, 6)

        text_left = row.left() + 12
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        if icon is not None and not icon.isNull():
            icon_rect = QRectF(row.left() + 12, row.center().y() - 6, 12, 12)
            icon.paint(painter, icon_rect.toRect())
            text_left = icon_rect.right() + 8

        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        text_rect = row.adjusted(int(text_left - row.left()), 0, -68, 0)
        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        label = QFontMetrics(font).elidedText(
            label,
            Qt.TextElideMode.ElideRight,
            max(0, text_rect.width()),
        )
        label_color = (
            ("#3B82F6" if current and enabled else "#3D3B35")
            if light_theme
            else ("#2563EB" if current and enabled else "#3D3B35")
        )
        painter.setPen(QColor(label_color))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )

        btn_rect = self._delete_button_rect(option.rect)
        can_delete = total_items > 1 and enabled
        is_btn_hovered = can_delete and (self._hovered_btn_row == index.row())

        if not can_delete:
            painter.setPen(QPen(QColor("#DED8CB" if light_theme else "#CBD5E1"), 1))
            painter.setBrush(QColor("#F7F5EF" if light_theme else "#F1F5F9"))
            painter.drawRoundedRect(btn_rect, 4, 4)
            btn_font = painter.font()
            btn_font.setPixelSize(11)
            btn_font.setBold(False)
            painter.setFont(btn_font)
            painter.setPen(
                QColor(
                    "#77756D"
                    if is_analysis_light_widget(self._combo)
                    else "#94A3B8"
                )
            )
            painter.drawText(btn_rect, Qt.AlignmentFlag.AlignCenter, "删除")
        elif is_btn_hovered:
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
            try:
                total_items = combo.count()
            except RuntimeError:
                total_items = 0

            if event.type() == QEvent.Type.MouseMove:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                index = view.indexAt(pos)
                is_on_btn = False
                hovered_row = None
                if index.isValid() and (index.flags() & Qt.ItemFlag.ItemIsEnabled):
                    vrect = view.visualRect(index)
                    if self._delete_button_hit_rect(vrect).contains(pos):
                        is_on_btn = True
                        if total_items > 1:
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
                    if index.isValid() and (index.flags() & Qt.ItemFlag.ItemIsEnabled):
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
        if not (index.flags() & Qt.ItemFlag.ItemIsEnabled):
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


def _configure_review_version_selector(combo: QComboBox) -> _ReviewVersionSelectorDelegate:
    """Apply the Review version selector behavior with delete button support."""
    combo.setFixedHeight(32)
    combo.setProperty("reviewSelector", True)
    light_theme = is_analysis_light_widget(combo)
    combo.setProperty("analysisLightTheme", light_theme)
    delegate = _ReviewVersionSelectorDelegate(combo)
    combo.setItemDelegate(delegate)
    combo.setMaxVisibleItems(12)
    popup_view = combo.view()
    popup_view.setProperty("analysisLightTheme", light_theme)
    popup_view.viewport().setProperty("analysisLightTheme", light_theme)
    popup_view.setFrameShape(QFrame.Shape.NoFrame)
    popup_view.setSpacing(2)
    popup_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    popup_view.setAutoScroll(False)
    popup_view.setMouseTracking(True)
    if popup_view.viewport():
        popup_view.viewport().setMouseTracking(True)
        popup_view.viewport().installEventFilter(delegate)
    popup_window = popup_view.window()
    if popup_window is not None:
        popup_window.setObjectName("aoiRunComboPopup")
        popup_window.setProperty("reviewSelector", True)
        popup_window.setProperty("analysisLightTheme", light_theme)
        prepare_translucent_popup_window(popup_window)
    for widget in (combo, popup_window):
        if widget is None:
            continue
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    return delegate


class _ReviewRangeSlider(QWidget):
    """Two-handle frame range control used only by the Review surface."""

    range_changed = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewRangeSlider")
        self.setMinimumHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._minimum = 0
        # The mapping reference uses a 0–1200 frame video range: 001100 is
        # therefore rendered close to the right end of the track.
        self._maximum = 1200
        self._start = 120
        self._end = 1100
        self._active_handle = "start"

    @property
    def start_value(self) -> int:
        return self._start

    @property
    def end_value(self) -> int:
        return self._end

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        self._minimum = int(minimum)
        self._maximum = max(self._minimum + 1, int(maximum))
        self._start = max(self._minimum, min(self._start, self._maximum))
        self._end = max(self._start, min(self._end, self._maximum))
        self.update()

    def setValues(self, start: int, end: int) -> None:  # noqa: N802
        next_start = max(self._minimum, min(int(start), self._maximum))
        next_end = max(next_start, min(int(end), self._maximum))
        changed = (next_start, next_end) != (self._start, self._end)
        self._start, self._end = next_start, next_end
        self.update()
        if changed:
            self.range_changed.emit(self._start, self._end)

    def _track_bounds(self) -> tuple[float, float]:
        return 2.0, max(3.0, float(self.width() - 2))

    def _x_for_value(self, value: int) -> float:
        left, right = self._track_bounds()
        fraction = (value - self._minimum) / max(1, self._maximum - self._minimum)
        return left + (right - left) * max(0.0, min(1.0, fraction))

    def _value_for_x(self, x: float) -> int:
        left, right = self._track_bounds()
        fraction = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        return round(self._minimum + fraction * (self._maximum - self._minimum))

    def _set_from_x(self, x: float) -> None:
        value = self._value_for_x(x)
        if self._active_handle == "start":
            self.setValues(min(value, self._end), self._end)
        else:
            self.setValues(self._start, max(value, self._start))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        value_x = event.position().x()
        start_x = self._x_for_value(self._start)
        end_x = self._x_for_value(self._end)
        self._active_handle = "start" if abs(value_x - start_x) <= abs(value_x - end_x) else "end"
        self._set_from_x(value_x)
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._set_from_x(event.position().x())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center_y = self.height() / 2.0
        left, right = self._track_bounds()
        track = QRectF(left, center_y - 4.0, right - left, 8.0)
        light_theme = is_analysis_light_widget(self)
        accent = "#3B82F6" if light_theme else "#6D5BEF"

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#E6E1D7" if light_theme else "#E6EAF2"))
        painter.drawRoundedRect(track, 4, 4)
        active = QRectF(
            self._x_for_value(self._start),
            center_y - 4.0,
            max(1.0, self._x_for_value(self._end) - self._x_for_value(self._start)),
            8.0,
        )
        painter.setBrush(QColor(accent))
        painter.drawRoundedRect(active, 4, 4)

        for value in (self._start, self._end):
            x = self._x_for_value(value)
            painter.setBrush(QColor(accent))
            painter.drawEllipse(QPointF(x, center_y), 6.0, 6.0)
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawEllipse(QPointF(x, center_y), 2.5, 2.5)
        painter.end()


class _ReviewMappingTimelineCanvas(_Page6TimelineCanvas):
    """Review-only AOI timeline matching the Golden Page style with two lanes: 注视 and AOI."""

    LANES = ("注视", "AOI")
    # Keep all Review lanes on one quiet surface so the colored event/AOI
    # blocks remain the visual focus.  The shared Page5/6/8 family uses the
    # same background token; this explicit constant keeps Review's intent clear.
    _LANE_BACKGROUND_COLOR = "#F5F7FA"
    _EVENT_COLORS = {
        "fixation": QColor("#A855F7"),
        "blink": QColor("#E2E8F0"),
    }
    _EVENT_LANES = {"fixation": 0}

    # Retained compatibility heights for Epoch and tests
    _EPOCH_LABEL_LANE_Y = 88.0
    _EPOCH_LABEL_BAR_TOP_OFFSET = 4.0
    _EPOCH_LABEL_BAR_HEIGHT = 14.0
    _EPOCH_MARKER_GAP = 14.0
    _MARKER_HEIGHT = 18.0
    _MARKER_BOTTOM_PADDING = 4.0
    EPOCH_TIMELINE_HEIGHT = int(
        _EPOCH_LABEL_LANE_Y
        + _EPOCH_LABEL_BAR_TOP_OFFSET
        + _EPOCH_LABEL_BAR_HEIGHT
        + _EPOCH_MARKER_GAP
        + _MARKER_HEIGHT
        + _MARKER_BOTTOM_PADDING
    )

    seek_requested = Signal(int)
    # Carries ``(frame_index, fixation_ids)`` so a timeline click can both
    # seek the shared player and make overlap handling explicit in the Review
    # selector.  The visible timeline remains the same size and geometry.
    fixation_selection_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiPage6TimelineCanvas")
        self.setFixedHeight(104)
        self.setMinimumHeight(104)
        self.setMaximumHeight(104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._aois: tuple[object, ...] = ()
        self._fixations: tuple[object, ...] = ()
        self._source_event_spans: tuple[tuple[str, int, int], ...] = ()
        self._source_event_spans_projected = False
        self._epoch_spans: tuple[object, ...] = ()
        self._epoch_label_names: dict[str, str] = {}
        self._epoch_label_colors: dict[str, str] = {}
        self._show_epoch_axis = False
        # Review receives local decoder frame indices (0..N-1), while a
        # source-pinned external event DTO may carry the source's absolute
        # frame numbers.  Keep this conversion on the timeline boundary so
        # the widget never needs to inspect a CSV or guess a fixed offset.
        self._source_frame_index_base = 0
        self._source_fps = 0.0
        self._source_uses_frame_coordinate = False
        self._use_mapping_fixation_annotation_lane = False
        self._fixation_frame_index: TimelineIntervalIndex[tuple[int, object, int, int]] = (
            TimelineIntervalIndex()
        )
        self._review_paired_tracks_cache: tuple | None = None
        self._review_paired_track_index: TimelineIntervalIndex[tuple[int, tuple]] = (
            TimelineIntervalIndex()
        )
        self._review_events_token: tuple[object, ...] | None = None
        self._pinned_review_events: tuple[object, object] | None = None

    def set_aois(self, aois) -> None:
        self._aois = tuple(aois)
        self._invalidate_review_derived_tracks()
        self._invalidate_timeline_static_layer()
        self.update()

    def _lane_background_color(self, _index: int) -> QColor:
        if is_analysis_light_widget(self):
            return QColor("#F7F5EF")
        return QColor(self._LANE_BACKGROUND_COLOR)

    def set_current_recording(self, recording_id: str | None) -> None:
        next_recording_id = str(recording_id) if recording_id else None
        if next_recording_id != self._current_recording_id:
            if self._current_recording_id is not None or next_recording_id is None:
                self._projection_epoch += 1
                self._event_projection_token = None
                self._pinned_event_bounds = None
                self._review_events_token = None
                self._pinned_review_events = None
                self._event_spans = ()
                self._source_event_spans = ()
                self._source_event_spans_projected = False
                self._fixations = ()
                self._rebuild_fixation_frame_index()
                self._invalidate_review_derived_tracks()
                self._rebuild_event_interval_index()
                self._invalidate_timeline_static_layer()
        self._current_recording_id = next_recording_id
        self.update()

    @property
    def event_spans(self) -> tuple[tuple[str, int, int], ...]:
        """Return source event timestamps, independent of the mapped paint lane."""
        return self._source_event_spans

    def set_events(self, events, *, start_us: int = 0, end_us: int | None = None) -> None:
        events_seq = events if isinstance(events, (list, tuple)) else tuple(events or ())
        n_events = len(events_seq)
        first_event = events_seq[0] if n_events > 0 else None
        last_event = events_seq[-1] if n_events > 0 else None
        review_token = (
            self._projection_epoch,
            bool(self._source_uses_frame_coordinate),
            n_events,
            id(first_event) if first_event is not None else None,
            id(last_event) if last_event is not None else None,
            int(start_us),
            int(end_us) if end_us is not None else None,
        )
        if (
            getattr(self, "_review_events_token", None) is not None
            and self._review_events_token == review_token
        ):
            return

        # Review deliberately has only two visible lanes: fixation and AOI.
        # The shared event source also contains saccades (and occasionally
        # blink records), but passing those through would leave a saccade in
        # ``_event_spans`` while this canvas has no saccade lane.  Filter at
        # the Review input boundary so active-event labels and painting share
        # the same fixation-only contract.
        fixation_events = []
        for event in events_seq:
            normalized = self._normalize_event(event)
            if normalized is not None and normalized[0] == "fixation":
                fixation_events.append(event)
        projected_intervals = any(
            bool(getattr(event, "projected_interval", False))
            for event in fixation_events
        )
        super().set_events(fixation_events, start_us=start_us, end_us=end_us)
        if self._source_uses_frame_coordinate and not projected_intervals:
            # The external projection is source-scoped.  Its frame range is
            # authoritative for this video; a late/native event callback can
            # contain scene timestamps that are valid data but invalid in the
            # external pixel space.  Such rows remain in the controller DTO,
            # but are intentionally not painted on this source timeline.
            frame_spans: list[tuple[str, int, int]] = []
            for event in fixation_events:
                frame_span = self._event_frame_span(event)
                if frame_span is None:
                    continue
                start_frame, end_frame = frame_span
                start_us_from_frame = self._frame_to_time_us(start_frame)
                end_us_from_frame = self._frame_to_time_us(end_frame)
                if start_us_from_frame is None or end_us_from_frame is None:
                    continue
                if end_us_from_frame <= start_us_from_frame:
                    end_us_from_frame = max(
                        start_us_from_frame + 1,
                        self._frame_to_time_us(end_frame + 1) or start_us_from_frame + 1,
                    )
                frame_spans.append(
                    ("fixation", start_us_from_frame, end_us_from_frame)
                )
            self._event_spans = tuple(
                sorted(frame_spans, key=lambda span: (span[1], span[2], span[0]))
            )
        self._source_event_spans = self._event_spans
        self._source_event_spans_projected = projected_intervals
        self._duration_us = max(1, self._end_us - self._start_us)
        self._review_events_token = review_token
        self._pinned_review_events = (
            (first_event, last_event) if first_event is not None and last_event is not None else None
        )
        self._sync_playhead_timestamp()
        self._sync_annotation_lane_to_fixations()
        self._invalidate_review_derived_tracks()
        self._invalidate_timeline_static_layer()
        self.update()

    def clear_events(self) -> None:
        self._source_event_spans = ()
        self._source_event_spans_projected = False
        self._review_events_token = None
        self._pinned_review_events = None
        super().clear_events()
        self._sync_annotation_lane_to_fixations()
        self._invalidate_review_derived_tracks()
        self._invalidate_timeline_static_layer()
        self.update()

    def set_fixations(self, fixations) -> None:
        """Set the selected mapping's authoritative fixation/frame index."""
        incoming = tuple(fixations or ())
        frame_context = (
            self._total_frames,
            self._source_frame_index_base,
            self._source_uses_frame_coordinate,
        )
        # Review re-delivers the cached snapshot on every refresh; the index
        # is a pure function of these objects and the frame context.
        if (
            _same_objects(incoming, self._fixations)
            and frame_context == getattr(self, "_fixations_frame_context", None)
        ):
            return
        self._fixations_frame_context = frame_context
        self._fixations = incoming
        self._rebuild_fixation_frame_index()
        self._invalidate_review_derived_tracks()
        self._sync_annotation_lane_to_fixations()
        self._invalidate_timeline_static_layer()
        self.update()

    def _rebuild_fixation_frame_index(self) -> None:
        entries = []
        for ordinal, fixation in enumerate(self._fixations):
            span = self._fixation_span(fixation)
            if span is None:
                continue
            start, end = span
            entries.append((start, end + 1, (ordinal, fixation, start, end)))
        self._fixation_frame_index = TimelineIntervalIndex(entries)

    def _invalidate_review_derived_tracks(self) -> None:
        self._review_paired_tracks_cache = None
        self._review_paired_track_index = TimelineIntervalIndex()

    def _fixations_for_frame_range(
        self, start_frame: int, end_frame: int
    ) -> tuple[tuple[int, object, int, int], ...]:
        if end_frame <= start_frame:
            return ()
        rows = self._fixation_frame_index.query(start_frame, end_frame)
        return tuple(sorted(rows, key=lambda row: row[0]))

    def _sync_annotation_lane_to_fixations(self) -> None:
        """Paint the purple lane in the same frame coordinate as AOI/confidence.

        The Event Detection DTO retains its timestamp spans for provenance and
        compatibility.  Review's three painted lanes, however, describe the
        selected mapping version, whose fixation boundaries are frame-based.
        Projecting those frame bounds through the canvas duration keeps the
        purple, AOI, and confidence bars on the exact same x coordinates,
        including fixations with no AOI match.
        """
        if (
            self._source_uses_frame_coordinate
            and self._source_event_spans_projected
            and self._source_event_spans
        ):
            # Selected synchronized-source event projections already carry
            # exact external-clock endpoints.  Keep those boundaries through
            # the timeline paint model instead of replacing them with rounded
            # frame bins, which can create false positive overlaps.
            self._event_spans = self._source_event_spans
            self._rebuild_event_interval_index()
            self._invalidate_timeline_static_layer()
            return
        if (
            self._use_mapping_fixation_annotation_lane
            and self._fixations
            and self._total_frames > 0
        ):
            denominator = max(1, self._total_frames - 1)
            timeline_span = max(1, self._end_us - self._start_us)
            projected: list[tuple[str, int, int]] = []
            for fixation in self._fixations:
                fixation_span = self._fixation_span(fixation)
                if fixation_span is None:
                    continue
                start, end = fixation_span
                start_us = self._start_us + round(
                    timeline_span * start / denominator
                )
                end_us = self._start_us + round(
                    timeline_span * end / denominator
                )
                projected.append(
                    ("fixation", start_us, max(start_us + 1, end_us))
                )
            if projected:
                self._event_spans = tuple(projected)
                self._rebuild_event_interval_index()
                self._invalidate_timeline_static_layer()
                return
        # Keep event timestamps visible as a compatibility fallback until a
        # usable fixation index is available, or when a mapping has no rows.
        self._event_spans = self._source_event_spans
        self._rebuild_event_interval_index()
        self._invalidate_timeline_static_layer()

    def set_epoch_labels(self, labels) -> None:
        self._epoch_label_names = {
            str(getattr(label, "label_id", "")): self._epoch_label_name(label)
            for label in tuple(labels or ())
        }
        self._epoch_label_colors = {
            str(getattr(label, "label_id", "")): str(getattr(label, "color_hex", "#8065F4"))
            for label in tuple(labels or ())
        }
        self._invalidate_timeline_static_layer()
        self.update()

    def set_epoch_spans(self, spans) -> None:
        self._show_epoch_axis = True
        self._epoch_spans = tuple(spans or ())
        self._invalidate_timeline_static_layer()
        self.update()

    @staticmethod
    def _epoch_label_name(label) -> str:
        name = str(getattr(label, "name", "") or "")
        if " → " not in name:
            return name
        factor, level = name.split(" → ", 1)
        return f"{factor.strip()}({level.strip()})"

    def set_source(self, source) -> None:
        self._total_frames = max(0, int(getattr(source, "total_frames", 0) or 0))
        self._duration_us = max(1, int(getattr(source, "duration_us", 0) or 85_000_000))
        self._start_us = 0
        self._end_us = self._duration_us
        source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        source_kind = str(
            getattr(source, "analysis_source_kind", "original_scene")
            or "original_scene"
        ).strip()
        try:
            self._source_frame_index_base = int(
                getattr(source, "frame_index_base", 0) or 0
            )
        except (TypeError, ValueError):
            self._source_frame_index_base = 0
        try:
            self._source_fps = float(getattr(source, "fps", 0.0) or 0.0)
        except (TypeError, ValueError):
            self._source_fps = 0.0
        next_uses_frame = bool(
            source_id.startswith("sync:") or source_kind == "synced_external"
        )
        if (
            next_uses_frame != self._source_uses_frame_coordinate
            or self._source_frame_index_base != int(getattr(source, "frame_index_base", 0) or 0)
        ):
            self._projection_epoch += 1
            self._event_projection_token = None
            self._pinned_event_bounds = None
            self._review_events_token = None
            self._pinned_review_events = None
        self._source_uses_frame_coordinate = next_uses_frame
        self._playhead = min(self._playhead, max(0, self._total_frames - 1))
        self._current_recording_id = str(getattr(source, "recording_id", "") or "") or None
        self._update_canvas_width()
        self._sync_playhead_timestamp()
        self._rebuild_fixation_frame_index()
        self._invalidate_review_derived_tracks()
        self._sync_annotation_lane_to_fixations()
        self._invalidate_timeline_static_layer()
        self.update()

    def _local_source_frame(self, frame: object) -> int | None:
        """Convert a source DTO frame to the decoder-local frame index."""
        try:
            local = int(frame) - self._source_frame_index_base
        except (TypeError, ValueError):
            return None
        if self._total_frames <= 0 or not 0 <= local < self._total_frames:
            return None
        return local

    def _fixation_span(self, fixation: object) -> tuple[int, int] | None:
        """Return the local inclusive frame span shared by every Review lane."""
        if self._source_uses_frame_coordinate:
            start = self._local_source_frame(getattr(fixation, "start_frame", None))
            end = self._local_source_frame(getattr(fixation, "end_frame", None))
        else:
            try:
                start = int(getattr(fixation, "start_frame"))
                end = int(getattr(fixation, "end_frame"))
            except (TypeError, ValueError):
                start = end = None
        if start is None or end is None:
            return None
        if self._total_frames <= 0:
            start = max(0, int(start))
            end = max(start, int(end))
            return start, end
        limit = max(0, self._total_frames - 1)
        start = max(0, min(int(start), limit))
        end = max(start, min(int(end), limit))
        return start, end

    def _frame_to_time_us(self, frame: object) -> int | None:
        """Map a valid source frame to the timeline's local video clock."""
        local = self._local_source_frame(frame)
        if local is None:
            return None
        if self._source_fps > 0:
            return max(0, round(local / self._source_fps * 1_000_000))
        return max(
            0,
            round(
                self._duration_us * local / max(1, self._total_frames - 1)
            ),
        )

    def _event_frame_span(self, event: object) -> tuple[int, int] | None:
        """Return a clipped local frame span only when source conversion exists."""
        start = self._local_source_frame(getattr(event, "start_frame", None))
        end = self._local_source_frame(getattr(event, "end_frame", None))
        if start is None or end is None:
            return None
        return start, max(start, end)

    def set_playhead(self, frame_idx: int) -> None:
        previous_timestamp = self._playhead_us
        previous_event_type = self._event_type_at(previous_timestamp)
        self._playhead = max(0, min(int(frame_idx), max(0, self._total_frames - 1)))
        self._sync_playhead_timestamp()
        current_timestamp = self._playhead_us
        if current_timestamp != previous_timestamp:
            self._update_playhead_region(previous_timestamp, previous_event_type)
            self._update_playhead_region(
                current_timestamp,
                self._event_type_at(current_timestamp),
            )
            self.playhead_position_changed.emit(previous_timestamp, current_timestamp)

    def _sync_playhead_timestamp(self) -> None:
        previous_timestamp = self._playhead_us
        if self._total_frames <= 0:
            self._playhead_us = None
        else:
            span = max(1, self._end_us - self._start_us)
            timestamp = self._start_us + round(
                span * self._playhead / max(1, self._total_frames - 1)
            )
            self._playhead_us = max(self._start_us, min(timestamp, self._end_us))
        if self._playhead_us != previous_timestamp:
            self.playhead_timestamp_changed.emit(self._playhead_us)

    def _playhead_fraction(self, frame_idx: int | None = None) -> float:
        idx = self._playhead if frame_idx is None else frame_idx
        return max(0.0, min(1.0, int(idx) / max(1, self._total_frames - 1)))

    def _frame_x(self, frame_idx: int, left: float, width: float) -> float:
        return left + self._playhead_fraction(frame_idx) * width

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        plot_width = max(1.0, right - left)
        denominator = max(1, self._total_frames - 1)
        fraction = max(0.0, min(1.0, (event.position().x() - left) / plot_width))
        frame = round(fraction * denominator)
        click_x = float(event.position().x())

        hit_fixations: list[tuple[object, int, int]] = []
        for fixation in self._fixations:
            try:
                start = int(getattr(fixation, "start_frame"))
                end = int(getattr(fixation, "end_frame"))
            except (TypeError, ValueError):
                continue
            if self._source_uses_frame_coordinate:
                start = self._local_source_frame(start)
                end = self._local_source_frame(end)
            if start is None or end is None:
                continue
            start = max(0, min(start, denominator))
            end = max(start, min(end, denominator))
            x1 = left + plot_width * start / denominator
            x2 = left + plot_width * end / denominator
            visual_x1 = min(x1, x2) - 4.0
            visual_x2 = max(x1 + 6.0, x2 + 4.0)
            if visual_x1 <= click_x <= visual_x2:
                hit_fixations.append((fixation, start, end))

        matching_ids: list[str] = []
        if hit_fixations:
            def _visual_dist(item: tuple[object, int, int]) -> float:
                _x1 = left + plot_width * item[1] / denominator
                _x2 = left + plot_width * item[2] / denominator
                _cx = (_x1 + _x2) / 2.0
                return abs(click_x - _cx)

            covering = [
                item for item in hit_fixations
                if item[1] <= frame <= item[2]
            ]
            closest_item = min(hit_fixations, key=_visual_dist)
            closest_dist = _visual_dist(closest_item)

            if covering:
                if len(covering) == 1:
                    cov_dist = _visual_dist(covering[0])
                    if closest_item is not covering[0] and closest_dist < cov_dist - 2.0:
                        _best_fixation, best_start, best_end = closest_item
                        frame = max(best_start, min(frame, best_end))
                        matching_ids = [str(getattr(_best_fixation, "fixation_id", "") or "").strip()]
                    else:
                        _best_fixation, best_start, best_end = covering[0]
                        frame = max(best_start, min(frame, best_end))
                        matching_ids = [str(getattr(_best_fixation, "fixation_id", "") or "").strip()]
                else:
                    def _center_dist(item: tuple[object, int, int]) -> float:
                        center = (item[1] + item[2]) / 2.0
                        return abs(frame - center)

                    covering.sort(key=_center_dist)
                    _best_fixation, best_start, best_end = covering[0]
                    frame = max(best_start, min(frame, best_end))
                    matching_ids = [
                        str(getattr(item[0], "fixation_id", "") or "").strip()
                        for item in covering
                        if str(getattr(item[0], "fixation_id", "") or "").strip()
                    ]
            else:
                _best_fixation, best_start, best_end = closest_item
                frame = max(best_start, min(frame, best_end))
                matching_ids = [str(getattr(_best_fixation, "fixation_id", "") or "").strip()]

        self.set_playhead(frame)
        self.seek_requested.emit(frame)
        self.fixation_selection_requested.emit((frame, tuple(dict.fromkeys(matching_ids))))
        event.accept()

    def _match_aoi_for_assignment(
        self,
        aoi_id: str | None,
        semantic_label: str | None,
        aoi_by_id: dict[str, object],
    ) -> object | None:
        """Resolve only an explicit AOI-library ID.

        Semantic labels are evidence kept in the mapping DTO and operation
        panel, not an AOI attribution.  Inferring a library lane from a label
        such as ``laptop`` made a semantic-only candidate look like a confirmed
        AOI mapping in Review.
        """
        clean_aoi_id = str(aoi_id or "").strip()
        return aoi_by_id.get(clean_aoi_id) if clean_aoi_id else None

    @staticmethod
    def _format_tick(time_val: int) -> str:
        """Format the Page6 ruler's microsecond clock consistently at every scale."""
        return _Page6TimelineCanvas._format_tick(max(0, int(time_val)))


    def _plot_bounds(self) -> tuple[float, float]:
        left = 56.0
        right = max(left + 1.0, float(self.width() - 16))
        return left, right

    def _elapsed_marker_rect(self, playhead_x: float) -> QRectF:
        marker_y = max(
            0.0,
            float(self.height()) - self._MARKER_HEIGHT - self._MARKER_BOTTOM_PADDING,
        )
        if self._show_epoch_axis:
            label_bar_bottom = (
                self._EPOCH_LABEL_LANE_Y
                + self._EPOCH_LABEL_BAR_TOP_OFFSET
                + self._EPOCH_LABEL_BAR_HEIGHT
            )
            marker_y = max(marker_y, label_bar_bottom + self._EPOCH_MARKER_GAP)
        return QRectF(playhead_x - 42, marker_y, 84, self._MARKER_HEIGHT)

    def _fixation_fractions(self) -> tuple[float, ...]:
        values = []
        for fixation in self._fixations:
            start = getattr(fixation, "start_frame", None)
            end = getattr(fixation, "end_frame", None)
            if start is None or end is None:
                continue
            if self._source_uses_frame_coordinate:
                start = self._local_source_frame(start)
                end = self._local_source_frame(end)
            try:
                center = (int(start) + int(end)) / 2.0
            except (TypeError, ValueError):
                continue
            values.append(center / max(1, self._total_frames - 1))
        return tuple(max(0.0, min(1.0, value)) for value in values)

    def _track_values(self):
        if not self._fixations:
            return ()
        aoi_by_id = {
            str(getattr(aoi, "aoi_id", "") or "").strip(): aoi
            for aoi in self._aois
            if str(getattr(aoi, "aoi_id", "") or "").strip()
        }
        frames_by_aoi: dict[str, set[int]] = {}
        for fixation in self._fixations:
            for assignment in tuple(getattr(fixation, "assignments", ()) or ()):
                aoi_id = str(getattr(assignment, "aoi_id", "") or "").strip()
                frame_index = getattr(assignment, "frame_index", None)
                if not aoi_id or aoi_id not in aoi_by_id or frame_index is None:
                    continue
                if self._source_uses_frame_coordinate:
                    frame = self._local_source_frame(frame_index)
                else:
                    try:
                        frame = int(frame_index)
                    except (TypeError, ValueError):
                        frame = None
                if frame is None:
                    continue
                if 0 <= frame < max(1, self._total_frames):
                    frames_by_aoi.setdefault(aoi_id, set()).add(frame)

        palette = (
            ("#DDE5FF", "#4F46B5"),
            ("#E9E3FF", "#6D3EDB"),
            ("#D8F7E5", "#15803D"),
            ("#E0E6EF", "#475569"),
            ("#FFE4E6", "#BE123C"),
        )
        tracks = []
        for index, aoi_id in enumerate(sorted(frames_by_aoi)):
            frame_values = sorted(frames_by_aoi[aoi_id])
            if not frame_values:
                continue
            segments: list[tuple[int, int]] = []
            start = end = frame_values[0]
            for frame in frame_values[1:]:
                if frame <= end + 1:
                    end = frame
                else:
                    segments.append((start, end))
                    start = end = frame
            segments.append((start, end))
            aoi = aoi_by_id.get(aoi_id)
            name = str(getattr(aoi, "name", "") or aoi_id)
            custom_color = str(getattr(aoi, "color_hex", "") or "").strip()
            fill, text = palette[index % len(palette)]
            if custom_color:
                fill = custom_color
            for segment_start, segment_end in segments:
                tracks.append(
                    (
                        name,
                        fill,
                        text,
                        segment_start / max(1, self._total_frames - 1),
                        segment_end / max(1, self._total_frames - 1),
                    )
                )
        return tuple(tracks)

    def _paired_track_values(self):
        if self._review_paired_tracks_cache is None:
            self._review_paired_tracks_cache = self._build_paired_track_values()
            denominator = max(1, self._total_frames - 1)
            entries = []
            for ordinal, track in enumerate(self._review_paired_tracks_cache):
                start = max(0, min(denominator, round(track[3] * denominator)))
                end = max(start, min(denominator, round(track[4] * denominator)))
                entries.append((start, end + 1, (ordinal, track)))
            self._review_paired_track_index = TimelineIntervalIndex(entries)
        return self._review_paired_tracks_cache

    def _paired_tracks_for_frame_range(
        self, start_frame: int, end_frame: int
    ) -> tuple[tuple, ...]:
        self._paired_track_values()
        if end_frame <= start_frame:
            return ()
        rows = self._review_paired_track_index.query(start_frame, end_frame)
        return tuple(track for _ordinal, track in sorted(rows, key=lambda row: row[0]))

    def _visible_frame_bounds(self, tile_rect: QRectF | None) -> tuple[int, int]:
        denominator = max(0, self._total_frames - 1)
        if tile_rect is None:
            return 0, denominator + 1
        frame_range = self._timeline_frame_range_for_rect(tile_rect, padding_px=8.0)
        if frame_range is None:
            return 0, denominator + 1
        start, inclusive_end = frame_range
        return max(0, start), min(denominator + 1, inclusive_end + 1)

    def _build_paired_track_values(self):
        """Return AOI cards spanning the fixation they belong to, matched with AOI library."""
        if not self._fixations:
            return ()
        aoi_by_id = {
            str(getattr(aoi, "aoi_id", "") or "").strip(): aoi
            for aoi in self._aois
            if str(getattr(aoi, "aoi_id", "") or "").strip()
        }
        spans_by_aoi: dict[str, list[tuple[int, int, str, str]]] = {}
        for fixation in self._fixations:
            if self._source_uses_frame_coordinate:
                start = self._local_source_frame(getattr(fixation, "start_frame", None))
                end = self._local_source_frame(getattr(fixation, "end_frame", None))
            else:
                try:
                    start = int(getattr(fixation, "start_frame"))
                    end = int(getattr(fixation, "end_frame"))
                except (TypeError, ValueError):
                    start = end = None
            if start is None or end is None:
                continue
            start = max(0, min(start, max(0, self._total_frames - 1)))
            end = max(start, min(end, max(0, self._total_frames - 1)))

            effective_aoi_id = str(getattr(fixation, "effective_aoi_id", "") or "").strip()
            effective_decision = str(getattr(fixation, "effective_decision", "") or "").strip().upper()
            if effective_decision in {"MANUAL_UNASSIGNED", "NON_FIXATION", "UNASSIGNED"}:
                continue
            if effective_aoi_id:
                matched_aoi = self._match_aoi_for_assignment(
                    effective_aoi_id,
                    None,
                    aoi_by_id,
                )
                if matched_aoi is not None:
                    matched_id = str(getattr(matched_aoi, "aoi_id", "") or "")
                    name = str(getattr(matched_aoi, "name", "") or matched_id)
                    color = str(getattr(matched_aoi, "color_hex", "") or "#3B82F6").strip()
                    spans_by_aoi.setdefault(matched_id, []).append((start, end, name, color))
                    continue
                else:
                    spans_by_aoi.setdefault(effective_aoi_id, []).append(
                        (start, end, effective_aoi_id, "#3B82F6")
                    )
                    continue

            for assignment in tuple(getattr(fixation, "assignments", ()) or ()):
                assignment_status = str(getattr(assignment, "assignment_status", "") or "").upper()
                if assignment_status in {"UNASSIGNED", "MANUAL_UNASSIGNED"}:
                    continue
                aoi_id = str(getattr(assignment, "aoi_id", "") or "").strip()
                if not aoi_id:
                    continue
                matched_aoi = self._match_aoi_for_assignment(
                    aoi_id,
                    None,
                    aoi_by_id,
                )
                if matched_aoi is not None:
                    matched_id = str(getattr(matched_aoi, "aoi_id", "") or "")
                    name = str(getattr(matched_aoi, "name", "") or matched_id)
                    color = str(getattr(matched_aoi, "color_hex", "") or "#3B82F6").strip()
                    spans_by_aoi.setdefault(matched_id, []).append((start, end, name, color))
                else:
                    spans_by_aoi.setdefault(aoi_id, []).append(
                        (start, end, aoi_id, "#3B82F6")
                    )

        tracks = []
        denominator = max(1, self._total_frames - 1)
        for aoi_id in sorted(spans_by_aoi):
            items = sorted(spans_by_aoi[aoi_id], key=lambda x: (x[0], x[1]))
            merged: list[tuple[int, int, str, str]] = []
            for start, end, name, color in items:
                if merged and start <= merged[-1][1] + 1:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end), merged[-1][2], merged[-1][3])
                else:
                    merged.append((start, end, name, color))
            for start, end, name, color in merged:
                fill = color or "#3B82F6"
                text = "#FFFFFF"
                tracks.append((name, fill, text, start / denominator, end / denominator))
        return tuple(tracks)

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
        """Paint fixation attributions / AOI cards on Lane 1 ('AOI')."""
        if self._total_frames <= 0 and span <= 0:
            return
        frame_start, frame_end = self._visible_frame_bounds(tile_rect)

        # Lane 0 is 注视. If _event_spans is empty but _fixations exists, draw fixation intervals on Lane 0
        if not self._event_spans and self._fixations:
            denominator = max(1, self._total_frames - 1)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#A855F7"))
            if tile_rect is None:
                fixation_rows = self._fixations_for_frame_range(0, denominator + 1)
            else:
                fixation_rows = self._fixations_for_frame_range(frame_start, frame_end)
            for _ordinal, _fixation, start, end in fixation_rows:
                x1 = left + plot_width * start / denominator
                x2 = left + plot_width * end / denominator
                painter.drawRoundedRect(QRectF(x1, top + 0 * row_height + 4, max(4.0, x2 - x1), 10), 3, 3)

        # Lane 1 is AOI. Draw matched AOI cards and library reference markers
        aoi_lane_y = top + 1 * row_height + 2
        aoi_lane_h = row_height - 4
        timeline_tracks = (
            self._paired_track_values()
            if tile_rect is None
            else self._paired_tracks_for_frame_range(frame_start, frame_end)
        )

        # Paint AOI library reference markers on Lane 1
        if self._total_frames > 0:
            frame_width = plot_width / max(1, self._total_frames - 1)
            marker_width = max(8.0, min(18.0, frame_width * 4.0))
            for frame_idx, _name, color in self._aoi_markers():
                x = self._frame_x(frame_idx, left, plot_width)
                marker_x = max(left, min(right - marker_width, x - marker_width / 2.0))
                painter.setPen(QPen(QColor("#FFFFFF"), 1))
                painter.setBrush(color)
                painter.drawRoundedRect(
                    QRectF(marker_x, aoi_lane_y, marker_width, aoi_lane_h),
                    3,
                    3,
                )

        for name, fill, text, start_frac, end_frac in timeline_tracks:
            x = left + plot_width * start_frac
            width = max(6.0, plot_width * (end_frac - start_frac))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(QRectF(x, aoi_lane_y, width, aoi_lane_h), 4, 4)

            # Paint AOI type name label if wide enough
            if width >= 20.0:
                painter.save()
                font = painter.font()
                font.setPixelSize(10)
                font.setBold(True)
                painter.setFont(font)
                elided = painter.fontMetrics().elidedText(
                    name,
                    Qt.TextElideMode.ElideRight,
                    max(1, int(width - 4)),
                )
                painter.setPen(QColor(text))
                painter.drawText(
                    QRectF(x + 2, aoi_lane_y, max(1.0, width - 4), aoi_lane_h),
                    Qt.AlignmentFlag.AlignCenter,
                    elided,
                )
                painter.restore()

        if self._fixations and not timeline_tracks and not self._aoi_markers():
            painter.save()
            font = painter.font()
            font.setPixelSize(10)
            painter.setFont(font)
            painter.setPen(
                QColor("#77756D" if is_analysis_light_widget(self) else "#94A3B8")
            )
            painter.drawText(
                QRectF(left, aoi_lane_y, plot_width, aoi_lane_h),
                Qt.AlignmentFlag.AlignCenter,
                "当前 fixation 尚未匹配 AOI",
            )
            painter.restore()
        elif not self._fixations and not self._event_spans and not self._aoi_markers():
            painter.save()
            font = painter.font()
            font.setPixelSize(10)
            painter.setFont(font)
            painter.setPen(QColor("#94A3B8"))
            painter.drawText(
                QRectF(left, aoi_lane_y, plot_width, aoi_lane_h),
                Qt.AlignmentFlag.AlignCenter,
                "暂无 Review fixation 数据",
            )
            painter.restore()


class _ReviewConfidenceTimelineCanvas(_ReviewMappingTimelineCanvas):
    """Review-only timeline that adds a per-fixation mapping-confidence lane.

    Epoch reuses :class:`_ReviewMappingTimelineCanvas` with its own label lane,
    so the third lane lives on this Page7-specific subclass instead of changing
    the shared default lanes.  Colors express the V3 confidence category and
    the hover tooltip expresses the mapping status, so the lane never invents a
    category from a numeric score.
    """

    LANES = ("注视", "AOI", "置信度")
    _CONFIDENCE_LANE = 2
    _CONFIDENCE_OPACITY = 0.75
    _CONFIDENCE_LABELS = {"HIGH": "高", "MEDIUM": "中", "LOW": "低"}
    _CONFIDENCE_TEXTS = {"HIGH": "高置信度", "MEDIUM": "中置信度", "LOW": "低置信度"}
    _STATUS_TEXTS = {
        "MATCHED": "已匹配",
        "MATCHED_LOW": "已匹配（低证据）",
        "AMBIGUOUS": "模糊匹配",
        "NOT_MATCHED": "未匹配",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._use_mapping_fixation_annotation_lane = True
        self.setMouseTracking(True)

    # -- geometry helpers -------------------------------------------------
    def confidence_spans(self) -> tuple[tuple[object, int, int], ...]:
        """Return one unmerged span per fixation so no fixation is dropped.

        The AOI lane merges adjacent spans of the same AOI; the confidence lane
        must not, because every fixation carries its own decision.
        """
        spans: list[tuple[object, int, int]] = []
        for fixation in self._fixations:
            span = self._fixation_span(fixation)
            if span is None:
                continue
            spans.append((fixation, span[0], span[1]))
        return tuple(spans)

    @staticmethod
    def _confidence_level(fixation: object) -> str | None:
        level = str(
            getattr(fixation, "automatic_confidence_class", "") or ""
        ).strip().upper()
        return level if level in {"HIGH", "MEDIUM", "LOW"} else None

    @staticmethod
    def _automatic_confidence_visible(fixation: object) -> bool:
        status = str(getattr(fixation, "automatic_status", "") or "").strip().upper()
        return status in {"MATCHED", "MATCHED_LOW", "AMBIGUOUS"}

    @staticmethod
    def _manual_cleared(fixation: object) -> bool:
        decision = str(getattr(fixation, "effective_decision", "") or "").strip().upper()
        return decision in {"MANUAL_UNASSIGNED", "NON_FIXATION", "MANUAL_NON_FIXATION"}

    @classmethod
    def _confidence_visible(cls, fixation: object) -> bool:
        """Confidence lane mask: fixations that hit a library AOI, plus every
        fixation whose result came from human review.

        A fixation that never matched carries no AOI attribution, so painting
        its slot would just repeat a grey "无" chip across the unmatched
        stretches of the recording.  A manual decision is always shown (with
        the human-review marker) so a reassigned, added or cleared label is
        visible right after it is staged.
        """
        return cls._automatic_confidence_visible(fixation) or _review_manual_confirmed(fixation)

    def _confidence_tooltip(self, fixation: object) -> str:
        level = self._confidence_level(fixation)
        parts: list[str] = []
        if _review_manual_confirmed(fixation):
            if self._manual_cleared(fixation):
                parts.append("人工确认 · 已删除 AOI 标签")
            else:
                effective = str(getattr(fixation, "effective_aoi_id", "") or "").strip()
                parts.append(f"人工确认 · {effective}" if effective else "人工确认")
        confidence_text = self._CONFIDENCE_TEXTS.get(level, "无置信度")
        if _review_manual_confirmed(fixation):
            # "自动结果：高置信度" reads as one item, not "自动结果： · 高置信度".
            confidence_text = f"自动结果：{confidence_text}"
        parts.append(confidence_text)
        status = str(getattr(fixation, "automatic_status", "") or "").strip().upper()
        if status in self._STATUS_TEXTS:
            parts.append(self._STATUS_TEXTS[status])
        score = getattr(fixation, "automatic_confidence", None)
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            parts.append(f"match_score {float(score):.3f}")
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        if fixation_id:
            parts.append(fixation_id)
        return " · ".join(parts)

    def _fixation_at_x(self, x: float) -> object | None:
        if not self._fixations or self._total_frames <= 0:
            return None
        left = 0.0
        right = max(left + 20.0, float(self.width() - 10))
        fraction = max(0.0, min(1.0, (float(x) - left) / max(1.0, right - left)))
        frame = round(fraction * max(0, self._total_frames - 1))
        rows = self._fixation_frame_index.query(frame, frame + 1)
        for _ordinal, fixation, _start, _end in sorted(rows, key=lambda row: row[0]):
            return fixation
        return None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        super().mouseMoveEvent(event)
        fixation = self._fixation_at_x(event.position().x())
        if fixation is not None and not self._confidence_visible(fixation):
            # Masked slot: the lane paints nothing here, so hovering must not
            # invent confidence text either.  Clicking still selects the
            # fixation through the shared base-class interaction.
            self.setToolTip("")
            return
        self.setToolTip(self._confidence_tooltip(fixation) if fixation is not None else "")

    # -- painting ---------------------------------------------------------
    @staticmethod
    def _paint_manual_review_marker(painter: QPainter, slot: QRectF) -> None:
        _paint_manual_review_marker_impl(painter, slot)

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
        lane_y = top + self._CONFIDENCE_LANE * row_height + 2
        lane_height = row_height - 4
        denominator = max(1, self._total_frames - 1)
        painter.setPen(Qt.PenStyle.NoPen)
        if tile_rect is None:
            confidence_rows = self._fixations_for_frame_range(0, denominator + 1)
        else:
            start_frame, end_frame = self._visible_frame_bounds(tile_rect)
            confidence_rows = self._fixations_for_frame_range(start_frame, end_frame)
        for _ordinal, fixation, start, end in confidence_rows:
            if not self._confidence_visible(fixation):
                continue
            manual = _review_manual_confirmed(fixation)
            cleared = manual and self._manual_cleared(fixation)
            level = (
                self._confidence_level(fixation)
                if self._automatic_confidence_visible(fixation)
                else None
            )
            color = (
                manual_review_color("cleared")
                if cleared
                else confidence_level_color(level)
            )
            color.setAlphaF(self._CONFIDENCE_OPACITY)
            x1 = left + plot_width * start / denominator
            x2 = left + plot_width * end / denominator
            # Manual marks get a wider floor so a one-frame fixation's outline
            # and badge stay visible at the full-recording zoom.
            width = max(8.0 if manual else 4.0, x2 - x1)
            slot = QRectF(x1, lane_y, width, lane_height)
            painter.setBrush(color)
            painter.drawRoundedRect(slot, 4, 4)
            if manual:
                self._paint_manual_review_marker(painter, slot)
            if width < 18.0:
                continue
            if cleared:
                label = "删"
            elif manual and level is None:
                label = "人"
            else:
                label = self._CONFIDENCE_LABELS.get(level, "无")
            painter.save()
            font = painter.font()
            font.setPixelSize(10)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor("#334155"))
            painter.drawText(
                QRectF(x1 + 2, lane_y, max(1.0, width - 4), lane_height),
                Qt.AlignmentFlag.AlignCenter,
                label,
            )
            painter.restore()


def _paint_manual_review_marker_impl(painter: QPainter, slot: QRectF) -> None:
    """Outline + bottom-right triangle badge marking a human-review decision."""
    accent = manual_review_color("accent")
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(accent, 1.5))
    painter.drawRoundedRect(slot.adjusted(0.75, 0.75, -0.75, -0.75), 4, 4)
    size = max(3.0, min(8.0, slot.width() * 0.5, slot.height() * 0.6))
    corner = QPointF(slot.right() - 1.0, slot.bottom() - 1.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(accent)
    painter.drawPolygon(
        QPolygonF(
            [
                corner,
                QPointF(corner.x() - size, corner.y()),
                QPointF(corner.x(), corner.y() - size),
            ]
        )
    )
    painter.restore()



class _ReviewFixationFilmstripCanvas(_Page7FilmstripCanvas):
    """Review-only selector that keeps fixation selection non-contiguous."""

    fixation_selection_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewFrameSelector")
        # Two non-overlapping rows are reserved for the start/end frame
        # badges.  The thumbnails occupy the lower centre of the strip.
        self.setMinimumHeight(76)
        self.setMaximumHeight(76)
        self._fixations: tuple[object, ...] = ()
        self._selected_fixation_ids: tuple[str, ...] = ()
        self._selection_anchor_id: str | None = None

    def _filmstrip_geometry(self) -> tuple[float, float, float, float, float]:
        """Place thumbnails below two readable frame-label rows."""
        return 36.0, 32.0, 33.0, 72.0, 44.0

    def _selection_badges(
        self,
        selected_left: float,
        selected_right: float,
    ) -> tuple[QRectF, QRectF]:
        """Keep start/end badges separate even when handles are adjacent."""
        width = float(self.width())
        badge_width = 96.0
        left_start = max(4.0, min(width - badge_width - 4.0, selected_left - 18.0))
        left_end = max(4.0, min(width - badge_width - 4.0, selected_right - badge_width + 18.0))
        return (
            QRectF(left_start, 1.0, badge_width, 16.0),
            QRectF(left_end, 19.0, badge_width, 16.0),
        )

    def set_fixations(self, fixations) -> None:
        """Apply the complete fixation index returned by ReviewPort."""
        incoming = tuple(fixations or ())
        bounds = (self._frame_min, self._frame_max)
        if (
            _same_objects(incoming, getattr(self, "_fixations_input", ()))
            and bounds == getattr(self, "_fixations_input_bounds", None)
        ):
            return
        self._fixations_input = incoming
        self._fixations_input_bounds = bounds
        indexed = []
        for item in tuple(fixations or ()):
            fixation_id = str(getattr(item, "fixation_id", "") or "").strip()
            start = getattr(item, "start_frame", None)
            end = getattr(item, "end_frame", None)
            if not fixation_id or start is None or end is None:
                continue
            try:
                start_value, end_value = int(start), int(end)
            except (TypeError, ValueError):
                continue
            if end_value < self._frame_min or start_value > self._frame_max:
                continue
            start_value = max(self._frame_min, start_value)
            end_value = min(self._frame_max, end_value)
            if end_value < start_value:
                continue
            indexed.append((start_value, end_value, fixation_id, item))
        self._fixations = tuple(
            item for _start, _end, _id, item in sorted(indexed, key=lambda value: (value[0], value[1], value[2]))
        )
        available = {
            str(getattr(item, "fixation_id", "") or "").strip()
            for item in self._fixations
        }
        self._selected_fixation_ids = tuple(
            item for item in self._selected_fixation_ids if item in available
        )
        if self._selection_anchor_id not in available:
            self._selection_anchor_id = None
        self.update()

    @property
    def fixations(self) -> tuple[object, ...]:
        return self._fixations

    def set_selected_fixation_ids(self, fixation_ids, *, anchor_id: str | None = None) -> None:
        """Select fixation intervals and preserve gaps between them."""
        requested = tuple(dict.fromkeys(str(item).strip() for item in tuple(fixation_ids or ()) if str(item).strip()))
        available = {
            str(getattr(item, "fixation_id", "") or "").strip(): item
            for item in self._fixations
        }
        selected = tuple(item for item in requested if item in available)
        self._selected_fixation_ids = selected
        self._selection_anchor_id = anchor_id if anchor_id in available else (selected[-1] if selected else None)
        ranges = self._ranges_for_ids(selected)
        if ranges:
            super().set_selected_range(min(start for start, _end in ranges), max(end for _start, end in ranges))
        self.fixation_selection_changed.emit((selected, ranges))
        self.update()

    def selected_fixation_ids(self) -> tuple[str, ...]:
        return self._selected_fixation_ids

    def selected_frame_ranges(self) -> tuple[tuple[int, int], ...]:
        ranges = self._ranges_for_ids(self._selected_fixation_ids)
        return ranges or (self.selected_range(),)

    def _thumbnail_frame_index(self, tile_index: int) -> int:
        """Prefer a real fixation frame when a tile contains one.

        A fixed centre sample can miss a short fixation even though the tile
        visibly covers it.  Selecting the centre of the first overlapping
        fixation makes the reference strip useful for review while keeping
        the number of decoded thumbnails bounded to the eight visible tiles.
        """
        span = max(1, self._frame_max - self._frame_min)
        tile_start = self._frame_min + span * int(tile_index) / 8.0
        tile_end = self._frame_min + span * (int(tile_index) + 1) / 8.0
        candidates = []
        for fixation in self._fixations:
            try:
                start = int(getattr(fixation, "start_frame"))
                end = int(getattr(fixation, "end_frame"))
            except (TypeError, ValueError):
                continue
            if end >= tile_start and start <= tile_end:
                overlap = max(0.0, min(tile_end, end) - max(tile_start, start))
                candidates.append((-overlap, start, end))
        if candidates:
            _negative_overlap, start, end = min(candidates)
            return self._clamp(round((start + end) / 2.0))
        return super()._thumbnail_frame_index(tile_index)

    def _thumbnail_tint_for_tile(
        self,
        tile_index: int,
        frame_index: int,
        selected: bool,
    ) -> QColor | None:
        """Dim non-fixation samples while preserving selected fixation color."""
        if selected:
            return QColor(99, 91, 238, 78)
        in_fixation = False
        for item in self._fixations:
            try:
                start = int(getattr(item, "start_frame"))
                end = int(getattr(item, "end_frame"))
            except (TypeError, ValueError):
                continue
            if start <= frame_index <= end:
                in_fixation = True
                break
        return None if in_fixation else QColor(15, 23, 42, 135)

    def _tile_selected(
        self,
        tile_index: int,
        frame_index: int,
        x: float,
        tile_width: float,
        selected_left: float,
        selected_right: float,
    ) -> bool:
        # Keep gaps between Ctrl/Command-selected fixations visibly distinct;
        # the base class's min/max range would otherwise tint the unselected
        # interval as if it were part of the propagation request.
        if self._selected_fixation_ids:
            return any(
                int(getattr(item, "start_frame", -1))
                <= frame_index
                <= int(getattr(item, "end_frame", -1))
                for item in self._fixations
                if str(getattr(item, "fixation_id", "") or "")
                in self._selected_fixation_ids
            )
        return super()._tile_selected(
            tile_index,
            frame_index,
            x,
            tile_width,
            selected_left,
            selected_right,
        )

    def set_selected_range(self, start_frame: int, end_frame: int) -> None:
        # A manual boundary drag is an explicit frame selection, not the
        # previously selected fixation set.  Do not silently send stale IDs
        # with the new interval to the backend.
        self._selected_fixation_ids = ()
        self._selection_anchor_id = None
        super().set_selected_range(start_frame, end_frame)
        self.fixation_selection_changed.emit(((), (self.selected_range(),)))
        self.update()

    def _ranges_for_ids(self, fixation_ids: tuple[str, ...]) -> tuple[tuple[int, int], ...]:
        by_id = {
            str(getattr(item, "fixation_id", "") or "").strip(): item
            for item in self._fixations
        }
        raw = sorted(
            (
                int(getattr(by_id[item], "start_frame")),
                int(getattr(by_id[item], "end_frame")),
            )
            for item in fixation_ids
            if item in by_id
        )
        merged: list[tuple[int, int]] = []
        for start, end in raw:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return tuple(merged)

    def _fixation_at_x(self, x: float):
        frame = self._frame_from_x(x)
        for item in self._fixations:
            try:
                start = int(getattr(item, "start_frame"))
                end = int(getattr(item, "end_frame"))
            except (TypeError, ValueError):
                continue
            if start <= frame <= end:
                return item

        visual_hits: list[tuple[float, object]] = []
        for item in self._fixations:
            try:
                start = int(getattr(item, "start_frame"))
                end = int(getattr(item, "end_frame"))
            except (TypeError, ValueError):
                continue
            x1 = self._frame_to_x(start)
            x2 = max(x1 + 3.0, self._frame_to_x(end))
            if (x1 - 4.0) <= x <= (x2 + 4.0):
                center = (x1 + x2) / 2.0
                visual_hits.append((abs(x - center), item))

        if visual_hits:
            visual_hits.sort(key=lambda t: t[0])
            return visual_hits[0][1]

        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        x = event.position().x()
        y = event.position().y()
        start_x = self._frame_to_x(self._range_start)
        end_x = self._frame_to_x(self._range_end)

        # Clicks in the top badge area (< 36px) drag the range boundary handles
        if y < 36.0 and (abs(x - start_x) <= 12 or abs(x - end_x) <= 12):
            return super().mousePressEvent(event)

        fixation = self._fixation_at_x(x)
        if fixation is None:
            if abs(x - start_x) <= 12 or abs(x - end_x) <= 12:
                return super().mousePressEvent(event)
            self._selected_fixation_ids = ()
            self._selection_anchor_id = None
            self.fixation_selection_changed.emit(((), (self.selected_range(),)))
            return super().mousePressEvent(event)
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        ordered_ids = [
            str(getattr(item, "fixation_id", "") or "").strip()
            for item in self._fixations
        ]
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ShiftModifier and self._selection_anchor_id in ordered_ids:
            start_index = ordered_ids.index(self._selection_anchor_id)
            end_index = ordered_ids.index(fixation_id)
            selected = ordered_ids[min(start_index, end_index): max(start_index, end_index) + 1]
        elif modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            selected = list(self._selected_fixation_ids)
            if fixation_id in selected:
                selected.remove(fixation_id)
            else:
                selected.append(fixation_id)
        else:
            selected = [fixation_id]
        self.set_selected_fixation_ids(selected, anchor_id=fixation_id)
        self.frame_selected.emit(int(getattr(fixation, "start_frame")))
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self._fixations:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tile_top, tile_height, _handle_top, _handle_bottom, _ellipsis_y = self._filmstrip_geometry()
        selected = set(self._selected_fixation_ids)
        for fixation in self._fixations:
            start = int(getattr(fixation, "start_frame"))
            end = int(getattr(fixation, "end_frame"))
            x1 = self._frame_to_x(start)
            x2 = max(x1 + 3.0, self._frame_to_x(end))
            fixation_id = str(getattr(fixation, "fixation_id", "") or "")
            selected_color = (
                "#3B82F6" if is_analysis_light_widget(self) else "#6D5BEF"
            )
            unselected_color = (
                "#A8A297" if is_analysis_light_widget(self) else "#94A3B8"
            )
            color = QColor(selected_color if fixation_id in selected else unselected_color)
            color.setAlpha(90 if fixation_id in selected else 45)
            painter.setPen(QPen(color, 1.2))
            painter.setBrush(color)
            painter.drawRoundedRect(
                QRectF(x1, tile_top, max(3.0, x2 - x1), tile_height),
                4,
                4,
            )
        painter.end()


class _ReviewDraftQueueRow(QFrame):
    """Compact, non-modal row for one persisted Review draft."""

    withdraw_requested = Signal(str)
    retry_requested = Signal(str)

    _STATUS_LABELS = {
        "draft": "待处理",
        "pending": "待处理",
        "running": "执行中",
        "interrupted": "已中断，可重试",
        "failed": "执行失败",
        "cancelled": "已取消",
    }

    def __init__(self, draft: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewDraftQueueRow")
        # The queue is a status strip inside the one-third Review workspace.
        # Keep it to one compact row; the selected fixation/range is already
        # visible in the video and frame selector above.
        self.setMinimumHeight(30)
        self._draft_id = str(getattr(draft, "draft_id", "") or "").strip()
        status = str(getattr(draft, "status", "") or "").strip().lower()
        operation = str(getattr(draft, "operation", "") or "").strip().upper()
        # The pending queue owns the object-level UNASSIGN/REBUILD edits: they
        # are executable and withdrawable again, exactly like any pending row.
        operation_label = {
            "UNASSIGN": "解除关联",
            "REBUILD": "AOI 重建",
            "ASSIGN_FIXATION_AOI": "指定 fixation AOI",
            "MARK_NON_FIXATION": "移除 AOI 归因",
            "RESTORE_AUTO_DECISION": "恢复自动 AOI",
        }.get(operation, operation or "Review 修订")
        fixation_ids = tuple(getattr(draft, "fixation_ids", ()) or ())
        target_aoi = str(
            getattr(draft, "target_aoi_id", None)
            or getattr(draft, "source_aoi_id", None)
            or "未指定 AOI"
        )
        reference = getattr(draft, "reference", None)
        reference_id = str(getattr(reference, "reference_id", "") or "")

        layout = QGridLayout(self)
        layout.setContentsMargins(7, 3, 6, 3)
        layout.setHorizontalSpacing(5)
        layout.setVerticalSpacing(0)
        title = QLabel(
            f"{operation_label} · {target_aoi}",
            objectName="aoiReviewDraftQueueTitle",
        )
        # The title/meta/status are deliberately shrinkable.  The old
        # horizontal row let a long AOI/reference identifier consume the
        # whole item width and pushed the delete button behind the clipped
        # QListWidget viewport.
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta = QLabel(
            f"fixation {len(fixation_ids)}",
            objectName="aoiReviewDraftQueueMeta",
        )
        meta.setMinimumWidth(0)
        meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if reference_id:
            meta.setText(f"{meta.text()} · ref {reference_id[-10:]}")

        self.status_label = QLabel(
            self._STATUS_LABELS.get(status, status or "未知"),
            objectName="aoiReviewDraftQueueStatus",
        )
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )

        layout.addWidget(title, 0, 0)
        layout.addWidget(meta, 0, 1)
        layout.addWidget(self.status_label, 0, 2)
        layout.setColumnStretch(0, 3)
        layout.setColumnStretch(1, 2)
        layout.setColumnStretch(2, 1)

        # The persisted operation is still a reversible withdrawal (the
        # immutable audit row is retained), but the action in the Review
        # workspace is a deletion from the pending queue.  Make that intent
        # explicit for every pending item instead of exposing the internal
        # storage verb "撤回" to the operator.
        self.withdraw_button = QPushButton("删除")
        self.withdraw_button.setObjectName("aoiReviewDraftWithdrawButton")
        self.delete_button = self.withdraw_button
        self.withdraw_button.setAccessibleName(f"删除待处理 Review 修订 {self._draft_id}")
        self.withdraw_button.setToolTip(
            "删除这条待处理修订；当前有效 mapping 不变，历史记录仍可追溯。"
        )
        self.withdraw_button.clicked.connect(
            lambda: self.withdraw_requested.emit(self._draft_id)
        )
        self.withdraw_button.setFixedWidth(42)
        layout.addWidget(self.withdraw_button, 0, 3)

        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("aoiReviewDraftRetryButton")
        self.retry_button.setAccessibleName(f"重试 Review 修订 {self._draft_id}")
        self.retry_button.clicked.connect(
            lambda: self.retry_requested.emit(self._draft_id)
        )
        self.retry_button.setFixedWidth(42)
        layout.addWidget(self.retry_button, 0, 4)

        retryable = status in {"failed", "cancelled", "interrupted"} or bool(
            getattr(draft, "error_message", None)
        )
        self.retry_button.setVisible(retryable)
        self.withdraw_button.setVisible(
            status in {"draft", "pending", "failed", "cancelled", "interrupted"}
        )

        # Keep the action columns stable even when one of the two actions is
        # hidden.  This makes the delete affordance consistently appear at
        # the right edge of every pending row instead of moving with the
        # amount of metadata shown on the left.
        layout.setColumnMinimumWidth(3, 42)
        layout.setColumnMinimumWidth(4, 42 if retryable else 0)

    def set_actions_enabled(self, enabled: bool) -> None:
        # ``isVisible`` includes the visibility of every parent.  The queue is
        # often rendered while Page7 is still hidden, which would leave these
        # buttons disabled forever after the page becomes visible.  The local
        # hidden state is the stable source of truth for whether an action row
        # exposes a button.
        self.withdraw_button.setEnabled(
            bool(enabled) and not self.withdraw_button.isHidden()
        )
        self.retry_button.setEnabled(
            bool(enabled) and not self.retry_button.isHidden()
        )


# ---------------------------------------------------------------------------
# Page7 single-fixation revision presentation
# ---------------------------------------------------------------------------

_REVIEW_MANUAL_DECISIONS = frozenset(
    {
        "MANUAL_AOI",
        "MANUAL",
        "NON_FIXATION",
        "MANUAL_NON_FIXATION",
        "MANUAL_UNASSIGNED",
    }
)
_REVIEW_LEVEL_TEXT = {"HIGH": "高", "MEDIUM": "中", "LOW": "低"}


def _review_manual_confirmed(fixation: object | None) -> bool:
    """Whether the fixation's effective result came from human review."""
    if fixation is None:
        return False
    source = str(getattr(fixation, "decision_source", "") or "").strip().upper()
    decision = str(getattr(fixation, "effective_decision", "") or "").strip().upper()
    return source == "MANUAL" or decision in _REVIEW_MANUAL_DECISIONS


def _review_fixation_number_text(fixation: object | None) -> tuple[str, str]:
    """Return (display number, full fixation id).

    The number comes from the stable fixation identity, never from the row
    position of a filtered list.
    """
    fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
    if not fixation_id:
        return "Fixation —", ""
    digits = re.findall(r"\d+", fixation_id)
    if digits:
        try:
            return f"Fixation {int(digits[-1]):03d}", fixation_id
        except ValueError:
            pass
    return fixation_id[:8], fixation_id


def _review_effective_aoi_text(fixation: object | None) -> tuple[str, str | None]:
    """Return (summary text, effective AOI id) for the workspace's first row.

    A confirmed manual clear is an explicit result: this helper never falls
    back to the original automatic AOI once the operator removed it.
    """
    if fixation is None:
        return "无 fixation", None
    decision = str(getattr(fixation, "effective_decision", "") or "").strip().upper()
    effective_aoi = str(getattr(fixation, "effective_aoi_id", "") or "").strip() or None
    if decision == "MANUAL_UNASSIGNED":
        return "未分配", None
    if decision in {"NON_FIXATION", "MANUAL_NON_FIXATION"}:
        return "非 fixation", None
    if effective_aoi:
        return effective_aoi, effective_aoi
    if decision in {"MANUAL_AOI", "MANUAL"}:
        return "未分配", None
    status = str(getattr(fixation, "automatic_status", "") or "").strip().upper()
    if status == "AMBIGUOUS":
        return "歧义（未确认）", None
    return "未匹配", None


def _review_confidence_presentation(fixation: object | None) -> tuple[str, str, str]:
    """Return (badge text, shared-palette color, tooltip) for one fixation.

    The badge colour always comes from the shared confidence palette.  Human
    confirmations reuse the highest-confidence green but are labelled
    "人工确认", and the original automatic category, score and reason stay in
    the tooltip: a manual edit must never masquerade as model confidence.
    """
    if fixation is None:
        return "无", CONFIDENCE_LEVEL_COLORS["missing"], "当前帧没有 fixation"
    level = str(getattr(fixation, "automatic_confidence_class", "") or "").strip().upper()
    level_text = _REVIEW_LEVEL_TEXT.get(level)
    score = getattr(fixation, "automatic_confidence", None)
    automatic_aoi = str(getattr(fixation, "automatic_aoi_id", "") or "").strip() or "无"
    automatic_status = str(getattr(fixation, "automatic_status", "") or "").strip() or "AUTO"
    reason = str(getattr(fixation, "automatic_reason", "") or "").strip()
    evidence = f"原自动结果 {automatic_aoi} · {automatic_status}"
    evidence += f" · {level_text}置信度" if level_text else " · 无置信度"
    if isinstance(score, (int, float)) and not isinstance(score, bool):
        evidence += f" · match_score {float(score):.3f}"
    if reason:
        evidence += f" · {reason}"
    if _review_manual_confirmed(fixation):
        return (
            "人工确认",
            CONFIDENCE_LEVEL_COLORS["high"],
            f"人工确认 · {evidence}",
        )
    if level_text:
        return (
            level_text,
            CONFIDENCE_LEVEL_COLORS[level.lower()],
            f"自动 {level_text}置信度 · {evidence}",
        )
    return (
        "无",
        CONFIDENCE_LEVEL_COLORS["missing"],
        f"无置信度（结果缺少 V3 置信类别）· {evidence}",
    )


class _ReviewFixationRevisionWorkspace(QFrame):
    """Compact Page7 workspace for revising exactly one fixation.

    The first row always presents the *effective* state that is currently
    saved.  An edit/delete choice stays a local draft and is shown only in the
    preview line below, so an unconfirmed choice can never look like a
    persisted result.  Saving itself is owned by the page/controller; this
    widget only reports what the operator asked for.
    """

    edit_requested = Signal()
    delete_requested = Signal()
    confirm_requested = Signal(str, str)
    cancel_requested = Signal()
    status_changed = Signal(str, str)

    ASSIGN_OPERATION = "ASSIGN_FIXATION_AOI"
    # "删除" clears the fixation's AOI label whatever produced it (automatic,
    # manually reassigned or manually added): the commit stages a
    # fixation-level UNASSIGN (effective decision MANUAL_UNASSIGNED), so the
    # automatic result stays suppressed in every later version.  Restoring the
    # automatic result is a separate operation (RESTORE_AUTO_DECISION).
    DELETE_OPERATION = "UNASSIGN_FIXATION_AOI"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewFixationWorkspace")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._fixation = None
        self._paused = False
        self._saving = False
        # The single-fixation commit entry (ReviewPlanGap: commit_fixation_review)
        # is not part of the landed port yet.  Until it is, the workspace keeps
        # offering the existing staged-draft path and says so explicitly.
        self._commit_available = False
        self._targets: dict[str, tuple[str, str]] = {}
        self._active_target_aoi_id: str | None = None
        self._draft_operation: str | None = None
        self._draft_fixation_id: str | None = None
        self._draft_target_aoi_id: str | None = None
        self._staged_draft_id: str | None = None
        # Set when the operator confirms while the film is still playing; the
        # page submits it right after the pause-and-freeze chain lands.
        self._auto_confirm_pending = False
        self._build_ui()
        self._refresh()

    # -- construction -----------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # Header row: left side has 当前 AOI & Circle_Card, right side has 当前 Fixation & Fixation 199
        info_row = QHBoxLayout()
        info_row.setContentsMargins(0, 0, 0, 0)
        info_row.setSpacing(8)

        # Left column: 当前 AOI
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(2)
        self.target_aoi_title = QLabel("当前 AOI")
        self.target_aoi_title.setObjectName("aoiReviewSectionLabel")
        left_col.addWidget(self.target_aoi_title)

        aoi_row = QHBoxLayout()
        aoi_row.setContentsMargins(0, 0, 0, 0)
        aoi_row.setSpacing(6)
        self.target_swatch = QLabel()
        self.target_swatch.setObjectName("aoiReviewTargetSwatch")
        self.target_swatch.setFixedSize(10, 10)
        self.target_swatch.hide()
        aoi_row.addWidget(self.target_swatch)
        self.target_name_label = QLabel("未选择")
        self.target_name_label.setObjectName("aoiReviewSelectedAoiName")
        self.target_name_label.setMinimumWidth(0)
        self.target_name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        aoi_row.addWidget(self.target_name_label, 1)
        left_col.addLayout(aoi_row)
        info_row.addLayout(left_col, 1)

        # Right column: 当前 Fixation
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(2)
        self.fixation_title = QLabel("当前 Fixation")
        self.fixation_title.setObjectName("aoiReviewSectionLabel")
        self.fixation_title.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        right_col.addWidget(self.fixation_title)

        self.fixation_number = QLabel("Fixation —")
        self.fixation_number.setObjectName("aoiReviewFixationNumber")
        self.fixation_number.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.fixation_number.setMinimumWidth(0)
        self.fixation_number.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        right_col.addWidget(self.fixation_number)
        info_row.addLayout(right_col, 1)

        layout.addLayout(info_row)
        layout.addSpacing(4)
        # Effective-result handles stay updated for integrations and tests but
        # are no longer painted: the current AOI and the fixation number are
        # the only two facts this panel needs to show.
        # These compatibility handles are intentionally outside the layout.
        # Give them an owner so they cannot become independent native windows.
        self.effective_swatch = QLabel(self)
        self.effective_swatch.setObjectName("aoiReviewEffectiveAoiSwatch")
        self.effective_swatch.setFixedSize(10, 10)
        self.effective_swatch.hide()
        self.effective_aoi = QLabel("无 fixation", self)
        self.effective_aoi.setObjectName("aoiReviewEffectiveAoi")
        self.effective_aoi.setMinimumWidth(0)
        self.effective_aoi.hide()
        self.confidence_badge = QLabel("无", self)
        self.confidence_badge.setObjectName("aoiReviewConfidenceBadge")
        self.confidence_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.confidence_badge.setMinimumWidth(38)
        self.confidence_badge.hide()

        # The two fixation-level actions stay on one equal-width row and
        # can never exceed the panel width.
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setHorizontalSpacing(8)
        actions.setVerticalSpacing(0)
        self.confirm_button = QPushButton("确认修改")
        self.confirm_button.setObjectName("aoiReviewConfirmFixationButton")
        self.confirm_button.clicked.connect(self._on_confirm)
        actions.addWidget(self.confirm_button, 0, 0)
        self.delete_button = QPushButton("删除")
        self.delete_button.setObjectName("aoiReviewDeleteFixationButton")
        self.delete_button.setAccessibleName("删除当前 fixation 的 AOI 标签")
        self.delete_button.clicked.connect(self._on_delete)
        actions.addWidget(self.delete_button, 0, 1)
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(1, 1)
        layout.addLayout(actions)

        # Transient operation feedback (commit progress, blocking reasons).
        # Hidden until something actually happens; regular flow states such
        # as a frozen fixation are expressed by the widgets themselves.
        self.feedback_label = QLabel("")
        self.feedback_label.setObjectName("aoiReviewFixationFeedback")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setMinimumWidth(0)
        self.feedback_label.hide()
        layout.addWidget(self.feedback_label)

        self.cancel_button = QPushButton("取消修改")
        self.cancel_button.setObjectName("aoiReviewCancelFixationButton")
        self.cancel_button.clicked.connect(self._on_cancel)
        self.cancel_button.hide()
        layout.addWidget(self.cancel_button)

        # Dropdown combo is kept hidden to satisfy user's requirement:
        # "不需要这个下拉菜单选项了，直接在上方的 AOI library 中进行选中即可"
        # We keep the object instantiated for seamless internal and test compatibility.
        self.target_combo = AoiRunComboBox(self)
        self.target_combo.setObjectName("aoiReviewTargetAoiCombo")
        self.target_combo.setAccessibleName("人工修订的目标 AOI")
        _configure_review_selector(self.target_combo)
        self.target_combo.setFixedHeight(36)
        self.target_combo.setMinimumWidth(0)
        self.target_combo.currentIndexChanged.connect(self._on_target_changed)
        self.target_combo.hide()

        self.preview = QLabel("", self)
        self.preview.setObjectName("aoiReviewPendingPreview")
        self.preview.setWordWrap(True)
        self.preview.setMinimumWidth(0)
        self.preview.hide()

    # -- state ------------------------------------------------------------
    @property
    def fixation(self) -> object | None:
        return self._fixation

    @property
    def has_draft(self) -> bool:
        return self._draft_operation is not None

    @property
    def draft_operation(self) -> str | None:
        return self._draft_operation

    @property
    def draft_fixation_id(self) -> str | None:
        return self._draft_fixation_id

    @property
    def active_target_aoi_id(self) -> str | None:
        return self._active_target_aoi_id

    def set_active_target_aoi(self, aoi_id: str | None) -> None:
        normalized = str(aoi_id or "").strip() or None
        self._active_target_aoi_id = normalized
        self._select_target(normalized)
        if self._draft_operation == self.ASSIGN_OPERATION:
            self._draft_target_aoi_id = normalized
        self._refresh()

    @property
    def selected_target_aoi_id(self) -> str | None:
        value = self.target_combo.currentData()
        if value:
            return str(value).strip()
        if self._active_target_aoi_id:
            return self._active_target_aoi_id
        return None

    @property
    def draft_is_stale(self) -> bool:
        """A draft is stale once the workspace points at another fixation."""
        if not self.has_draft:
            return False
        current_id = str(getattr(self._fixation, "fixation_id", "") or "").strip()
        return bool(self._draft_fixation_id) and current_id != self._draft_fixation_id

    def set_fixation(self, fixation: object | None) -> None:
        self._fixation = fixation
        if self.draft_is_stale:
            # A draft can only be confirmed on the fixation it was frozen on.
            # Abandon it automatically when the workspace moves on so a
            # leftover draft can never silently disable the confirm button.
            self.clear_draft()
            self.status_changed.emit(
                "已放弃过期草稿",
                "上一次未完成的修订草稿已随 fixation 切换自动放弃，可继续新的标记。",
            )
        self._refresh()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._refresh()

    def set_saving(self, saving: bool) -> None:
        self._saving = bool(saving)
        self._refresh()

    def set_feedback(self, text: str) -> None:
        """Show one transient operation result line (hidden when empty)."""
        normalized = str(text or "").strip()
        if "从任意版本开始" in normalized or "可开始审核" in normalized or "不可变父版本" in normalized:
            normalized = ""
        self.feedback_label.setText(normalized)
        self.feedback_label.setToolTip(normalized)
        self.feedback_label.setVisible(bool(normalized))

    def set_commit_available(self, available: bool) -> None:
        self._commit_available = bool(available)
        self._refresh()

    @property
    def commit_available(self) -> bool:
        return self._commit_available

    def set_targets(self, aois) -> None:
        """Fill the target selector from the real project AOI Library."""
        entries: dict[str, tuple[str, str]] = {}
        for aoi in tuple(aois or ()):
            aoi_id = str(getattr(aoi, "aoi_id", "") or "").strip()
            if not aoi_id:
                continue
            name = str(getattr(aoi, "name", "") or aoi_id).strip() or aoi_id
            color = str(getattr(aoi, "color_hex", "") or "").strip()
            entries[aoi_id] = (name, color)
        self._targets = entries
        self._reload_target_combo()
        if self._active_target_aoi_id and self._active_target_aoi_id in self._targets:
            self._update_target_presentation(self._active_target_aoi_id)
        self._refresh()

    def _reload_target_combo(self) -> None:
        previous = self.selected_target_aoi_id
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for aoi_id in sorted(self._targets, key=lambda key: self._targets[key][0].lower()):
            name, _color = self._targets[aoi_id]
            self.target_combo.addItem(name, aoi_id)
        self.target_combo.blockSignals(False)
        if previous and previous in self._targets:
            self._select_target(previous)

    def _select_target(self, aoi_id: str | None) -> None:
        normalized = str(aoi_id or "").strip()
        index = self.target_combo.findData(normalized) if normalized else -1
        self.target_combo.blockSignals(True)
        self.target_combo.setCurrentIndex(index)
        self.target_combo.blockSignals(False)
        self._update_target_presentation(normalized)

    def _update_target_presentation(self, aoi_id: str | None) -> None:
        normalized = str(aoi_id or "").strip()
        if normalized and normalized in self._targets:
            name, color = self._targets[normalized]
            # The panel shows the human name only once; the internal id lives
            # in the tooltip so it can never crowd the narrow card.
            self.target_name_label.setText(name or normalized)
            self.target_name_label.setToolTip(
                f"{name} · {normalized}" if name != normalized else normalized
            )
            if color:
                self.target_swatch.setStyleSheet(
                    f"background-color: {color}; border-radius: 5px;"
                )
                self.target_swatch.show()
            else:
                self.target_swatch.hide()
        elif normalized:
            self.target_name_label.setText(normalized)
            self.target_name_label.setToolTip(normalized)
            self.target_swatch.hide()
        else:
            self.target_name_label.setText("未选择")
            self.target_name_label.setToolTip("")
            self.target_swatch.hide()

    # -- drafts -----------------------------------------------------------
    def begin_draft(self, operation: str) -> bool:
        """Freeze the current fixation as a local, unconfirmed revision draft."""
        normalized = str(operation or "").strip().upper()
        if normalized not in {self.ASSIGN_OPERATION, self.DELETE_OPERATION}:
            return False
        fixation = self._fixation
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        if fixation is None or not fixation_id:
            self.status_changed.emit(
                "需要明确选择 fixation",
                "当前帧没有唯一 fixation；请在时间轴或 fixation 条带中选择一个。",
            )
            return False
        if not self._paused:
            self.status_changed.emit(
                "请先暂停视频",
                "人工修订必须以一个暂停帧上的固定 fixation 为目标。",
            )
            return False
        if normalized == self.ASSIGN_OPERATION and not self._targets:
            self.status_changed.emit(
                "AOI Library 为空",
                "请先在当前项目定义至少一个 AOI，再指定 fixation 的目标 AOI。",
            )
            return False
        self._draft_operation = normalized
        self._draft_fixation_id = fixation_id
        self._staged_draft_id = None
        if normalized == self.ASSIGN_OPERATION:
            if self._active_target_aoi_id:
                self._draft_target_aoi_id = self._active_target_aoi_id
            else:
                effective = str(getattr(fixation, "effective_aoi_id", "") or "").strip()
                self._draft_target_aoi_id = effective or None
            self._select_target(self._draft_target_aoi_id)
        else:
            self._draft_target_aoi_id = None
        if normalized == self.ASSIGN_OPERATION:
            self.status_changed.emit(
                "已冻结 fixation",
                "点击“确认修改”把上方选中的 AOI 应用到该 fixation；确认前不会改变已生效结果。",
            )
        elif self._commit_available:
            self.status_changed.emit(
                "正在删除 fixation 的 AOI 标签",
                "确认后清除该 fixation 的 AOI 标签（自动生成、人工修改或人工添加的都会清除）；"
                "fixation 本身与原始证据保留。",
            )
        else:
            # Surface the wiring gap where the operator just acted instead of
            # only in a disabled-button tooltip.  The backend operation exists;
            # what is missing is the single-fixation commit entry point.
            self.status_changed.emit(
                "删除入口尚未接线（草稿可取消）",
                "后端已支持 fixation 级清除 AOI（UNASSIGN_FIXATION_AOI），"
                "但单条提交入口尚未接线，确认按钮保持禁用；"
                "不会改用 MARK_NON_FIXATION 代替。",
            )
        self._refresh()
        return True

    def clear_draft(self) -> None:
        self._draft_operation = None
        self._draft_fixation_id = None
        self._draft_target_aoi_id = None
        self._staged_draft_id = None
        self._refresh()

    def mark_staged(self, draft_id: str) -> None:
        """Record that the frozen revision became a durable pending draft."""
        self._staged_draft_id = str(draft_id or "").strip() or None
        self._draft_operation = None
        self._draft_fixation_id = None
        self._draft_target_aoi_id = None
        self._refresh()

    # -- slots ------------------------------------------------------------
    def _on_delete(self) -> None:
        if self._paused:
            self.begin_draft(self.DELETE_OPERATION)
            return
        self.delete_requested.emit()

    def _on_confirm(self) -> None:
        if self._saving:
            return
        if self.draft_is_stale:
            # Defensive: set_fixation already abandons stale drafts on the
            # switch.  If one still lingers here, drop it and invite the
            # operator to start a fresh mark instead of silently ignoring.
            self.clear_draft()
            self.status_changed.emit(
                "已放弃过期草稿",
                "上一次未完成的修订草稿已随 fixation 切换自动放弃，可继续新的标记。",
            )
            return
        if self._fixation is None:
            return
        if not self._paused:
            if self.has_draft:
                # A draft pins a frozen fixation; never submit it while the
                # film moves.  The operator returns to the frame or cancels.
                return
            # One-click confirm during playback: reuse the page's pause-and-
            # freeze chain (edit path) and submit once the frame is frozen.
            self._auto_confirm_pending = True
            self.edit_requested.emit()
            return
        self.confirm_now()

    def confirm_now(self) -> None:
        """Emit the pending confirm with the frozen frame's identity."""
        if self._saving or not self._paused:
            return
        if self.draft_is_stale:
            # Defensive fallback mirroring _on_confirm: never leave a stale
            # draft blocking the confirm button without telling the operator.
            self.clear_draft()
            self.status_changed.emit(
                "已放弃过期草稿",
                "上一次未完成的修订草稿已随 fixation 切换自动放弃，可继续新的标记。",
            )
            return
        if self._fixation is None:
            return
        operation = self._draft_operation or (
            self.ASSIGN_OPERATION if self._active_target_aoi_id else ""
        )
        if not operation:
            self.status_changed.emit(
                "未选择 AOI",
                "请先在上方 AOI Library 选择要指派的目标 AOI。",
            )
            return
        if operation == self.ASSIGN_OPERATION:
            target = self._draft_target_aoi_id or self._active_target_aoi_id or ""
        else:
            target = ""
        self.confirm_requested.emit(operation, str(target or ""))

    def consume_pending_auto_confirm(self) -> bool:
        """Return and clear the flag set while the film was still playing."""
        pending = self._auto_confirm_pending
        self._auto_confirm_pending = False
        return pending

    def _on_cancel(self) -> None:
        if not self.has_draft:
            return
        self.clear_draft()
        self.status_changed.emit(
            "已取消本次修改",
            "保留当前已生效的 fixation 结果；没有写入任何版本。",
        )
        self.cancel_requested.emit()

    def _on_target_changed(self, _index: int) -> None:
        value = self.target_combo.currentData()
        normalized = str(value).strip() if value else None
        if self._draft_operation == self.ASSIGN_OPERATION:
            self._draft_target_aoi_id = normalized
        self._update_target_presentation(normalized)
        self._refresh()

    # -- presentation -----------------------------------------------------
    def _target_text(self, aoi_id: str | None) -> str:
        normalized = str(aoi_id or "").strip()
        if not normalized:
            return "未选择"
        name, _color = self._targets.get(normalized, (normalized, ""))
        return f"{name} ({normalized})" if name != normalized else normalized

    def _current_effective_text(self) -> str:
        text, aoi_id = _review_effective_aoi_text(self._fixation)
        if aoi_id:
            name, _color = self._targets.get(aoi_id, (aoi_id, ""))
            return name if name else aoi_id
        return text

    def can_confirm(self) -> bool:
        """Whether the current draft may be handed to the page for saving.

        Playback does not block the request: the page pauses first and the
        confirmed draft lands on the frozen frame afterwards.
        """
        if self._saving or self.draft_is_stale:
            return False
        if self._fixation is None:
            return False
        if self._draft_operation == self.DELETE_OPERATION:
            return self._commit_available
        if self._draft_operation == self.ASSIGN_OPERATION:
            return bool(self._draft_target_aoi_id)
        if bool(self._active_target_aoi_id):
            return True
        return False

    def _refresh(self) -> None:
        fixation = self._fixation
        number_text, full_id = _review_fixation_number_text(fixation)
        self.fixation_number.setText(number_text)
        self.fixation_number.setToolTip(full_id or "当前帧没有 fixation")
        effective_text, effective_aoi_id = _review_effective_aoi_text(fixation)
        if effective_aoi_id:
            name, color = self._targets.get(effective_aoi_id, (effective_aoi_id, ""))
            self.effective_aoi.setText(name or effective_aoi_id)
            self.effective_aoi.setToolTip(
                f"{name or effective_aoi_id} · {effective_aoi_id}"
            )
            if color:
                self.effective_swatch.setStyleSheet(
                    f"background-color: {color}; border-radius: 5px;"
                )
        else:
            self.effective_aoi.setText(effective_text)
            self.effective_aoi.setToolTip(effective_text)
            self.effective_swatch.hide()

        # The summary swatch was removed from the visible workspace.  Keep
        # its color updated without showing it or taking keyboard focus.
        self.effective_swatch.hide()

        badge_text, badge_color, badge_tip = _review_confidence_presentation(fixation)
        self.confidence_badge.setText(badge_text)
        self.confidence_badge.setToolTip(badge_tip)
        self.confidence_badge.setStyleSheet(f"background-color: {badge_color};")

        self._update_target_presentation(self._draft_target_aoi_id or self._active_target_aoi_id)

        has_fixation = fixation is not None
        # Confirming and deleting stay clickable while the film plays: the
        # page pauses first and then lands the request on the frozen frame.
        library_ready = bool(self._targets)
        if not has_fixation:
            confirm_tip = "当前帧没有唯一 fixation；请暂停并在时间轴或条带中选择一个。"
        elif not library_ready and not self.has_draft:
            confirm_tip = "当前项目还没有 AOI：请先在 AOI Library 定义至少一个 AOI。"
        elif self.has_draft:
            confirm_tip = (
                "确认后记录这条人工决定（暂存，不生成版本）；"
                "点击“确认 review 完成”后统一生成一个新版本。"
            )
        else:
            confirm_tip = (
                "把上方 AOI Library 中选中的 AOI 应用到当前 fixation；"
                "播放中会先自动暂停再提交。"
            )
        self.confirm_button.setToolTip(confirm_tip)
        effective_aoi = str(getattr(fixation, "effective_aoi_id", "") or "").strip()
        can_delete = has_fixation and not self._saving and bool(effective_aoi)
        decision = str(getattr(fixation, "effective_decision", "") or "").strip().upper()
        self.delete_button.setEnabled(can_delete)
        if not has_fixation:
            delete_tip = "当前帧没有 fixation，无法删除 AOI 标签。"
        elif not effective_aoi or decision in {"NON_FIXATION", "MANUAL_NON_FIXATION"}:
            delete_tip = "该 fixation 当前没有 AOI 标签，无需删除。"
        elif not self._commit_available:
            delete_tip = (
                "删除已具备后端支持（UNASSIGN_FIXATION_AOI）；"
                "单条提交入口尚未接线，暂时无法保存删除。"
            )
        elif not self._paused:
            delete_tip = "点击后会先暂停视频；确认删除前不会改变已生效结果。"
        else:
            delete_tip = (
                "删除该 fixation 的 AOI 标签（自动生成、人工修改或人工添加的都会清除）；"
                "fixation 本身与原始证据保留。"
            )
        self.delete_button.setToolTip(delete_tip)

        has_active_aoi = (
            bool(self._active_target_aoi_id)
            and self._fixation is not None
            and self._paused
            and self._draft_operation != self.DELETE_OPERATION
        )
        # The preview line stays a compatibility handle: its text is still
        # maintained for integrations, but the compact panel no longer paints
        # this intermediate state (the feedback line covers blocking reasons).
        self.preview.setVisible(False)
        self.cancel_button.setVisible(self.has_draft)
        if self._staged_draft_id:
            self.preview.setText(
                "已暂存人工确认；点击“确认 review 完成”后统一生成一个新版本。"
            )
            self.preview.setProperty("state", "staged")
        elif self._draft_operation == self.DELETE_OPERATION:
            self.preview.setText(
                f"将删除 {number_text} 的 AOI 标签（{self._current_effective_text()}）"
                " · 人工确认（待提交）"
            )
            self.preview.setProperty("state", "draft")
        elif self._draft_operation == self.ASSIGN_OPERATION or has_active_aoi:
            target_id = self._draft_target_aoi_id or self._active_target_aoi_id
            effective_text = self._current_effective_text()
            target_text = self._target_text(target_id)
            if effective_text == target_text:
                preview_msg = f"{effective_text} · 人工确认归属（待提交）"
            else:
                preview_msg = f"{effective_text} → {target_text} · 人工确认（待提交）"
            self.preview.setText(preview_msg)
            self.preview.setProperty("state", "draft")
        else:
            self.preview.setText("")
            self.preview.setProperty("state", "")
        self.preview.style().unpolish(self.preview)
        self.preview.style().polish(self.preview)

        if self.draft_is_stale:
            self.confirm_button.setText("确认修改")
            self.confirm_button.setEnabled(False)
            self.confirm_button.setToolTip(
                "草稿属于另一条 fixation；请回到该 fixation 或点击取消放弃本次草稿。"
            )
        elif self._draft_operation == self.DELETE_OPERATION and not self._commit_available:
            self.confirm_button.setText("确认删除（待接线）")
            self.confirm_button.setEnabled(False)
            self.confirm_button.setToolTip(
                "后端已支持 UNASSIGN_FIXATION_AOI；单条提交入口尚未接线，"
                "暂时无法提交删除，草稿可保留或取消。"
            )
        elif self._draft_operation == self.DELETE_OPERATION:
            self.confirm_button.setText("确认删除")
            self.confirm_button.setEnabled(self.can_confirm())
            self.confirm_button.setToolTip(
                "确认后清除该 fixation 的 AOI 标签（暂存，不生成版本）；"
                "点击“确认 review 完成”后统一生成一个新版本。"
            )
        else:
            self.confirm_button.setText("确认修改")
            self.confirm_button.setEnabled(self.can_confirm())
            self.confirm_button.setToolTip(
                "确认后记录这条人工决定（暂存，不生成版本）；"
                "点击“确认 review 完成”后统一生成一个新版本。"
            )
        self.cancel_button.setEnabled(self.has_draft and not self._saving)


class _ReviewSettlementPanel(QFrame):
    """Recording-level Review settlement area (L2).

    This sits below the single-fixation workspace and keeps the two
    confirmation levels physically apart: the workspace saves one fixation
    revision immediately (still unpublished), while this area owns the
    whole-recording confirmation that publishes the reviewed head as the
    recording's mapping record.  Loading and publishing are owned by the
    page/controller; this widget only reports progress and the operator's
    request.
    """

    publish_requested = Signal(bool)  # accept_auto_for_unreviewed
    height_requirement_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewSettlementPanel")
        self._summary = None
        self._publishing = False
        # The publish entry point is wired by bootstrap once the port method
        # exists, exactly like the single-fixation commit entry.
        self._publish_available = False
        self._build_ui()
        self._refresh()

    # -- construction -----------------------------------------------------
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        divider = QFrame()
        divider.setObjectName("aoiReviewSettlementDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        divider.hide()
        layout.addWidget(divider)

        # The operation panel now shows only the fixation decision and the
        # completion button; the section title and fixed description are
        # kept as hidden handles.
        title = QLabel("Recording Review")
        title.setObjectName("aoiReviewSettlementTitle")
        title.hide()
        self.title_label = title
        layout.addWidget(title)

        # One fixed sentence is all the operator needs: finishing the review
        # never requires touching every fixation.
        self.description_label = QLabel(
            "未人工修改的 fixation 将保留自动 AOI Mapping 结果。"
        )
        self.description_label.setObjectName("aoiReviewSettlementDescription")
        self.description_label.setWordWrap(True)
        self.description_label.setMinimumWidth(0)
        self.description_label.hide()
        layout.addWidget(self.description_label)

        # Hidden compatibility handles: the loading/version internals stay
        # updated for integrations but no longer occupy the panel.
        self.progress_label = QLabel("尚未加载 review 进度")
        self.progress_label.setObjectName("aoiReviewReviewProgress")
        self.progress_label.setWordWrap(True)
        self.progress_label.setMinimumWidth(0)
        self.progress_label.hide()

        self.state_label = QLabel("尚未确定审核版本")
        self.state_label.setObjectName("aoiReviewReviewStateLabel")
        self.state_label.setWordWrap(True)
        self.state_label.setMinimumWidth(0)
        self.state_label.hide()

        self.accept_check = QCheckBox("其余 fixation 采用自动结果")
        self.accept_check.setObjectName("aoiReviewAcceptRemainingCheck")
        self.accept_check.setToolTip(
            "勾选后，未逐条人工确认的 fixation 以自动结果写入该 mapping 记录。"
        )
        self.accept_check.toggled.connect(self._on_accept_toggled)
        self.accept_check.hide()

        self.publish_button = QPushButton("确认 review 完成")
        self.publish_button.setObjectName("aoiReviewReviewCompleteButton")
        self.publish_button.setAccessibleName(
            "确认整段 recording 的 review 完成并保存为新的 mapping 记录"
        )
        self.publish_button.clicked.connect(self._on_publish)
        layout.addWidget(self.publish_button)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("aoiReviewSettlementHint")
        self.hint_label.setWordWrap(True)
        self.hint_label.setMinimumWidth(0)
        self.hint_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.hint_label.hide()
        layout.addWidget(self.hint_label)

    # -- state ------------------------------------------------------------
    @property
    def summary(self) -> object | None:
        return self._summary

    @property
    def accept_remaining(self) -> bool:
        """Finishing a review never requires touching every fixation.

        The compact panel dropped the checkbox: unreviewed fixations always
        keep their automatic mapping result, which is exactly the business
        meaning the old opt-in check represented.
        """
        return True

    def set_summary(self, summary: object | None) -> None:
        self._summary = summary
        self._refresh()

    def set_publishing(self, publishing: bool) -> None:
        self._publishing = bool(publishing)
        self._refresh()

    def set_publish_available(self, available: bool) -> None:
        self._publish_available = bool(available)
        self._refresh()

    def can_publish(self) -> bool:
        """Whether the whole-recording confirmation may be handed over."""
        summary = self._summary
        if summary is None or self._publishing or not self._publish_available:
            return False
        head = str(getattr(summary, "head_version_id", "") or "").strip()
        published = str(getattr(summary, "published_version_id", "") or "").strip()
        staged = max(0, int(getattr(summary, "staged_fixation_count", 0) or 0))
        if not head or (head == published and staged == 0):
            return False
        if int(getattr(summary, "pending_draft_count", 0) or 0):
            return False
        unreviewed = int(getattr(summary, "unreviewed_fixations", 0) or 0)
        return unreviewed == 0 or self.accept_remaining

    # -- slots ------------------------------------------------------------
    def _on_accept_toggled(self, _checked: bool) -> None:
        self._refresh()

    def _on_publish(self) -> None:
        if not self.can_publish():
            return
        self.publish_requested.emit(self.accept_remaining)

    # -- presentation -----------------------------------------------------
    @staticmethod
    def _short_version(version_id: str | None) -> str:
        normalized = str(version_id or "").strip()
        return normalized[-8:] if len(normalized) > 8 else normalized

    def _refresh(self) -> None:
        summary = self._summary
        if summary is None:
            self.progress_label.setText("尚未加载 review 进度")
            self.state_label.setText("尚未确定审核版本")
            self._set_hint("")
            self.publish_button.setText("确认 review 完成")
            self.publish_button.setEnabled(False)
            self.publish_button.setToolTip("正在等待 review 进度。")
            return

        total = max(0, int(getattr(summary, "total_fixations", 0) or 0))
        confirmed = max(0, int(getattr(summary, "confirmed_fixations", 0) or 0))
        unreviewed = max(0, int(getattr(summary, "unreviewed_fixations", 0) or 0))
        pending = max(0, int(getattr(summary, "pending_draft_count", 0) or 0))
        staged = max(0, int(getattr(summary, "staged_fixation_count", 0) or 0))
        head = str(getattr(summary, "head_version_id", "") or "").strip()
        published = str(getattr(summary, "published_version_id", "") or "").strip()
        published_at = str(getattr(summary, "published_at_utc", "") or "").strip()
        blocking = str(getattr(summary, "blocking_reason", "") or "").strip()
        is_published = bool(head) and head == published and staged == 0

        # Hidden handles stay current for integrations that read the progress.
        self.progress_label.setText(
            f"已确认 {confirmed} / {total} fixation · 待处理 {pending} · 未审核 {unreviewed}"
        )
        if is_published:
            self.state_label.setText(
                f"已发布 · {self._short_version(head)}"
                + (f" · {published_at}" if published_at else "")
            )
        elif staged:
            self.state_label.setText(
                f"{staged} 条 fixation 决定待发布 · head {self._short_version(head)}"
            )
        elif head:
            self.state_label.setText(f"审核中（head {self._short_version(head)}，未发布）")
        else:
            self.state_label.setText("尚未确定审核版本")

        # Routine states are explained on the button tooltip only; the
        # panel paints a hint just for blocking problems.
        status_tip = ""
        if is_published:
            hint = ""
            status_tip = (
                "该版本已作为当前 mapping 记录；继续修改会暂存 fixation 决定，"
                "再次确认后才更新记录。"
            )
        elif not self._publish_available:
            hint = "发布入口尚未接线；可继续逐条确认 fixation，进度会保留。"
        elif pending:
            hint = blocking or f"还有 {pending} 条 Review 草稿未完成，需先处理或撤回"
        elif self.can_publish() and staged:
            hint = ""
            status_tip = (
                f"已有 {staged} 条 fixation 决定待发布；确认后会生成一个新的 mapping 记录。"
            )
        elif not self.can_publish() and blocking:
            hint = blocking
        else:
            # Routine, ready-to-publish state: the fixed description above is
            # enough; no standing status text is painted.
            hint = ""

        self.publish_button.setText("正在发布…" if self._publishing else "确认 review 完成")
        self.publish_button.setEnabled(self.can_publish())
        if self._publishing:
            self.publish_button.setToolTip("正在写入新的 mapping 记录。")
        elif is_published:
            self.publish_button.setToolTip(
                "当前 head 已经是已发布记录。" + (f"\n{status_tip}" if status_tip else "")
            )
        elif not self._publish_available:
            self.publish_button.setToolTip("发布入口尚未接线。")
        elif self.can_publish():
            self.publish_button.setToolTip(
                (f"{status_tip}\n" if status_tip else "")
                + "人工修改过的 fixation 使用人工结果；其余保留自动 AOI Mapping 结果。"
            )
        else:
            self.publish_button.setToolTip(blocking or self.hint_label.text())
        self._set_hint(hint)

    def _set_hint(self, text: str) -> None:
        """Show the settlement hint only while it carries real information."""
        normalized = str(text or "").strip()
        previous_text = getattr(self, "_hint_original_text", "")
        previous_visible = not self.hint_label.isHidden()
        self._hint_original_text = normalized
        self.hint_label.setText(self._format_hint_display_text(normalized))
        self.hint_label.setToolTip(normalized)
        self.hint_label.setAccessibleDescription(normalized)
        self.hint_label.setVisible(bool(normalized))
        self._sync_hint_minimum_height()
        self.updateGeometry()
        if (
            previous_text != normalized
            or previous_visible != bool(normalized)
        ):
            self.height_requirement_changed.emit()

    @staticmethod
    def _format_hint_display_text(text: str) -> str:
        """Add invisible wrap opportunities inside long machine-style tokens."""
        def add_wrap_points(match: re.Match[str]) -> str:
            token = match.group(0)
            chunks = (token[index:index + 24] for index in range(0, len(token), 24))
            return "\u200b".join(chunks)

        return re.sub(r"[A-Za-z0-9_.:/+-]{32,}", add_wrap_points, text)

    def _sync_hint_minimum_height(self) -> None:
        """Measure wrapped hint text at its real or expected card width."""
        if self.hint_label.isHidden():
            required_height = 0
        else:
            # The settlement frame is the layout item that owns the full
            # wrapped-label width; use its current contents rect so a resize
            # is measured before Qt sends the child its next geometry.
            width = int(self.contentsRect().width())
            if width <= 1:
                width = int(self.hint_label.width())
            if width <= 1:
                parent = self.parentWidget()
                if parent is not None:
                    parent_layout = parent.layout()
                    margins = (
                        parent_layout.contentsMargins()
                        if parent_layout is not None
                        else None
                    )
                    horizontal_margins = (
                        margins.left() + margins.right() if margins is not None else 0
                    )
                    width = int(parent.width()) - horizontal_margins
            width = max(1, width)
            if self.hint_label.hasHeightForWidth():
                measured = int(self.hint_label.heightForWidth(width))
                required_height = measured if measured > 0 else self.hint_label.sizeHint().height()
            else:
                required_height = self.hint_label.sizeHint().height()
        required_height = max(0, int(required_height))
        if self.hint_label.minimumHeight() != required_height:
            self.hint_label.setMinimumHeight(required_height)
            self.updateGeometry()
            self.height_requirement_changed.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_hint_minimum_height()


class _ReviewAoiOperationPanel(QFrame):
    """Review-only AOI workspace bound to the selected library card."""

    remapping_requested = Signal(str)
    reference_session_invalidated = Signal()
    sam2_reselect_requested = Signal(str)
    sam2_cancel_requested = Signal()
    sam2_undo_requested = Signal()
    sam2_clear_requested = Signal()
    save_reference_requested = Signal()
    rebuild_requested = Signal()
    manual_inspection_requested = Signal(str)
    unassign_requested = Signal(str)
    fixation_decision_requested = Signal(str)
    # Page7's single-fixation workspace asks the page to freeze the player
    # before a revision starts, then hands over the confirmed draft.
    fixation_revision_action_requested = Signal(str)
    fixation_revision_confirm_requested = Signal(str, str)
    # Recording-level settlement: ask for progress, then publish the head.
    review_summary_requested = Signal()
    review_publish_requested = Signal(bool)
    object_selected = Signal(str)
    execute_pending_requested = Signal()
    cancel_pending_requested = Signal()
    withdraw_draft_requested = Signal(str)
    retry_draft_requested = Signal(str)
    version_selected = Signal(str)
    version_delete_requested = Signal(str)
    natural_height_changed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        version_workspace_parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("aoiReviewOperationPanel")
        # The Page6 library column provides the single vertical scroll.  The
        # card keeps its natural (content-driven) height; explicitly zeroing
        # the minimum height would let the layout compress it below the
        # content's minimumSizeHint, which is what used to clip rows and
        # park a scrollbar on top of the buttons at narrow widths.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._version_workspace_parent = version_workspace_parent
        self._aoi_id = ""
        self._aoi_name = ""
        self._mapping_run_id = ""
        self._mapping_summaries: dict[str, object] = {}
        self._mapping_run_statistics: object | None = None
        self._inspection_active = False
        self._summary_range_applied_for: str | None = None
        self._paused = False
        self._pending_draft_count = 0
        self._pending_drafts: dict[str, object] = {}
        self._context_object_ids: tuple[str, ...] = ()
        self._context_fixation_id: str | None = None
        self._selected_object_id: str | None = None
        self._current_fixation = None
        self._current_frame_index: int | None = None
        # Playback summary caching: rebuild the workspace only when the
        # fixation identity or decision fields change.
        self._playing_summary_signature: tuple[str, ...] | None = None
        self._range_fixation_id: str | None = None
        self._sam_editing = False
        self._sam_segmenting = False
        self._candidate = None
        self._review_reference = None
        self._review_reference_frame_index: int | None = None
        self._review_reference_fixation_id: str | None = None
        self._review_reference_object_id: str | None = None
        self._reference_save_pending = False
        self._batch_running = False
        self._batch_progress_percent = 0
        self._version_history = None
        self._head_version_id: str | None = None
        self._display_version_id: str | None = None
        # Retain an explicitly selected historical revision, but never let a
        # stale programmatic selection keep a newly opened recording on an
        # old version.
        self._history_version_selected_by_user = False
        self._build_ui()

    def _build_ui(self) -> None:
        panel_layout = QVBoxLayout(self)
        panel_layout.setContentsMargins(14, 12, 14, 12)
        panel_layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(QLabel("AOI 操作区", objectName="aoiPage6SectionTitle"))
        header.addStretch(1)
        # Compatibility handle: flow statuses ("frozen fixation", …) are no
        # longer painted in the header; the widget stays as a text sink for
        # integrations while the workspace feedback line shows real results.
        self.operation_status = QLabel("未选择 AOI")
        self.operation_status.setObjectName("aoiReviewOperationStatus")
        self.operation_status.hide()
        collapse = QToolButton()
        collapse.setObjectName("aoiPage6TinyTool")
        collapse.setText("⌃")
        collapse.setCheckable(True)
        collapse.setToolTip("收起当前 AOI 操作区")
        # The panel no longer collapses: the handle stays (never shown, never
        # checked) so _update_body_visibility keeps one code path.
        collapse.hide()
        self.collapse_button = collapse
        panel_layout.addLayout(header)

        # The panel keeps its natural height: the Page6 library column owns
        # the single vertical scroll, so there is no nested scrollbar here
        # and the settlement button can never be clipped by the viewport.
        self.version_workspace = self._build_version_workspace(
            self._version_workspace_parent or self
        )

        # Page7's visible operation area is the single-fixation workspace.
        # The older multi-row summary and the legacy object/SAM2 decision
        # buttons stay instantiated below as hidden compatibility handles so
        # stored drafts and historical integrations keep working.
        self.fixation_workspace = _ReviewFixationRevisionWorkspace(self)
        self.fixation_workspace.edit_requested.connect(
            lambda: self.fixation_revision_action_requested.emit("ASSIGN_FIXATION_AOI")
        )
        self.fixation_workspace.delete_requested.connect(
            lambda: self.fixation_revision_action_requested.emit(
                self.fixation_workspace.DELETE_OPERATION
            )
        )
        self.fixation_workspace.confirm_requested.connect(
            self.fixation_revision_confirm_requested.emit
        )
        self.fixation_workspace.status_changed.connect(self.set_revision_status)
        panel_layout.addWidget(self.fixation_workspace)

        # The recording-level confirmation is added after the pending-draft
        # queue below, so it always sits at the bottom of the card as the
        # recording-level footer.
        self.settlement_panel = _ReviewSettlementPanel(self)
        self.settlement_panel.publish_requested.connect(
            self.review_publish_requested.emit
        )
        self.settlement_panel.height_requirement_changed.connect(
            self._notify_natural_height_changed
        )

        legacy_section = QFrame(self)
        legacy_section.setObjectName("aoiReviewLegacyDecisionSection")
        legacy_layout = QVBoxLayout(legacy_section)
        legacy_layout.setContentsMargins(0, 0, 0, 0)
        legacy_layout.setSpacing(8)
        self.legacy_decision_section = legacy_section

        # The old vehicle thumbnail card duplicated the selected AOI Library
        # card and consumed most of the narrow workspace.  The library card
        # remains the visual source of truth; this row only exposes its name
        # and the live mapping count.
        aoi_row = QHBoxLayout()
        aoi_row.setSpacing(8)
        aoi_row.addWidget(QLabel("当前 AOI", objectName="aoiReviewRangeLabel"))
        self.summary_name = QLabel("未选择 AOI", objectName="aoiReviewSummaryName")
        self.summary_name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.summary_name.setWordWrap(True)
        aoi_row.addWidget(self.summary_name, 1)
        self.summary_meta = QLabel("自动 Mapping 结果", objectName="aoiReviewSummaryMeta")
        self.summary_meta.setToolTip("当前 AOI 的自动 mapping 统计")
        self.summary_meta.hide()
        aoi_row.addWidget(self.summary_meta)
        self.summary_count = QLabel("—", objectName="aoiReviewSummaryCount")
        self.summary_count.setToolTip("当前 AOI 的命中数量")
        self.summary_count.hide()
        aoi_row.addWidget(self.summary_count)
        legacy_layout.addLayout(aoi_row)

        # Compatibility labels are kept as non-visible handles for integrations
        # that still read the old summary/range values.  The compact Review UI
        # no longer paints these duplicate values.
        self.frame_range_value = QLabel("000120 - 001100", self)
        self.frame_range_value.setObjectName("aoiReviewSummaryValue")
        self.frame_range_value.hide()

        object_row = QGridLayout()
        object_row.setContentsMargins(0, 0, 0, 0)
        object_row.setHorizontalSpacing(8)
        object_row.setVerticalSpacing(6)
        object_row.addWidget(QLabel("当前 fixation", objectName="aoiReviewRangeLabel"), 0, 0)
        self.current_fixation_label = QLabel("当前帧无 fixation")
        self.current_fixation_label.setObjectName("aoiReviewCurrentFixation")
        self.current_fixation_label.setWordWrap(True)
        self.current_fixation_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.current_fixation_label.setMinimumWidth(0)
        object_row.addWidget(self.current_fixation_label, 0, 1, 1, 2)
        object_row.addWidget(QLabel("对象", objectName="aoiReviewRangeLabel"), 1, 0)
        self.object_combo = AoiRunComboBox(self)
        self.object_combo.setObjectName("aoiReviewObjectCombo")
        self.object_combo.setAccessibleName("当前 fixation 对象")
        self.object_combo.setToolTip("多个对象重叠时必须明确选择一个对象再进行修订")
        _configure_review_selector(self.object_combo)
        self.object_combo.currentIndexChanged.connect(self._on_object_changed)
        self.object_combo.setMinimumWidth(0)
        self.object_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        object_row.addWidget(self.object_combo, 1, 1, 1, 2)
        object_row.setColumnStretch(1, 1)
        object_row.addWidget(QLabel("自动结果", objectName="aoiReviewRangeLabel"), 2, 0)
        self.automatic_decision_label = QLabel("等待 fixation 数据")
        self.automatic_decision_label.setObjectName("aoiReviewAutomaticDecision")
        self.automatic_decision_label.setWordWrap(True)
        self.automatic_decision_label.setMinimumWidth(0)
        self.automatic_decision_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        object_row.addWidget(self.automatic_decision_label, 2, 1, 1, 2)
        object_row.addWidget(QLabel("当前有效", objectName="aoiReviewRangeLabel"), 3, 0)
        self.effective_decision_label = QLabel("等待 fixation 数据")
        self.effective_decision_label.setObjectName("aoiReviewEffectiveDecision")
        self.effective_decision_label.setWordWrap(True)
        self.effective_decision_label.setMinimumWidth(0)
        self.effective_decision_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        object_row.addWidget(self.effective_decision_label, 3, 1, 1, 2)
        legacy_layout.addLayout(object_row)

        # Review deliberately exposes two primary decisions at the top of the
        # workspace: remove this mapping, or enter the manual remapping flow.
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setHorizontalSpacing(8)
        actions.setVerticalSpacing(6)
        self.unassign_button = QPushButton("删除 Mapping")
        self.unassign_button.setObjectName("aoiReviewUnassignButton")
        self.unassign_button.setToolTip(
            "删除当前 fixation 对这个 AOI 的关联；mask、语义和原始版本仍保留。"
        )
        self.unassign_button.clicked.connect(self._request_unassign)
        actions.addWidget(self.unassign_button, 0, 0)

        edit = QPushButton("修改 Mapping")
        edit.setObjectName("aoiReviewActionButton")
        edit.setCheckable(True)
        edit.setToolTip("进入 SAM2 reference 重选和 fixation 帧范围重建流程")
        self.edit_button = edit
        edit.clicked.connect(self._begin_manual_inspection)
        actions.addWidget(edit, 0, 1)
        actions.setColumnStretch(0, 1)
        actions.setColumnStretch(1, 1)
        panel_layout.addLayout(actions)

        # Page7's active flow is fixation-level.  The legacy object/mask
        # buttons below remain as hidden compatibility handles so stored
        # SAM2/REBUILD drafts can still be rendered read-only, but no new
        # user action enters that pipeline.
        self.unassign_button.hide()
        self.edit_button.hide()
        decision_actions = QGridLayout()
        decision_actions.setContentsMargins(0, 0, 0, 0)
        decision_actions.setHorizontalSpacing(8)
        decision_actions.setVerticalSpacing(6)
        self.assign_fixation_button = QPushButton("指定当前 AOI")
        self.assign_fixation_button.setObjectName("aoiReviewAssignFixationButton")
        self.assign_fixation_button.setAccessibleName("将当前 fixation 指定到 AOI")
        self.assign_fixation_button.setToolTip(
            "把当前唯一 fixation 指定到已选择的一个 AOI；先加入队列，再应用修订。"
        )
        self.assign_fixation_button.clicked.connect(
            lambda: self._request_fixation_decision("ASSIGN_FIXATION_AOI")
        )
        decision_actions.addWidget(self.assign_fixation_button, 0, 0)
        self.non_fixation_button = QPushButton("标记为非 fixation")
        self.non_fixation_button.setObjectName("aoiReviewNonFixationButton")
        self.non_fixation_button.setAccessibleName("将当前 fixation 标记为非 fixation")
        self.non_fixation_button.setToolTip(
            "移除当前 fixation 的 AOI 归因和命中统计；源 fixation 计数/时长、原始事件和自动结果仍保留。"
        )
        self.non_fixation_button.clicked.connect(
            lambda: self._request_fixation_decision("MARK_NON_FIXATION")
        )
        decision_actions.addWidget(self.non_fixation_button, 0, 1)
        self.restore_auto_button = QPushButton("恢复自动判定")
        self.restore_auto_button.setObjectName("aoiReviewRestoreAutoButton")
        self.restore_auto_button.setAccessibleName("恢复当前 fixation 自动判定")
        self.restore_auto_button.setToolTip(
            "通过新的版本修订恢复该 fixation 的 V3 自动 AOI 结果。"
        )
        self.restore_auto_button.clicked.connect(
            lambda: self._request_fixation_decision("RESTORE_AUTO_DECISION")
        )
        decision_actions.addWidget(self.restore_auto_button, 1, 0, 1, 2)
        decision_actions.setColumnStretch(0, 1)
        decision_actions.setColumnStretch(1, 1)
        legacy_layout.addLayout(decision_actions)
        self.fixation_decision_actions = decision_actions
        legacy_layout.addStretch(1)
        panel_layout.addWidget(legacy_section)
        legacy_section.hide()

        # Retain the old Range handle for callers while making the actual
        # range control part of the explicit Modify section below.
        self.range_button = QPushButton("Range", self)
        self.range_button.setObjectName("aoiReviewActionButton")
        self.range_button.setProperty("selected", True)
        self.range_button.hide()

        self.edit_tools_frame = QFrame()
        self.edit_tools_frame.setObjectName("aoiReviewEditTools")
        edit_tools_layout = QVBoxLayout(self.edit_tools_frame)
        edit_tools_layout.setContentsMargins(8, 8, 8, 8)
        edit_tools_layout.setSpacing(8)

        sam_actions = QGridLayout()
        sam_actions.setContentsMargins(0, 0, 0, 0)
        sam_actions.setHorizontalSpacing(8)
        sam_actions.setVerticalSpacing(6)
        self.remap_button = QPushButton("重选 reference")
        self.remap_button.setObjectName("aoiReviewActionButton")
        self.remap_button.setToolTip("在当前暂停帧重新选择目标区域并运行 SAM2")
        self.remap_button.clicked.connect(self._request_sam_reselect)
        sam_actions.addWidget(self.remap_button, 0, 0)
        self.sam_undo_button = QPushButton("撤销点")
        self.sam_undo_button.setObjectName("aoiReviewSamButton")
        self.sam_undo_button.clicked.connect(self.sam2_undo_requested.emit)
        sam_actions.addWidget(self.sam_undo_button, 0, 1)
        self.sam_clear_button = QPushButton("清空点")
        self.sam_clear_button.setObjectName("aoiReviewSamButton")
        self.sam_clear_button.clicked.connect(self.sam2_clear_requested.emit)
        self.save_reference_button = QPushButton("保存 reference")
        self.save_reference_button.setObjectName("aoiReviewReferenceButton")
        self.save_reference_button.clicked.connect(self._request_save_reference)
        sam_actions.addWidget(self.sam_clear_button, 1, 0)
        sam_actions.addWidget(self.save_reference_button, 1, 1)
        for column in range(2):
            sam_actions.setColumnStretch(column, 1)
        edit_tools_layout.addLayout(sam_actions)

        range_row = QGridLayout()
        range_row.setContentsMargins(0, 0, 0, 0)
        range_row.setHorizontalSpacing(8)
        range_row.setVerticalSpacing(6)
        range_row.addWidget(QLabel("Frame range", objectName="aoiReviewRangeLabel"), 0, 0)
        self.range_slider = _ReviewRangeSlider(self)
        self.range_slider.setValues(120, 1100)
        self.range_slider.range_changed.connect(self._on_range_changed)
        range_row.addWidget(self.range_slider, 0, 1)
        self.rebuild_button = QPushButton("加入待处理")
        self.rebuild_button.setObjectName("aoiReviewReferenceButton")
        self.rebuild_button.setToolTip("使用 reference 和选中的 fixation 帧段创建 REBUILD 草稿")
        self.rebuild_button.clicked.connect(self._request_rebuild)
        range_row.addWidget(self.rebuild_button, 1, 0, 1, 2)
        range_row.setColumnStretch(1, 1)
        edit_tools_layout.addLayout(range_row)

        reference_row_widget = QWidget()
        reference_row_widget.setObjectName("aoiReviewReferenceRow")
        reference_row = QGridLayout(reference_row_widget)
        reference_row.setContentsMargins(0, 0, 0, 0)
        reference_row.setHorizontalSpacing(8)
        reference_row.setVerticalSpacing(6)
        reference_row.addWidget(QLabel("reference", objectName="aoiReviewRangeLabel"), 0, 0)
        self.reference_value = QLabel("未保存", objectName="aoiReviewReferenceValue")
        self.reference_value.setMinimumWidth(0)
        self.reference_value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        reference_row.addWidget(self.reference_value, 0, 1)
        self.sam_cancel_button = QPushButton("取消 SAM2")
        self.sam_cancel_button.setObjectName("aoiReviewSamButton")
        self.sam_cancel_button.clicked.connect(self.sam2_cancel_requested.emit)
        reference_row.addWidget(self.sam_cancel_button, 1, 0, 1, 2)
        reference_row.setColumnStretch(1, 1)
        reference_row_widget.hide()
        edit_tools_layout.addWidget(reference_row_widget)
        self.reference_row_widget = reference_row_widget

        # Advanced SAM controls are present but only take space while SAM2 is
        # actually armed.  The common Modify view therefore stays compact.
        self.sam_aux_row_widget = QWidget()
        self.sam_aux_row = QHBoxLayout(self.sam_aux_row_widget)
        self.sam_aux_row.setSpacing(8)
        self.sam_aux_row.addWidget(QLabel("SAM2 已激活", objectName="aoiReviewRangeLabel"))
        self.sam_aux_row.addStretch(1)
        edit_tools_layout.addWidget(self.sam_aux_row_widget)
        self.sam_aux_row_widget.hide()

        panel_layout.addWidget(self.edit_tools_frame)
        self.edit_tools_frame.hide()

        # Compatibility values remain updated but are no longer painted in the
        # compact operation card; Frame range remains visible only in Modify.
        self.start_value = QLabel("00|0120", self)
        self.start_value.setObjectName("aoiReviewRangeValue")
        self.start_value.hide()
        self.end_value = QLabel("001100", self)
        self.end_value.setObjectName("aoiReviewRangeValue")
        self.end_value.hide()
        self.length_label = QLabel("长度: 980 帧", self)
        self.length_label.setObjectName("aoiReviewRangeLength")
        self.length_label.hide()

        queue_frame = QFrame()
        queue_frame.setObjectName("aoiReviewDraftQueue")
        self.queue_frame = queue_frame
        queue_layout = QVBoxLayout(queue_frame)
        queue_layout.setContentsMargins(8, 8, 8, 8)
        queue_layout.setSpacing(6)
        queue_header = QGridLayout()
        queue_header.setContentsMargins(0, 0, 0, 0)
        queue_header.setHorizontalSpacing(8)
        queue_header.setVerticalSpacing(6)
        queue_header.addWidget(QLabel("待处理", objectName="aoiReviewDraftQueueHeader"), 0, 0)
        self.pending_label = QLabel("0 项", objectName="aoiReviewPendingLabel")
        self.pending_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        queue_header.addWidget(self.pending_label, 0, 1)
        queue_header.setColumnStretch(2, 1)
        self.execute_pending_button = QPushButton("应用修订")
        self.execute_pending_button.setObjectName("aoiReviewExecuteButton")
        self.execute_pending_button.setToolTip("将已暂存的 Review 修订提交为新的 mapping version")
        self.execute_pending_button.clicked.connect(self.execute_pending_requested.emit)
        queue_actions = QGridLayout()
        queue_actions.setContentsMargins(0, 0, 0, 0)
        queue_actions.setHorizontalSpacing(5)
        queue_actions.setColumnStretch(0, 1)
        queue_actions.setColumnStretch(1, 1)
        queue_actions.addWidget(self.execute_pending_button, 0, 0)
        self.cancel_pending_button = QPushButton("取消")
        self.cancel_pending_button.setObjectName("aoiReviewCancelButton")
        self.cancel_pending_button.setToolTip("停止当前 Review 推理；未提交的 child version 不会发布")
        self.cancel_pending_button.clicked.connect(self.cancel_pending_requested.emit)
        queue_header.addWidget(self.cancel_pending_button)
        # There is nothing to cancel before a batch starts.  Keeping this
        # disabled button visible used to squeeze the queue header until its
        # label was clipped on the narrow right column.
        self.cancel_pending_button.hide()
        queue_actions.addWidget(self.cancel_pending_button, 0, 1)
        queue_layout.addLayout(queue_header)
        queue_layout.addLayout(queue_actions)

        # The shared footer shows the same ReviewBatchProgressView, but the
        # operator also needs feedback next to the pending drafts.  Keep this
        # card compact and hidden outside an active batch so the one-third
        # Review workspace remains focused on the AOI library.
        batch_progress_frame = QFrame()
        batch_progress_frame.setObjectName("aoiReviewBatchProgressCard")
        batch_progress_layout = QVBoxLayout(batch_progress_frame)
        batch_progress_layout.setContentsMargins(8, 8, 8, 8)
        batch_progress_layout.setSpacing(6)
        batch_progress_header = QHBoxLayout()
        batch_progress_header.setContentsMargins(0, 0, 0, 0)
        batch_progress_header.setSpacing(8)
        batch_progress_header.addWidget(
            QLabel("修订进度", objectName="aoiReviewBatchProgressLabel")
        )
        batch_progress_header.addStretch(1)
        self.batch_progress_percent = QLabel(
            "0%", objectName="aoiReviewBatchProgressPercent"
        )
        batch_progress_header.addWidget(self.batch_progress_percent)
        batch_progress_layout.addLayout(batch_progress_header)
        self.batch_progress_bar = QProgressBar()
        self.batch_progress_bar.setObjectName("aoiReviewBatchProgressBar")
        self.batch_progress_bar.setRange(0, 100)
        self.batch_progress_bar.setValue(0)
        self.batch_progress_bar.setTextVisible(False)
        self.batch_progress_bar.setFixedHeight(7)
        self.batch_progress_bar.setAccessibleName("Review 修订进度")
        batch_progress_layout.addWidget(self.batch_progress_bar)
        self.batch_progress_detail = QLabel(
            "等待批次进度…", objectName="aoiReviewBatchProgressDetail"
        )
        self.batch_progress_detail.setMinimumWidth(0)
        self.batch_progress_detail.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.batch_progress_detail.setWordWrap(True)
        batch_progress_layout.addWidget(self.batch_progress_detail)
        batch_progress_frame.hide()
        # Insert at the top of the card while active so the operator sees the
        # bar right below the header instead of below the queue.
        panel_layout.insertWidget(1, batch_progress_frame)
        self.batch_progress_frame = batch_progress_frame

        self.draft_queue = QListWidget()
        self.draft_queue.setObjectName("aoiReviewDraftQueueList")
        self.draft_queue.setMinimumWidth(0)
        self.draft_queue.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.draft_queue.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.draft_queue.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.draft_queue.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.draft_queue.setMinimumHeight(24)
        self.draft_queue.setMaximumHeight(54)
        queue_layout.addWidget(self.draft_queue)
        # The pending-draft queue is an intermediate state: it only takes
        # space while drafts actually exist, otherwise the card stays a
        # clean two-section panel (fixation actions + recording settlement).
        panel_layout.addWidget(queue_frame)
        queue_frame.hide()

        # Recording-level settlement footer (added above; appended last so it
        # always closes the card).
        panel_layout.addWidget(self.settlement_panel)

        # Compatibility handle: the standing hint line is no longer painted;
        # the widget stays as a text sink for integrations and tests.
        self.operation_hint = QLabel("请选择上方 AOI 卡片开始手动检测", objectName="aoiReviewOperationHint")
        self.operation_hint.setMinimumWidth(0)
        self.operation_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.operation_hint.setWordWrap(True)
        self.operation_hint.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.operation_hint.setToolTip(self.operation_hint.text())
        self.operation_hint.hide()
        self._update_body_visibility()
        self._render_draft_queue()
        self._update_revision_actions()
        self.set_version_history(None)

    def _update_body_visibility(self, _collapsed: bool | None = None) -> None:
        """Keep header/footer geometry consistent with the collapse toggle."""
        collapsed = self.collapse_button.isChecked()
        self.fixation_workspace.setVisible(not collapsed)
        self.queue_frame.setVisible(not collapsed and bool(self._pending_drafts))
        self.settlement_panel.setVisible(not collapsed)
        self.collapse_button.setText("⌄" if collapsed else "⌃")
        self.collapse_button.setToolTip(
            "展开当前 AOI 操作区" if collapsed else "收起当前 AOI 操作区"
        )
        self._notify_natural_height_changed()

    def _notify_natural_height_changed(self) -> None:
        self.updateGeometry()
        self.natural_height_changed.emit()

    def _build_version_workspace(self, parent: QWidget | None) -> QFrame:
        """Build the standalone version selector between Library and Review.

        The selector is deliberately owned by the Review operation controller
        but rendered as a sibling workspace.  Version lineage remains part of
        the backend DTO for provenance while the compact UI stays focused on
        the selected version and its pending edits.
        """
        workspace = QFrame(parent)
        workspace.setObjectName("aoiReviewVersionWorkspace")
        workspace.setMinimumHeight(0)
        workspace.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(10, 5, 10, 6)
        workspace_layout.setSpacing(3)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(5)
        header.addWidget(QLabel("Mapping 版本", objectName="aoiReviewVersionTitle"))
        header.addStretch(1)
        self.version_mode_label = QLabel(
            "加载中",
            objectName="aoiReviewVersionMode",
        )
        self.version_mode_label.setMinimumWidth(0)
        self.version_mode_label.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Preferred,
        )
        self.version_mode_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        header.addWidget(self.version_mode_label)
        workspace_layout.addLayout(header)

        self.version_combo = AoiRunComboBox(workspace)
        self.version_combo.setObjectName("aoiReviewVersionCombo")
        self.version_combo.setAccessibleName("Review Mapping 版本历史")
        self.version_combo.setToolTip(
            "选择任意 Mapping 版本作为不可变父版本；新的 Review 修订会生成后续版本，不覆盖历史版本。"
        )
        self._version_delegate = _configure_review_version_selector(self.version_combo)
        self._version_delegate.delete_requested.connect(self._on_delete_version_clicked)
        self.version_combo.setMinimumWidth(0)
        self.version_combo.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self.version_combo.currentIndexChanged.connect(self._on_version_changed)
        workspace_layout.addWidget(self.version_combo)

        self.version_lineage_label = QLabel(
            "版本历史待加载",
            objectName="aoiReviewVersionLineage",
        )
        self.version_lineage_label.setMinimumWidth(0)
        self.version_lineage_label.setMaximumHeight(24)
        self.version_lineage_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        self.version_lineage_label.setWordWrap(True)
        self.version_lineage_label.setToolTip("当前 Mapping 版本的父版本和分支信息")
        # Parent lineage remains available in the DTO/controller for
        # provenance, but it is not useful in this compact Review workspace
        # and was visibly colliding with the version selector.  Keep the
        # compatibility handle without reserving any layout space.
        self.version_lineage_label.hide()
        return workspace

    def _on_range_changed(self, start: int, end: int) -> None:
        self.start_value.setText(f"00|{start:04d}")
        self.end_value.setText(f"{end:04d}")
        self.frame_range_value.setText(f"{start:06d} - {end:06d}")
        self.length_label.setText(f"长度: {end - start + 1} 帧")

    def set_frame_bounds(self, minimum: int, maximum: int) -> None:
        self.range_slider.setRange(minimum, maximum)
        self._on_range_changed(
            self.range_slider.start_value,
            self.range_slider.end_value,
        )

    @staticmethod
    def _short_identifier(value: object, limit: int = 18) -> str:
        normalized = str(value or "").strip()
        if len(normalized) <= limit:
            return normalized
        return f"…{normalized[-(limit - 1):]}"

    def _fallback_version_label(self) -> str:
        if self._mapping_run_id:
            return f"Mapping run · {self._short_identifier(self._mapping_run_id)}"
        return "Mapping 版本加载中…"

    def set_mapping_run_id(self, mapping_run_id: str | None) -> None:
        """Expose the real mapping run while version history loads."""
        normalized = str(mapping_run_id or "").strip()
        if normalized == self._mapping_run_id:
            return
        self._mapping_run_id = normalized
        if self._version_history is None or not tuple(
            getattr(self._version_history, "versions", ()) or ()
        ):
            self.set_version_history(self._version_history)

    @property
    def display_version_id(self) -> str | None:
        return self._display_version_id

    @property
    def head_version_id(self) -> str | None:
        """The reviewed head of the loaded lineage (None before history loads)."""
        return self._head_version_id

    def advance_head_version(self, version_id: str | None) -> None:
        """Move the tracked reviewed head forward right after a commit lands.

        The asynchronous version-history reload would eventually report the
        same head, but until it lands the next confirmation would still carry
        the pre-commit head as ``expected_branch_head_id`` and be rejected by
        the commit's CAS check.  Empty ids are ignored; accepting a value while
        the current head is still ``None`` is deliberate (a commit can be the
        first fact that pins the head).
        """
        normalized = str(version_id or "").strip() or None
        if not normalized:
            return
        self._head_version_id = normalized
        self._update_version_mode()
        self._update_revision_actions()

    def set_version_history(self, history: object | None) -> None:
        """Render the selected recording's immutable, selectable lineage."""
        self._version_history = history
        versions = tuple(getattr(history, "versions", ()) or ()) if history else ()
        versions = tuple(
            sorted(
                versions,
                key=lambda version: (
                    self._version_timestamp_sort_key(version),
                    int(getattr(version, "version_number", 0) or 0),
                    str(getattr(version, "branch_name", "") or ""),
                    str(getattr(version, "version_id", "") or ""),
                ),
            )
        )
        branches = tuple(getattr(history, "branches", ()) or ()) if history else ()
        self._head_version_id = (
            str(getattr(history, "current_version_id", "") or "").strip() or None
            if history
            else None
        )
        history_mapping_run_id = str(
            getattr(history, "mapping_run_id", "") or ""
        ).strip() if history else ""
        if history_mapping_run_id:
            self._mapping_run_id = history_mapping_run_id
        published_version_id = (
            str(getattr(history, "published_version_id", "") or "").strip() or None
            if history
            else None
        )
        previous = self._display_version_id
        desired = (
            previous
            if self._history_version_selected_by_user
            and any(item.version_id == previous for item in versions)
            else None
        )
        desired = desired or self._head_version_id
        desired = desired or (versions[-1].version_id if versions else None)
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        if not versions:
            self.version_combo.addItem(self._fallback_version_label(), "")
            self.version_combo.setEnabled(False)
        else:
            self.version_combo.setEnabled(True)
            for version in versions:
                status = str(getattr(version, "status", "") or "").upper()
                tags = []
                if version.version_id == self._head_version_id:
                    tags.append("当前")
                if version.version_id == published_version_id:
                    tags.append("统计发布")
                suffix = f" · {'/'.join(tags)}" if tags else ""
                label = self._mapping_version_label(version) + suffix
                if version.version_id == self._head_version_id:
                    color = (
                        ANALYSIS_LIGHT_ACCENT
                        if is_analysis_light_widget(self)
                        else "#6D5BEF"
                    )
                elif status == "APPROVED":
                    color = "#22A06B"
                elif status in {"NEEDS_VERIFICATION", "RECOMPUTED"}:
                    color = "#F59E0B"
                else:
                    color = "#94A3B8"
                index = self.version_combo.add_colored_item(
                    label,
                    version.version_id,
                    color,
                )
                self.version_combo.setItemData(
                    index,
                    self._mapping_version_tooltip(version, status),
                    Qt.ItemDataRole.ToolTipRole,
                )
            index = self.version_combo.findData(desired)
            self.version_combo.setCurrentIndex(index if index >= 0 else 0)
        self.version_combo.blockSignals(False)
        self._display_version_id = desired
        if history and desired:
            selected = next(
                (item for item in versions if item.version_id == desired),
                None,
            )
            parent_id = str(getattr(selected, "parent_version_id", "") or "") if selected else ""
            branch_names = ", ".join(
                str(getattr(branch, "name", "") or "")
                for branch in branches
                if str(getattr(branch, "head_version_id", "") or "") == desired
            )
            lineage = f"父版本：{parent_id or '原始版本'}"
            if branch_names:
                lineage += f" · 分支：{branch_names}"
            self.version_lineage_label.setText(lineage)
        elif self._mapping_run_id:
            self.version_lineage_label.setText(
                f"run：{self._short_identifier(self._mapping_run_id, 28)}"
            )
        else:
            self.version_lineage_label.setText("版本历史加载中…")
        self._update_version_mode()
        self._update_revision_actions()

    @staticmethod
    def _version_timestamp_value(version) -> str:
        """Use the mapping-run manifest time for V0, graph time for children."""
        try:
            version_number = int(getattr(version, "version_number", 0) or 0)
        except (TypeError, ValueError):
            version_number = 0
        if version_number == 0:
            run_created = str(
                getattr(version, "mapping_run_created_at_utc", "") or ""
            ).strip()
            if run_created:
                return run_created
        return str(getattr(version, "created_at_utc", "") or "").strip()

    @classmethod
    def _version_timestamp_sort_key(cls, version) -> str:
        raw = cls._version_timestamp_value(version)
        if not raw:
            return ""
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            return raw

    @classmethod
    def _format_version_timestamp(cls, version) -> str:
        raw = cls._version_timestamp_value(version)
        if not raw:
            return "运行时间不可用"
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            parsed = parsed.astimezone(timezone.utc)
            return parsed.strftime("%Y-%m-%d %H:%M:%S UTC")
        except (TypeError, ValueError, OverflowError):
            return raw

    def _mapping_version_label(self, version) -> str:
        number = int(getattr(version, "version_number", 0) or 0)
        mapping_run_id = str(getattr(version, "mapping_run_id", "") or "").strip()
        node_id = str(getattr(version, "mapping_run_node_id", "") or "").strip()
        node_id = node_id or mapping_run_id
        node = self._short_identifier(node_id, 11) if node_id else "未知"
        return f"v{number} · {self._format_version_timestamp(version)} · 节点 {node}"

    def _mapping_version_tooltip(self, version, status: str) -> str:
        mapping_run_id = str(getattr(version, "mapping_run_id", "") or "").strip()
        mapping_run_node_id = str(
            getattr(version, "mapping_run_node_id", "") or ""
        ).strip()
        node_id = str(getattr(version, "version_id", "") or "").strip()
        branch_name = str(getattr(version, "branch_name", "") or "").strip()
        version_number = int(getattr(version, "version_number", 0) or 0)
        timestamp_kind = (
            "Mapping 运行时间"
            if version_number == 0
            and getattr(version, "mapping_run_created_at_utc", None)
            else "版本创建时间"
        )
        return (
            f"v{version_number} · {timestamp_kind}：{self._format_version_timestamp(version)}\n"
            f"运行节点：{mapping_run_node_id or mapping_run_id or '未知'}\n"
            f"Mapping run：{mapping_run_id or '未知'}\n"
            f"版本节点：{node_id or '未知'} · 分支：{branch_name or '未知'}\n"
            f"状态：{status or 'UNKNOWN'}"
        )

    def set_display_version(self, version_id: str | None, *, emit: bool = False) -> None:
        normalized = str(version_id or "").strip() or None
        # Loading a recording, refreshing a completed review batch, or
        # explicitly returning to the head must make the current version the
        # default again. Only the combobox handler below marks a historical
        # version as a deliberate user choice.
        if normalized is None or normalized == self._head_version_id:
            self._history_version_selected_by_user = False
        self._display_version_id = normalized
        index = self.version_combo.findData(normalized) if normalized else -1
        if index >= 0:
            self.version_combo.blockSignals(not emit)
            self.version_combo.setCurrentIndex(index)
            self.version_combo.blockSignals(False)
        self._update_version_mode()
        self._update_revision_actions()
        if emit and normalized:
            self.version_selected.emit(normalized)

    def _on_version_changed(self, index: int) -> None:
        if index < 0:
            return
        normalized = str(self.version_combo.itemData(index) or "").strip()
        if not normalized:
            return
        self._display_version_id = normalized
        self._history_version_selected_by_user = (
            bool(self._head_version_id) and normalized != self._head_version_id
        )
        self._update_version_mode()
        self._update_revision_actions()
        self.version_selected.emit(normalized)

    def _on_delete_version_clicked(self, row: int) -> None:
        self.version_combo.hidePopup()
        if self.version_combo.count() <= 1:
            QMessageBox.information(
                self,
                "无法删除",
                "当前仅保留最后一个 Mapping 版本，不可删除。项目中至少需要保留一个版本。",
            )
            return

        version_id = str(self.version_combo.itemData(row) or "").strip()
        label = str(self.version_combo.itemText(row) or "").strip()
        if not version_id:
            return

        box = QMessageBox(self)
        box.setWindowTitle("确认删除")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"确认删除该 Mapping 运行结果/版本吗？\n\n{label}")
        box.setInformativeText("删除后将从项目中彻底移除该版本的相关数据和产物文件，此操作不可撤销。")
        confirm_btn = box.addButton("确认删除", QMessageBox.ButtonRole.AcceptRole)
        cancel_btn = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()

        if box.clickedButton() == confirm_btn:
            self.version_delete_requested.emit(version_id)

    def remove_version(self, version_id: str) -> None:
        """Remove a deleted version immediately from the combobox and history."""
        target_id = str(version_id or "").strip()
        if not target_id:
            return
        idx = self.version_combo.findData(target_id)
        if idx >= 0:
            self.version_combo.blockSignals(True)
            self.version_combo.removeItem(idx)
            self.version_combo.blockSignals(False)
        if self._version_history:
            versions = tuple(
                v for v in getattr(self._version_history, "versions", ()) or ()
                if str(getattr(v, "version_id", "") or "").strip() != target_id
            )
            head_id = self._head_version_id
            if head_id == target_id:
                head_id = str(getattr(versions[-1], "version_id", "") or "") if versions else None
                self._head_version_id = head_id
            try:
                self._version_history = replace(
                    self._version_history,
                    versions=versions,
                    current_version_id=head_id,
                )
            except Exception:
                pass
        if self._display_version_id == target_id:
            new_current = str(self.version_combo.currentData() or "").strip() or None
            self.set_display_version(new_current, emit=True)
        else:
            self._update_version_mode()
            self._update_revision_actions()

    def _update_version_mode(self) -> None:
        if not self._version_history or not tuple(
            getattr(self._version_history, "versions", ()) or ()
        ):
            self.version_mode_label.setText(
                "加载中" if self._version_history is None else "暂无版本"
            )
            return
        is_current = not self._head_version_id or self._display_version_id == self._head_version_id
        self.version_mode_label.setText(
            "当前可修订" if is_current else "可修订 · 将生成新版本"
        )

    @property
    def selected_aoi_id(self) -> str | None:
        return self._aoi_id or None

    def set_aoi(self, aoi: object | None) -> None:
        """Bind the workspace header and actions to one library AOI."""
        self._aoi_id = str(getattr(aoi, "aoi_id", "") or "").strip() if aoi else ""
        self._aoi_name = str(
            getattr(aoi, "name", "") or self._aoi_id or "未选择 AOI"
        ).strip()
        self.summary_name.setText(self._aoi_name or "未选择 AOI")
        self.summary_name.setToolTip(self._aoi_name or "未选择 AOI")
        self._inspection_active = False
        self._summary_range_applied_for = None
        self._candidate = None
        self._review_reference = None
        self._review_reference_frame_index = None
        self._review_reference_fixation_id = None
        self._review_reference_object_id = None
        self._reference_save_pending = False
        self.reference_row_widget.hide()
        self._set_modify_mode(False)
        self.set_fixation_context(None)
        self.edit_button.setEnabled(bool(self._aoi_id))
        self.reference_value.setText("未保存")
        # Hidden handles only; the selected AOI is shown once, in the
        # workspace's "当前 AOI" section.
        self.operation_status.setText(
            f"目标：{self._aoi_name}" if self._aoi_id else "未选择 AOI"
        )
        self.operation_hint.setText(
            f"已选择目标 AOI：{self._aoi_name}，点击时间轴 Fixation 即可直接修改。"
            if self._aoi_id
            else "请选择上方 AOI 卡片开始手动检测"
        )
        self.fixation_workspace.set_active_target_aoi(self._aoi_id)
        self._apply_selected_summary()
        self._update_revision_actions()

    def set_paused(self, paused: bool) -> None:
        """Enable destructive review actions only on a frozen video frame."""
        self._paused = bool(paused)
        self.fixation_workspace.set_paused(self._paused)
        self._update_revision_actions()

    def set_aoi_targets(self, aois) -> None:
        """Expose the real project AOI Library as manual revision targets."""
        self.fixation_workspace.set_targets(aois)

    def set_fixation_commit_available(self, available: bool) -> None:
        """Tell the workspace whether the single-fixation commit entry exists."""
        self.fixation_workspace.set_commit_available(available)

    def set_review_session_summary(self, summary: object | None) -> None:
        """Render the recording-level Review progress."""
        self.settlement_panel.set_summary(summary)

    def set_review_publishing(self, publishing: bool) -> None:
        self.settlement_panel.set_publishing(publishing)

    def set_review_publish_available(self, available: bool) -> None:
        """Tell the settlement area whether the publish entry exists."""
        self.settlement_panel.set_publish_available(available)

    def request_review_summary(self) -> None:
        """Ask the page/bootstrap to (re)read the recording-level progress."""
        self.review_summary_requested.emit()

    def set_fixation_saving(self, saving: bool) -> None:
        self.fixation_workspace.set_saving(saving)

    def begin_fixation_revision(self, operation: str) -> bool:
        """Open a local revision draft once the frame is frozen."""
        return self.fixation_workspace.begin_draft(operation)

    def set_playing_summary(
        self,
        fixation: object | None,
        frame_index: int | None = None,
    ) -> None:
        """Lightweight playback follow: refresh only the summary row.

        No backend read, no revision-action recomputation and no signal is
        emitted here; the frozen edit path still goes through
        ``set_current_fixation``.  The summary is rebuilt only when the
        fixation identity or its decision fields actually change, so decoder
        ticks do not re-run the whole presentation on every frame.
        """
        del frame_index
        signature = self._workspace_signature(fixation)
        if signature == self._playing_summary_signature:
            return
        self._playing_summary_signature = signature
        self.fixation_workspace.set_fixation(fixation)

    @staticmethod
    def _workspace_signature(fixation: object | None) -> tuple[str, ...]:
        return (
            str(getattr(fixation, "fixation_id", "") or ""),
            str(getattr(fixation, "effective_aoi_id", "") or ""),
            str(getattr(fixation, "effective_decision", "") or ""),
            str(getattr(fixation, "automatic_confidence_class", "") or ""),
            str(getattr(fixation, "decision_source", "") or ""),
        )

    @property
    def paused(self) -> bool:
        """Whether the current video frame is frozen for a Review edit."""
        return self._paused

    def set_pending_draft_count(self, count: int) -> None:
        self._pending_draft_count = max(0, int(count))
        self.pending_label.setText(f"{self._pending_draft_count} 项")
        self._update_body_visibility()
        self._update_revision_actions()

    def set_pending_review_drafts(self, drafts) -> None:
        """Render the persisted, retryable drafts for the active recording.

        Only the legacy object-level UNASSIGN/REBUILD drafts belong in this
        queue: staged fixation decisions are settled by the recording-level
        publish and must never enable the manual batch execution.
        """
        self._pending_drafts = {
            str(getattr(draft, "draft_id", "") or "").strip(): draft
            for draft in tuple(drafts or ())
            if str(getattr(draft, "draft_id", "") or "").strip()
            and str(getattr(draft, "status", "") or "").strip().lower()
            not in {"completed", "withdrawn"}
        }
        self._pending_draft_count = sum(
            str(getattr(draft, "status", "") or "").strip().lower()
            in {"draft", "pending", "interrupted", "failed", "cancelled"}
            and str(getattr(draft, "operation", "") or "").strip().upper()
            in LEGACY_REVIEW_OPERATIONS
            for draft in self._pending_drafts.values()
        )
        self.pending_label.setText(f"{self._pending_draft_count} 项")
        self._render_draft_queue()
        self._update_body_visibility()
        self._update_revision_actions()

    def upsert_pending_review_draft(self, draft: object) -> None:
        """Update one queue row after a draft is created or retried."""
        draft_id = str(getattr(draft, "draft_id", "") or "").strip()
        if not draft_id:
            return
        status = str(getattr(draft, "status", "") or "").strip().lower()
        if status in {"completed", "withdrawn"}:
            self._pending_drafts.pop(draft_id, None)
        else:
            self._pending_drafts[draft_id] = draft
            self._mark_workspace_draft_staged(draft)
        self.set_pending_review_drafts(tuple(self._pending_drafts.values()))

    def _mark_workspace_draft_staged(self, draft: object) -> None:
        """Return the workspace to read-only once its revision is a real draft."""
        workspace = self.fixation_workspace
        if not workspace.has_draft:
            return
        operation = str(getattr(draft, "operation", "") or "").strip().upper()
        draft_fixation_id = str(getattr(draft, "fixation_id", "") or "").strip()
        draft_fixation_ids = tuple(
            str(item or "").strip()
            for item in tuple(getattr(draft, "fixation_ids", ()) or ())
            if str(item or "").strip()
        )
        frozen_fixation_id = str(workspace.draft_fixation_id or "").strip()
        if operation != workspace.draft_operation or not frozen_fixation_id:
            return
        if draft_fixation_id and draft_fixation_id != frozen_fixation_id:
            return
        if not draft_fixation_id and draft_fixation_ids and frozen_fixation_id not in draft_fixation_ids:
            return
        workspace.mark_staged(str(getattr(draft, "draft_id", "") or ""))

    def remove_pending_review_drafts(self, draft_ids) -> None:
        """Remove successfully committed drafts from the visible queue."""
        for draft_id in tuple(draft_ids or ()):
            self._pending_drafts.pop(str(draft_id or "").strip(), None)
        self.set_pending_review_drafts(tuple(self._pending_drafts.values()))

    @staticmethod
    def _fixation_object_ids(fixation: object | None) -> tuple[str, ...]:
        if fixation is None:
            return ()
        object_ids = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in tuple(getattr(fixation, "object_ids", ()) or ())
                if str(item).strip()
            )
        )
        if object_ids:
            return object_ids
        return tuple(
            dict.fromkeys(
                str(getattr(item, "object_id", "") or "").strip()
                for item in tuple(getattr(fixation, "assignments", ()) or ())
                if str(getattr(item, "object_id", "") or "").strip()
            )
        )

    @staticmethod
    def _display_identifier(value: object, *, fallback: str, limit: int = 22) -> str:
        """Keep long event/object UUIDs from widening the operation card."""
        normalized = str(value or "").strip()
        if not normalized:
            return fallback
        tail = normalized.rsplit(":", 1)[-1].strip()
        if tail and len(tail) <= limit:
            return tail
        if len(normalized) <= limit:
            return normalized
        return f"…{normalized[-(limit - 1):]}"

    def _object_label(self, object_id: str, fixation: object | None) -> str:
        """Build a compact label from the current fixation's real assignment."""
        assignment = None
        if fixation is not None:
            assignments = tuple(getattr(fixation, "assignments", ()) or ())
            current_frame = self._current_frame_index
            assignment = next(
                (
                    item
                    for item in assignments
                    if str(getattr(item, "object_id", "") or "") == object_id
                    and current_frame is not None
                    and getattr(item, "frame_index", None) == current_frame
                ),
                None,
            )
            assignment = assignment or next(
                (
                    item
                    for item in assignments
                    if str(getattr(item, "object_id", "") or "") == object_id
                ),
                None,
            )
        parts = [object_id]
        assigned_aoi = str(getattr(assignment, "aoi_id", "") or "").strip()
        if assigned_aoi:
            parts.append(self._aoi_name if assigned_aoi == self._aoi_id else assigned_aoi)
        else:
            parts.append("未关联 AOI")
        semantic = str(getattr(assignment, "semantic_label", "") or "").strip()
        if semantic:
            parts.append(semantic)
        return " · ".join(parts)

    def _populate_object_combo(
        self,
        object_ids: tuple[str, ...],
        selected_object_id: str | None = None,
        *,
        fixation: object | None = None,
    ) -> None:
        selected = (
            str(selected_object_id or "").strip()
            if selected_object_id in object_ids
            else None
        )
        self._context_object_ids = tuple(object_ids)
        self._selected_object_id = selected
        self.object_combo.blockSignals(True)
        self.object_combo.clear()
        if not object_ids:
            self.object_combo.addItem("当前 fixation 无对象", "")
            self.object_combo.setEnabled(False)
        else:
            for object_id in object_ids:
                index = self.object_combo.count()
                self.object_combo.addItem(
                    self._display_identifier(object_id, fallback="对象"),
                    object_id,
                )
                self.object_combo.setItemData(
                    index,
                    self._object_label(object_id, fixation),
                    Qt.ItemDataRole.ToolTipRole,
                )
            index = self.object_combo.findData(selected)
            self.object_combo.setCurrentIndex(index if index >= 0 else -1)
            self.object_combo.setEnabled(bool(self._aoi_id))
            self.object_combo.setToolTip(
                "选择当前 fixation 中的对象；实际映射："
                + " / ".join(self._object_label(item, fixation) for item in object_ids)
            )
        self.object_combo.blockSignals(False)

    def set_current_fixation(
        self,
        fixation: object | None,
        frame_index: int | None = None,
    ) -> None:
        """Show the fixation/object at the actual video playhead.

        The frozen context is loaded asynchronously only when an edit action
        is requested.  Until then, the operation card still exposes the real
        fixation and object candidates from the already loaded Review index.
        """
        previous_fixation = self._current_fixation
        previous_fixation_id = str(
            getattr(previous_fixation, "fixation_id", "") or ""
        ).strip()
        next_frame_index = (
            int(frame_index) if frame_index is not None else self._current_frame_index
        )
        next_fixation_id = str(
            getattr(fixation, "fixation_id", "") or ""
        ).strip()
        fixation_changed = previous_fixation_id != next_fixation_id
        if fixation_changed and not self._inspection_active:
            # The next manual operation starts from the newly visible
            # fixation; never retain the previous fixation's range marker.
            self._range_fixation_id = None
        self._current_fixation = fixation
        self._current_frame_index = next_frame_index
        if fixation is None:
            if self._current_frame_index is None:
                current_text = "等待 fixation 数据"
            else:
                current_text = f"帧 {self._current_frame_index:06d} · 无 fixation"
            self.current_fixation_label.setText(current_text)
            self.current_fixation_label.setToolTip(current_text)
            self._set_fixation_decision_labels(None)
            self._populate_object_combo((), fixation=None)
            self.fixation_workspace.set_fixation(None)
            self._update_revision_actions()
            return

        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        start = getattr(fixation, "start_frame", None)
        end = getattr(fixation, "end_frame", None)
        if start is not None and end is not None:
            display_id = self._display_identifier(
                fixation_id,
                fallback="fixation",
                limit=20,
            )
            label = f"{display_id} · {int(start)}–{int(end)}"
            full_label = f"{fixation_id or 'fixation'} · 帧 {int(start):06d}–{int(end):06d}"
        else:
            label = self._display_identifier(
                fixation_id,
                fallback="当前 fixation",
            )
            full_label = label
        self.current_fixation_label.setText(label)
        self.current_fixation_label.setToolTip(full_label)
        self._set_fixation_decision_labels(fixation)
        self.fixation_workspace.set_fixation(fixation)

        object_ids = self._fixation_object_ids(fixation)
        context_matches = (
            self._context_fixation_id
            and self._context_fixation_id == fixation_id
        )
        selected = self._selected_object_id if self._selected_object_id in object_ids else None
        if context_matches and self._selected_object_id in object_ids:
            selected = self._selected_object_id
        elif selected is None and len(object_ids) == 1:
            selected = object_ids[0]
        self._populate_object_combo(object_ids, selected, fixation=fixation)

        if (
            fixation_id
            and start is not None
            and end is not None
            and fixation_id != self._range_fixation_id
            and not self._inspection_active
        ):
            self.range_slider.setValues(int(start), int(end))
            self._range_fixation_id = fixation_id
        self._update_revision_actions()

    @staticmethod
    def _decision_aoi_label(aoi_id: object, status: object = "") -> str:
        normalized_aoi = str(aoi_id or "").strip()
        normalized_status = str(status or "").strip().upper()
        if normalized_aoi:
            return normalized_aoi
        if normalized_status:
            return normalized_status
        return "未匹配 AOI"

    def _set_fixation_decision_labels(self, fixation: object | None) -> None:
        """Render automatic/effective decisions without changing card geometry."""
        if fixation is None:
            waiting_text = "等待 fixation 数据"
            self.automatic_decision_label.setText(waiting_text)
            self.automatic_decision_label.setToolTip(waiting_text)
            self.effective_decision_label.setText(waiting_text)
            self.effective_decision_label.setToolTip(waiting_text)
            return
        automatic_aoi = getattr(fixation, "automatic_aoi_id", None)
        automatic_status = getattr(fixation, "automatic_status", None)
        automatic_reason = str(getattr(fixation, "automatic_reason", "") or "").strip()
        automatic_text = f"自动 · {self._decision_aoi_label(automatic_aoi, automatic_status)}"
        if automatic_reason:
            automatic_text += f" · {automatic_reason}"
        self.automatic_decision_label.setText(automatic_text)
        self.automatic_decision_label.setToolTip(automatic_text)

        decision = str(getattr(fixation, "effective_decision", "AUTO") or "AUTO").strip().upper()
        effective_aoi = getattr(fixation, "effective_aoi_id", None)
        effective_reason = str(getattr(fixation, "effective_reason", "") or "").strip()
        if decision in {"NON_FIXATION", "MANUAL_NON_FIXATION"}:
            effective_text = "手动 · NON_FIXATION · 不计 AOI 归因"
        elif decision == "MANUAL_UNASSIGNED":
            effective_text = "手动 · 未分配 · 不计 AOI 归因"
        elif decision in {"MANUAL_AOI", "MANUAL"}:
            effective_text = f"手动 · {self._decision_aoi_label(effective_aoi)}"
        else:
            # ``effective_aoi`` is the authoritative value for an automatic
            # decision.  Never fall back to the automatic AOI here: a manual
            # clear must stay cleared instead of re-showing the model result.
            effective_text = f"自动 · {self._decision_aoi_label(effective_aoi, automatic_status)}"
        if effective_reason:
            effective_text += f" · {effective_reason}"
        self.effective_decision_label.setText(effective_text)
        self.effective_decision_label.setToolTip(effective_text)

    def set_fixation_context(self, context: object | None) -> None:
        """Bind the frozen fixation/object context to the selector."""
        previous_context_fixation_id = self._context_fixation_id
        fixation_id = str(getattr(context, "fixation_id", "") or "").strip()
        selected = str(getattr(context, "selected_object_id", "") or "").strip()
        if self._review_reference is not None:
            reference_object_changed = (
                bool(self._review_reference_object_id)
                and bool(selected)
                and self._review_reference_object_id != selected
            )
            if reference_object_changed:
                self.reset_reference_session()
        self._context_fixation_id = fixation_id or None
        object_ids = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in tuple(getattr(context, "object_ids", ()) or ())
                if str(item).strip()
            )
        ) if context is not None else ()
        if context is None:
            self._populate_object_combo(
                self._fixation_object_ids(self._current_fixation),
                self._selected_object_id,
                fixation=self._current_fixation,
            )
            self._update_revision_actions()
            return
        self._set_fixation_decision_labels(context)
        if not object_ids:
            object_ids = self._fixation_object_ids(self._current_fixation)
        self._populate_object_combo(
            object_ids,
            selected if selected in object_ids else None,
            fixation=self._current_fixation,
        )
        context_start = getattr(context, "fixation_start_frame", None)
        context_end = getattr(context, "fixation_end_frame", None)
        if fixation_id and context_start is not None and context_end is not None:
            if fixation_id != previous_context_fixation_id:
                # A context response is authoritative for the frozen frame;
                # apply its fixation range even while Modify mode is open.
                self.range_slider.setValues(int(context_start), int(context_end))
                self._range_fixation_id = fixation_id
            display_id = self._display_identifier(
                fixation_id,
                fallback="fixation",
                limit=20,
            )
            label = f"{display_id} · {int(context_start)}–{int(context_end)}"
            self.current_fixation_label.setText(label)
            self.current_fixation_label.setToolTip(
                f"{fixation_id} · 帧 {int(context_start):06d}–{int(context_end):06d}"
            )
        self._update_revision_actions()

    @property
    def selected_object_id(self) -> str | None:
        return self._selected_object_id

    def _on_object_changed(self, index: int) -> None:
        if index < 0:
            return
        object_id = str(self.object_combo.itemData(index) or "").strip()
        if not object_id or object_id not in self._context_object_ids:
            return
        if (
            self._review_reference is not None
            and self._review_reference_object_id
            and self._review_reference_object_id != object_id
        ):
            # The accepted mask is tied to the object selected when SAM2 was
            # run. Selecting another object starts a fresh reference session.
            self.reset_reference_session()
        self._selected_object_id = object_id
        self.object_selected.emit(object_id)
        self._update_revision_actions()

    def _render_draft_queue(self) -> None:
        if not hasattr(self, "draft_queue"):
            return
        self.draft_queue.clear()
        drafts = tuple(self._pending_drafts.values())
        if not drafts:
            empty = QListWidgetItem("暂无待处理修订")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.draft_queue.addItem(empty)
            self._notify_natural_height_changed()
            return
        for draft in drafts:
            item = QListWidgetItem()
            row = _ReviewDraftQueueRow(draft, self.draft_queue)
            row.withdraw_requested.connect(self.withdraw_draft_requested.emit)
            row.retry_requested.connect(self.retry_draft_requested.emit)
            row.set_actions_enabled(not self._batch_running)
            item.setSizeHint(row.sizeHint())
            self.draft_queue.addItem(item)
            self.draft_queue.setItemWidget(item, row)
        self._notify_natural_height_changed()

    def set_batch_running(self, running: bool) -> None:
        was_running = self._batch_running
        self._batch_running = bool(running)
        if self._batch_running:
            if not was_running:
                self._set_batch_progress(0, "等待批次进度…")
            self.batch_progress_frame.show()
        else:
            self.batch_progress_frame.hide()
        self.cancel_pending_button.setVisible(self._batch_running)
        for row in self.draft_queue.findChildren(_ReviewDraftQueueRow):
            row.set_actions_enabled(not self._batch_running)
        self._update_revision_actions()
        self._notify_natural_height_changed()

    def _set_batch_progress(self, percent: int, detail: str) -> None:
        value = max(0, min(100, int(percent)))
        self._batch_progress_percent = value
        self.batch_progress_bar.setValue(value)
        self.batch_progress_percent.setText(f"{value}%")
        text = str(detail or "Review 修订正在执行").strip()
        self.batch_progress_detail.setText(text)
        self.batch_progress_detail.setToolTip(text)

    def set_batch_progress(self, progress: object) -> None:
        """Render one backend batch progress snapshot beside the draft queue."""
        self.set_batch_running(True)
        fraction = float(getattr(progress, "overall_fraction", 0.0) or 0.0)
        percent = round(max(0.0, min(1.0, fraction)) * 100)
        message = str(
            getattr(progress, "message", "") or "Review 修订正在执行"
        ).strip()
        current = getattr(progress, "current_frame", None)
        start = getattr(progress, "range_start", None)
        end = getattr(progress, "range_end", None)
        if (
            current is not None
            and start is not None
            and end is not None
            and "frame" not in message.lower()
            and "帧" not in message
        ):
            message = f"{message} · frame {int(current)}/{int(end)}"
        self._set_batch_progress(percent, message)

    def set_revision_status(self, status: str, hint: str | None = None) -> None:
        # Hidden handles keep the text for integrations/tests; the visible
        # feedback is the workspace's transient line, which stays empty (and
        # hidden) for routine flow states.
        self.operation_status.setText(str(status))
        text = str(status or "").strip()
        hint_text = str(hint or "").strip()
        if hint_text:
            self.operation_hint.setText(hint_text)
            self.operation_hint.setToolTip(hint_text)
        # Routine flow states (frozen / select / pause / staged …) are not
        # painted between the action buttons; only real failures surface.
        if not any(marker in text for marker in ("失败", "错误")):
            self.fixation_workspace.set_feedback("")
            return
        feedback = " · ".join(part for part in (text, hint_text) if part)
        self.fixation_workspace.set_feedback(feedback)

    def _set_modify_mode(self, active: bool) -> None:
        self._inspection_active = bool(active)
        self.edit_button.setChecked(self._inspection_active)
        self.edit_tools_frame.setVisible(self._inspection_active)
        if not self._inspection_active:
            self.sam_aux_row_widget.hide()

    @property
    def sam_editing(self) -> bool:
        return self._sam_editing

    @property
    def pending_review_drafts(self) -> tuple[object, ...]:
        """Return the durable drafts currently represented by this panel."""
        return tuple(self._pending_drafts.values())

    @property
    def review_reference(self):
        return self._review_reference

    def set_editor_state(self, state: object) -> None:
        state_name = str(getattr(state, "value", state) or "")
        self._sam_editing = state_name in {"SAM_EDITING", "SEGMENTING"}
        self._sam_segmenting = state_name == "SEGMENTING"
        if self._sam_editing:
            self._set_modify_mode(True)
            self.sam_aux_row_widget.setVisible(True)
            self.reference_row_widget.setVisible(True)
        else:
            self.sam_aux_row_widget.hide()
            self.reference_row_widget.setVisible(self._review_reference is not None)
        self._update_revision_actions()

    def set_candidate(self, candidate: object | None) -> None:
        self._candidate = candidate
        if candidate is not None and self._review_reference is None:
            # A SAM2 result is only an in-memory candidate until the operator
            # explicitly accepts it as a Review reference.  Make that
            # boundary visible so an existing delete draft cannot be executed
            # while this candidate is still waiting for persistence.
            self.operation_status.setText("reference 待保存")
            self.operation_hint.setText(
                "SAM2 已生成候选 mask；请先点击“保存 reference”，再点击“加入待处理”。"
            )
            self.operation_hint.setToolTip(self.operation_hint.text())
        self._update_revision_actions()

    def reset_reference_session(self, *, notify: bool = True) -> None:
        """Clear only the transient reference/candidate for one Review edit.

        Accepted references are immutable files and queued drafts keep their
        own reference ID. The panel therefore must not treat one accepted
        reference as the singleton state for an AOI card: each new paused
        SAM2 session gets a fresh acceptance slot while older drafts remain in
        the queue.
        """
        had_state = bool(
            self._review_reference is not None
            or self._candidate is not None
            or self._reference_save_pending
        )
        self._review_reference = None
        self._review_reference_frame_index = None
        self._review_reference_fixation_id = None
        self._review_reference_object_id = None
        self._candidate = None
        self._reference_save_pending = False
        self.reference_value.setText("未保存")
        self.reference_row_widget.setVisible(self._sam_editing)
        self._update_revision_actions()
        if notify and had_state:
            self.reference_session_invalidated.emit()

    def set_review_reference(self, reference: object | None) -> None:
        self._review_reference = reference
        self._reference_save_pending = False
        reference_id = str(getattr(reference, "reference_id", "") or "")
        if reference is None:
            self._review_reference_frame_index = None
            self._review_reference_fixation_id = None
            self._review_reference_object_id = None
        else:
            source_frame = getattr(reference, "source_frame_index", None)
            try:
                self._review_reference_frame_index = (
                    int(source_frame)
                    if source_frame is not None
                    else self._current_frame_index
                )
            except (TypeError, ValueError):
                self._review_reference_frame_index = self._current_frame_index
            self._review_reference_fixation_id = (
                self._context_fixation_id
                or str(getattr(self._current_fixation, "fixation_id", "") or "").strip()
                or None
            )
            self._review_reference_object_id = self._selected_object_id
        self.reference_value.setText(reference_id or "未保存")
        self.reference_row_widget.setVisible(reference is not None or self._sam_editing)
        self._update_revision_actions()

    def clear_review_reference(self) -> None:
        self.set_review_reference(None)

    def reset_range_to_current_fixation(self) -> bool:
        """Use the active fixation as the default range for a new edit."""
        fixation = self._current_fixation
        start = getattr(fixation, "start_frame", None)
        end = getattr(fixation, "end_frame", None)
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip()
        if not fixation_id or start is None or end is None:
            return False
        self.range_slider.setValues(int(start), int(end))
        self._range_fixation_id = fixation_id
        return True

    def set_reference_save_pending(self, pending: bool) -> None:
        self._reference_save_pending = bool(pending)
        self._update_revision_actions()

    @staticmethod
    def _pending_review_status(status: object) -> bool:
        return str(status or "").strip().lower() in {
            "draft",
            "pending",
            "interrupted",
            "failed",
            "cancelled",
        }

    def _has_queued_reference(self, reference_id: str) -> bool:
        """Return whether the current accepted reference is in the queue."""
        normalized = str(reference_id or "").strip()
        if not normalized:
            return False
        for draft in self._pending_drafts.values():
            if not self._pending_review_status(getattr(draft, "status", "")):
                continue
            if str(getattr(draft, "operation", "") or "").strip().upper() != "REBUILD":
                continue
            reference = getattr(draft, "reference", None)
            if str(getattr(reference, "reference_id", "") or "").strip() == normalized:
                return True
        return False

    @property
    def review_execution_block_reason(self) -> str | None:
        """Explain why the pending batch must not be submitted yet.

        The queue contains only durable drafts.  A SAM2 candidate or an
        accepted reference that has not yet become a REBUILD draft must never
        be silently omitted when an older UNASSIGN draft is executed.
        """
        if self._reference_save_pending:
            return "reference 正在保存，请等待保存完成。"
        if self._sam_editing:
            if self._candidate is not None:
                return "当前 SAM2 candidate 尚未保存，请先点击“保存 reference”。"
            return "当前仍在 SAM2 重选流程，请完成、保存或取消后再执行。"
        if self._candidate is not None and self._review_reference is None:
            return "当前 SAM2 candidate 尚未保存，请先点击“保存 reference”。"
        if self._review_reference is not None and not self._has_queued_reference(
            getattr(self._review_reference, "reference_id", "")
        ):
            return "reference 已保存但尚未加入待处理，请点击“加入待处理”。"
        return None

    def _request_sam_reselect(self) -> None:
        if (
            self._aoi_id
            and self._inspection_active
            and self._paused
            and not self._sam_editing
        ):
            self.sam2_reselect_requested.emit(self._aoi_id)

    def _request_save_reference(self) -> None:
        candidate = self._candidate
        if (
            candidate is not None
            and bool(getattr(candidate, "mask_rle", None))
            and not bool(getattr(candidate, "is_fallback", False))
            and self._paused
            and not self._sam_segmenting
            and self._review_reference is None
            and not self._reference_save_pending
        ):
            self.save_reference_requested.emit()

    def _request_rebuild(self) -> None:
        if (
            self._inspection_active
            and self._review_reference is not None
            and self._aoi_id
            and self._paused
            and not self._sam_editing
        ):
            self.rebuild_requested.emit()

    def _update_revision_actions(self) -> None:
        has_aoi = bool(self._aoi_id)
        # The single-fixation workspace owns its own enablement; a running
        # batch or an in-flight reference save only freezes its confirm action.
        self.fixation_workspace.set_saving(
            bool(self._batch_running or self._reference_save_pending)
        )
        fixation_id = str(
            self._context_fixation_id
            or getattr(self._current_fixation, "fixation_id", "")
            or ""
        ).strip()
        fixation_ready = bool(fixation_id)
        can_edit = (
            fixation_ready
            and self._paused
            and not self._sam_editing
        )
        object_ready = bool(self._selected_object_id)
        # “编辑” is an inspection/context request; the bootstrap handler
        # still validates the paused frame.  Keeping it clickable lets the
        # user receive the precise “pause/select fixation” guidance even
        # before a video source has finished loading.
        self.edit_button.setEnabled(has_aoi and not self._sam_editing)
        self.remap_button.setEnabled(can_edit and object_ready)
        self.sam_undo_button.setEnabled(self._sam_editing)
        self.sam_clear_button.setEnabled(self._sam_editing)
        self.sam_cancel_button.setEnabled(self._sam_editing)
        candidate_ready = bool(
            self._candidate is not None
            and getattr(self._candidate, "mask_rle", None)
            and not bool(getattr(self._candidate, "is_fallback", False))
        )
        self.save_reference_button.setEnabled(
            candidate_ready
            and self._paused
            and not self._sam_segmenting
            and self._review_reference is None
            and not self._reference_save_pending
        )
        self.rebuild_button.setEnabled(
            self._inspection_active
            and self._review_reference is not None
            and can_edit
            and object_ready
        )
        self.unassign_button.setEnabled(False)
        self.assign_fixation_button.setEnabled(can_edit and has_aoi)
        self.non_fixation_button.setEnabled(can_edit)
        self.restore_auto_button.setEnabled(can_edit)
        if not self._paused:
            revision_reason = "请先暂停视频并冻结一个 fixation，再进行 Mapping 修改。"
        elif not fixation_ready:
            revision_reason = "当前帧没有唯一 fixation；请从时间轴明确选择一个 fixation。"
        elif not has_aoi:
            revision_reason = "请先在 AOI Library 中选择一个 AOI。"
        else:
            revision_reason = (
                "先将 fixation 决策加入待处理；应用时从当前不可变父版本生成新的 Mapping 版本。"
            )
        self.unassign_button.setToolTip(revision_reason)
        self.assign_fixation_button.setToolTip(
            revision_reason
            if not (can_edit and has_aoi)
            else "将当前唯一 fixation 指定到已选择 AOI，然后加入待处理。"
        )
        self.non_fixation_button.setToolTip(
            revision_reason
            if not can_edit
            else "将当前唯一 fixation 标记为 NON_FIXATION；原始 fixation 仍保留。"
        )
        self.restore_auto_button.setToolTip(
            revision_reason
            if not can_edit
            else "恢复当前 fixation 的 V3 自动 AOI 决策，然后加入待处理。"
        )
        self.remap_button.setToolTip(
            revision_reason
            if not can_edit or not object_ready
            else "进入修改 Mapping：重选 SAM2 reference、选择帧范围后加入待处理。"
        )
        execution_block_reason = self.review_execution_block_reason
        self.execute_pending_button.setEnabled(
            self._pending_draft_count > 0
            and not self._batch_running
            and execution_block_reason is None
        )
        self.execute_pending_button.setToolTip(
            execution_block_reason
            or "将已暂存的 Review 修订提交为新的 mapping version"
        )
        self.cancel_pending_button.setEnabled(self._batch_running)

    def _request_unassign(self) -> None:
        if (
            not self._aoi_id
            or not self._paused
            or not (self._current_fixation or self._context_fixation_id)
            or not self._selected_object_id
        ):
            return
        self.operation_status.setText("准备暂存解除关联")
        self.operation_hint.setText(
            "正在冻结当前 fixation，并保留 mask/语义后写入一个可撤回的待处理修订。"
        )
        self.unassign_requested.emit(self._aoi_id)

    def _request_fixation_decision(self, operation: str) -> None:
        """Queue one fixation decision after the page-level identity checks."""
        normalized = str(operation or "").strip().upper()
        fixation_id = str(
            self._context_fixation_id
            or getattr(self._current_fixation, "fixation_id", "")
            or ""
        ).strip()
        if not fixation_id or not self._paused or self._sam_editing:
            return
        if normalized == "ASSIGN_FIXATION_AOI" and not self._aoi_id:
            return
        self.operation_status.setText("准备暂存 fixation 修订")
        self.operation_hint.setText(
            "正在暂存当前唯一 fixation 的决策；原始 V3 结果和事件来源保持不变。"
        )
        self.operation_hint.setToolTip(self.operation_hint.text())
        self.fixation_decision_requested.emit(normalized)

    def request_fixation_decision(self, operation: str) -> None:
        """Page-driven entry for the landed fixation-decision draft interface."""
        self._request_fixation_decision(operation)

    def set_mapping_summaries(self, summaries) -> None:
        """Apply backend mapping counts/ranges to the selected AOI workspace."""
        next_summaries = {
            str(getattr(summary, "aoi_id", "") or "").strip(): summary
            for summary in tuple(summaries or ())
            if str(getattr(summary, "aoi_id", "") or "").strip()
        }
        if next_summaries == self._mapping_summaries:
            return
        self._mapping_summaries = next_summaries
        self._apply_selected_summary()

    def set_mapping_run_statistics(self, statistics: object | None) -> None:
        """Record optional whole-run V3 counts (kept off the compact panel)."""
        if statistics == self._mapping_run_statistics:
            return
        self._mapping_run_statistics = statistics
        self._apply_selected_summary()

    def _apply_selected_summary(self) -> None:
        if not self._aoi_id:
            self.summary_count.setText("—")
            self.summary_meta.setText("自动 Mapping 结果")
            return
        summary = self._mapping_summaries.get(self._aoi_id)
        if summary is None:
            self.summary_count.setText("—")
            self.summary_meta.setText("自动 Mapping 结果 · 暂无记录")
            return
        matched = int(getattr(summary, "matched_count", 0) or 0)
        ambiguous = int(getattr(summary, "ambiguous_count", 0) or 0)
        semantic_ok = int(getattr(summary, "semantic_ok_count", 0) or 0)
        self.summary_count.setText(str(matched))
        self.summary_meta.setText(
            f"自动 Mapping · 语义 {semantic_ok} · 歧义 {ambiguous}"
        )
        # The run/AOI statistics stay in the hidden summary handles; the
        # compact panel no longer paints standing statistics hints.
        start = getattr(summary, "frame_start", None)
        end = getattr(summary, "frame_end", None)
        if start is not None and end is not None and self._summary_range_applied_for != self._aoi_id:
            start_value = max(self.range_slider._minimum, int(start))
            end_value = min(self.range_slider._maximum, max(start_value, int(end)))
            self.range_slider.blockSignals(True)
            self.range_slider.setValues(start_value, end_value)
            self.range_slider.blockSignals(False)
            self._on_range_changed(start_value, end_value)
            self._summary_range_applied_for = self._aoi_id

    def _begin_manual_inspection(self, checked: bool = True) -> None:
        if not self._aoi_id:
            return
        if not checked:
            self._set_modify_mode(False)
            self.operation_status.setText("待手动检测")
            self.operation_hint.setText("已退出修改 Mapping；再次点击可继续检查当前 AOI。")
            self.operation_hint.setToolTip(self.operation_hint.text())
            self._update_revision_actions()
            return
        self._set_modify_mode(True)
        self.reset_range_to_current_fixation()
        self.operation_status.setText("手动检测中")
        self.operation_hint.setText(
            f"正在检查 {self._aoi_name or self._aoi_id} 的自动 mapping；"
            "可通过视频帧与 Range 控件逐段确认。"
        )
        self.operation_hint.setToolTip(self.operation_hint.text())
        self.manual_inspection_requested.emit(self._aoi_id)


class AOIReviewPage(AOIPage):
    """Review route that reuses AOI Define's visible Page6 workspace.

    Page6 is the source of truth for the AOI analysis shell: its recording
    list, video player, timeline, playback controls, AOI Library, and tab
    geometry are all reused here.  Keeping the route as an ``AOIPage``
    subclass also preserves the controller-facing AOI methods and signals
    consumed by the shared Bootstrap wiring.
    """

    define_requested = Signal()
    # (fixation tuple, length, span inputs, index) for ``_review_fixation_for_frame``.
    _review_fixation_index_cache: tuple | None = None
    recording_selected = Signal(str)
    remapping_requested = Signal(str)
    sam2_reselect_requested = Signal(str)
    sam2_cancel_requested = Signal()
    sam2_undo_requested = Signal()
    sam2_clear_requested = Signal()
    save_reference_requested = Signal()
    rebuild_requested = Signal()
    manual_inspection_requested = Signal(str)
    review_context_requested = Signal(str)
    unassign_requested = Signal(str)
    fixation_decision_requested = Signal(str)
    # Page7's single-fixation commit seam: (operation, target AOI id, frozen
    # fixation id).  Bootstrap must own the commit/publish chain.
    fixation_review_commit_requested = Signal(str, str, str)
    # Recording-level settlement seam: bootstrap resolves the frozen head and
    # publishes it, then feeds the progress back through
    # ``set_review_session_summary``.
    review_session_summary_requested = Signal()
    review_session_publish_requested = Signal(bool)
    review_object_selected = Signal(str)
    execute_pending_requested = Signal()
    cancel_pending_requested = Signal()
    withdraw_review_draft_requested = Signal(str)
    retry_review_draft_requested = Signal(str)
    review_version_selected = Signal(str)
    review_version_delete_requested = Signal(str, str)
    # Emitted only when a history DTO that arrived before ``source_loaded``
    # is successfully applied after the matching source becomes active.
    review_version_history_replayed = Signal(object)
    review_current_fixation_changed = Signal(object)
    frame_range_changed = Signal(int, int)
    frame_selected = Signal(int)
    thumbnail_frames_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        # AOIPage builds the complete, production Page6 surface.  Do not
        # duplicate any of that widget tree here: the Review route should
        # remain pixel-aligned with AOI Define as the shared UI evolves.
        super().__init__(parent)
        self.setObjectName("aoiReviewPage")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._shortcut_filter_installed = False
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._shortcut_filter_installed = True
        if hasattr(self, "recording_browser"):
            self.recording_browser.set_panel_mode("aoi_review")

        # These aliases keep the Review page contract explicit while pointing
        # at the exact widgets used by AOI Define.
        self.aoi_tab_btn = self.page6_aoi_tab_btn
        self.mapping_tab_btn = self.page6_mapping_tab_btn
        self.recording_search = self.page6_recording_search
        self.recording_list = self.page6_recording_list
        self.video_canvas = self.page6_frame_canvas
        # AOI Define keeps the generic semantic renderer available for its
        # own integrations.  Review preserves semantic rows in its immutable
        # mapping DTO/cache, but its video surface is strictly gaze + mask +
        # AOI label and must never paint semantic annotation text.
        self.page6_frame_canvas.set_semantic_overlay_allowed(False)
        self.seek_slider = self.page6_seek_slider
        self.timeline_canvas = self.page6_timeline
        self.aoi_library = self.library
        self._review_mapping_frame_data = None
        self._review_inspector_refresh_pending = False
        self._review_aois_by_id: dict[str, object] = {}
        self._review_fixation_context = None
        self._review_fixations: tuple[object, ...] = ()
        self._review_fixation_snapshot_generation = 0
        self._review_mapping_prefetch_key = None
        self._review_current_fixation_id: str | None = None
        self._review_fixations_recording_id: str | None = None
        self._review_fixation_load_recording_id: str | None = None
        self._review_timeline_events: tuple[object, ...] = ()
        self._review_timeline_recording_id: str | None = None
        self._pending_review_events_dirty = False
        self._review_context_timeline_fallback = False
        self._review_context_request_key: tuple[object, ...] | None = None
        self._review_timeline_focus_restore_pending = False
        # The operation/tracking workspace is deliberately frozen while the
        # film is playing.  A decoder frame must still update gaze/mask
        # overlays, but it must not rebuild the right panel or request a new
        # fixation context on every tick.  Explicit seeks are allowed to opt
        # into one refresh even if the transport is still playing.
        self._review_explicit_seek_pending = False
        # A revision request that arrived while playing waits for the frozen
        # frame before it may open its local draft.
        self._pending_review_revision_operation: str | None = None
        self._review_display_version_id: str | None = None
        # Version history and frame payloads are independent asynchronous
        # reads.  Keep the distinction explicit so a frame callback arriving
        # first does not make an empty compatibility DTO look like a real
        # unavailable mapping result.
        self._review_version_history_requested = False
        self._review_version_history_loaded = False
        self._review_version_history_mapping_run_id: str | None = None
        self._pending_review_version_history = None
        # Mapping overlays are frame-scoped, while semantic labels describe a
        # fixation range. Cache the latter independently so a late/sparse
        # frame response cannot make a label disappear after its first frame.
        self._review_semantic_annotations: dict[tuple[object, int, int], object] = {}

        self._replace_review_timeline()
        self._replace_review_operation_panel()
        # Repoint / Save AOI edit AOI definitions; Review only consumes them,
        # so the buttons stay on AOI Define and are hidden here.
        for button in (
            getattr(self, "page6_repoint_btn", None),
            getattr(self, "page6_save_aoi_btn", None),
        ):
            if button is not None:
                button.hide()
        self._configure_review_video_source_selector()
        self._add_review_overlay_controls()
        self._configure_review_inspector_content()
        self._add_review_frame_selector()
        self._add_review_timeline_zoom_control()

        # The source Page6 starts in Define mode.  Review opens with the same
        # tabs in the same position, but with Review selected.
        self.page6_mode_toggle.set_mode("review", animated=False)
        self.page6_mode_toggle.tab_transition_requested.connect(
            self._on_review_tab_transition_requested
        )
        self.aoi_tab_btn.clicked.connect(self._on_review_aoi_tab_clicked)
        if hasattr(self, "sam_progress_dialog"):
            self.sam_progress_dialog.hide()
            self.sam_progress_dialog.reset()
        self.aoi_selected.connect(self._on_review_aoi_selected)
        self._review_mapping_status_loaded = False
        self._review_initial_seek_scope: tuple[str, str, str] | None = None
        self._review_initial_seek_pending = False
        self._review_initial_seek_waiting_for_frame = False
        self._apply_page6_video_overlays()
        self._queue_review_inspector_layout_refresh()

    def _on_review_aoi_tab_clicked(self) -> None:
        """Handle AOI Define tab clicked on Review page."""
        if not self.isVisible() or not self.page6_mode_toggle.isVisible():
            self.define_requested.emit()

    def _on_review_tab_transition_requested(self, mode: str) -> None:
        """Handle animated completion of the toggle slider back to AOI Define."""
        if mode == "define":
            self.define_requested.emit()

    def _configure_review_video_source_selector(self) -> None:
        """Align the shared video source selector on Review only."""
        source_combo = self.page6_source_combo
        _configure_review_selector(source_combo)
        # Keep the source trigger in the shared 40 px toolbar rhythm. Review's
        # larger selector treatment stays scoped to version/object pickers.
        source_combo.setFixedHeight(28)
        source_parent = source_combo.parentWidget()
        video_layout = source_parent.layout() if source_parent is not None else None
        source_item = video_layout.itemAt(0) if video_layout is not None else None
        source_row = source_item.layout() if source_item is not None else None
        if source_row is not None:
            source_row.setSpacing(8)
            source_label = source_row.itemAt(0).widget()
            if source_label is not None:
                source_label.setFixedHeight(28)
        self.page6_gaze_status.setFixedWidth(96)
        self.page6_gaze_status.setFixedHeight(28)

    def select_review_mapping_source(self, source_id: str) -> bool:
        """Select the video source pinned by the active Mapping version.

        Review's video and mapping payload must share the same source. The
        inherited Page6 selector remains the single source of truth; switch it
        through the normal signal path rather than keeping Review-only state.
        """
        normalized = str(source_id or "").strip()
        recording_id = str(self._page6_current_recording_id or "").strip()
        combo = getattr(self, "page6_source_combo", None)
        if not normalized or not recording_id or combo is None:
            return False
        target_index = -1
        for index in range(combo.count()):
            item_data = combo.itemData(index)
            if (
                isinstance(item_data, dict)
                and str(item_data.get("source_id") or "").strip() == normalized
            ):
                target_index = index
                break
        if target_index < 0:
            return False
        model = combo.model()
        item = model.item(target_index) if hasattr(model, "item") else None
        if item is not None and not item.isEnabled():
            return False
        selected_source_id = self.analysis_source_id_for_recording(recording_id)
        loaded_source_id = str(
            getattr(self._page6_source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if selected_source_id == normalized and loaded_source_id == normalized:
            return True
        index_changed = combo.currentIndex() != target_index
        if index_changed:
            combo.setCurrentIndex(target_index)
        # If the selected index was already visible but a stale per-recording
        # cache masked it, use the same Page6 handler to repair the cache and
        # emit the normal source-load signal once.
        if not index_changed and (
            self.analysis_source_id_for_recording(recording_id) != normalized
            or loaded_source_id != normalized
        ):
            self._on_page6_source_combo_changed(target_index)
        return self.analysis_source_id_for_recording(recording_id) == normalized

    @staticmethod
    def review_mapping_source_id(history: object | None) -> str | None:
        """Return the single immutable source pinned by a version history."""
        source_ids = {
            str(getattr(version, "analysis_source_id", "") or "").strip()
            for version in tuple(getattr(history, "versions", ()) or ())
            if str(getattr(version, "analysis_source_id", "") or "").strip()
        }
        return next(iter(source_ids)) if len(source_ids) == 1 else None

    def set_mapped_source_ids_by_recording(self, mapped_by_recording) -> None:
        """Sources that have at least one AOI mapping run, per recording.

        Review only offers these: a source without a mapping run has nothing
        to review, and selecting it made the page snap back to the source of
        the published version.
        """
        self._mapped_source_ids_by_recording = {
            str(recording_id): frozenset(str(item) for item in (ids or ()))
            for recording_id, ids in dict(mapped_by_recording or {}).items()
            if str(recording_id or "").strip()
        }
        self._sync_page6_source_options()

    def _page6_allowed_source_ids(self, recording_id: str) -> frozenset[str] | None:
        mapped = getattr(self, "_mapped_source_ids_by_recording", {}).get(str(recording_id))
        # Unknown (not loaded yet) or no runs at all: do not filter.
        return mapped if mapped else None

    def set_analysis_sources_by_recording(self, sources_by_recording) -> None:
        """Retry a queued version's source pin after the source catalog arrives."""
        super().set_analysis_sources_by_recording(sources_by_recording)
        # The catalog can refresh while Review is hidden; switching the shared
        # source from here would override the user's analysis source.
        if self._is_current_stack_page():
            self.retry_pending_review_mapping_source()

    def retry_pending_review_mapping_source(self) -> bool:
        """Align the video to the queued version's pinned source, if any."""
        source_id = self.review_mapping_source_id(self._pending_review_version_history)
        return bool(source_id) and self.select_review_mapping_source(source_id)

    def _is_current_stack_page(self) -> bool:
        """Return False when this page sits in a stack that shows another page."""
        parent = self.parentWidget()
        if isinstance(parent, QStackedWidget):
            return parent.currentWidget() is self
        return True

    def _replace_review_timeline(self) -> None:
        """Swap in Review's three-lane canvas while preserving Golden Page structure.

        Preserves the scroll area, time ruler, playhead, and frozen label
        column, updating the labels to ('注视', 'AOI', '置信度') and swapping in
        :class:`_ReviewConfidenceTimelineCanvas`.  The confidence lane is
        Review-only; Epoch keeps the shared two-lane canvas.
        """
        # Update label column to ('注视', 'AOI', '置信度')
        if hasattr(self, "page6_timeline_labels") and self.page6_timeline_labels is not None:
            self.page6_timeline_labels._labels = ("注视", "AOI", "置信度")
            self.page6_timeline_labels.update()
        if hasattr(self, "page6_timeline_label_column") and self.page6_timeline_label_column is not None:
            col_layout = self.page6_timeline_label_column.layout()
            if col_layout is not None:
                col_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Swap canvas inside page6_timeline_content
        original = self.page6_timeline
        self._define_timeline_canvas = original

        timeline = _ReviewConfidenceTimelineCanvas(self.page6_timeline_content)
        timeline.setProperty("page5Golden", True)
        timeline.LANE_ROW_HEIGHT = int(
            getattr(original, "LANE_ROW_HEIGHT", PAGE5_TIMELINE_LANE_HEIGHT)
        )
        timeline.LANE_EVENT_BAR_HEIGHT = int(
            getattr(original, "LANE_EVENT_BAR_HEIGHT", PAGE5_TIMELINE_EVENT_BAR_HEIGHT)
        )
        timeline.LANE_EVENT_BAR_TOP_OFFSET = int(
            getattr(
                original,
                "LANE_EVENT_BAR_TOP_OFFSET",
                (PAGE5_TIMELINE_LANE_HEIGHT - PAGE5_TIMELINE_EVENT_BAR_HEIGHT) // 2,
            )
        )
        timeline.setMinimumHeight(PAGE5_TIMELINE_CANVAS_HEIGHT)
        timeline.setMaximumHeight(PAGE5_TIMELINE_CANVAS_HEIGHT)
        timeline.setFixedHeight(PAGE5_TIMELINE_CANVAS_HEIGHT)
        timeline.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        timeline.seek_requested.connect(self._on_page6_timeline_seek)
        timeline.fixation_selection_requested.connect(
            self._on_review_timeline_fixation_selection
        )
        timeline.playhead_timestamp_changed.connect(
            self._update_page6_timeline_current
        )
        timeline.time_range_changed.connect(self._update_page6_timeline_range)
        timeline.viewport_us_changed.connect(self._update_page6_timeline_range)

        if hasattr(self, "page6_timeline_content") and self.page6_timeline_content is not None:
            content_layout = self.page6_timeline_content.layout()
            if content_layout is not None:
                content_layout.removeWidget(original)
                original.hide()
                content_layout.addWidget(timeline)
            # Detach the replaced canvas. Left connected, its empty time range
            # resizes the shared content to the bare viewport width on every
            # viewport change, collapsing the scroll range (visible jump to 0).
            for signal, slot in (
                (self.page6_timeline_scroll.viewport_width_changed, original.set_viewport_width),
                (original.width_changed, self.page6_timeline_content.sync_width),
                (original.width_changed, self._sync_page6_timeline_visible_window),
                (original.time_range_changed, self._sync_page6_timeline_visible_window),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            self.page6_timeline_content.board = timeline
            self.page6_timeline_content.ruler._board = timeline
            self.page6_timeline_scroll.viewport_width_changed.connect(
                timeline.set_viewport_width
            )
            timeline.width_changed.connect(
                self.page6_timeline_content.sync_width
            )
            timeline.width_changed.connect(self._sync_page6_timeline_visible_window)
            timeline.time_range_changed.connect(
                self._sync_page6_timeline_visible_window
            )
            timeline.viewport_us_changed.connect(
                self._sync_page6_timeline_visible_window
            )
            timeline.playhead_timestamp_changed.connect(
                self._sync_page6_timeline_visible_window
            )

        self.page6_timeline = timeline
        self.timeline_canvas = timeline
        self.page6_timeline_labels.LANE_ROW_HEIGHT = timeline.LANE_ROW_HEIGHT
        self.page6_timeline_labels.setFixedSize(
            _Page6TimelineCanvas.TRACK_LABEL_WIDTH,
            timeline.height(),
        )
        self._update_page6_timeline_current()
        self._update_page6_timeline_range()
        self._sync_page6_timeline_visible_window()

    def _replace_review_operation_panel(self) -> None:
        """Replace only the lower-right run workspace with the Review card."""
        library_layout = self.library.layout()
        if library_layout is None:
            return
        library_layout.removeWidget(self.library.run_workspace)
        self.library.run_workspace.hide()
        self._define_run_workspace = self.library.run_workspace

        operation_panel = _ReviewAoiOperationPanel(
            self.library,
            version_workspace_parent=self.library,
        )
        operation_panel.natural_height_changed.connect(
            self._queue_review_inspector_layout_refresh
        )
        operation_panel.remapping_requested.connect(self.remapping_requested.emit)
        operation_panel.reference_session_invalidated.connect(
            self._on_review_reference_session_invalidated
        )
        operation_panel.sam2_reselect_requested.connect(self.sam2_reselect_requested.emit)
        operation_panel.sam2_cancel_requested.connect(self.sam2_cancel_requested.emit)
        operation_panel.sam2_undo_requested.connect(self.sam2_undo_requested.emit)
        operation_panel.sam2_clear_requested.connect(self.sam2_clear_requested.emit)
        operation_panel.save_reference_requested.connect(self.save_reference_requested.emit)
        operation_panel.rebuild_requested.connect(self.rebuild_requested.emit)
        operation_panel.manual_inspection_requested.connect(
            self.manual_inspection_requested.emit
        )
        operation_panel.unassign_requested.connect(self.unassign_requested.emit)
        operation_panel.fixation_decision_requested.connect(
            self.fixation_decision_requested.emit
        )
        operation_panel.fixation_revision_action_requested.connect(
            self._on_review_fixation_revision_action
        )
        operation_panel.fixation_revision_confirm_requested.connect(
            self._on_review_fixation_revision_confirm
        )
        operation_panel.review_summary_requested.connect(
            self.review_session_summary_requested.emit
        )
        operation_panel.review_publish_requested.connect(
            self.review_session_publish_requested.emit
        )
        operation_panel.object_selected.connect(self.review_object_selected.emit)
        operation_panel.execute_pending_requested.connect(self.execute_pending_requested.emit)
        operation_panel.withdraw_draft_requested.connect(
            self.withdraw_review_draft_requested.emit
        )
        operation_panel.retry_draft_requested.connect(
            self.retry_review_draft_requested.emit
        )
        operation_panel.version_selected.connect(self._on_review_version_selected)
        operation_panel.version_delete_requested.connect(
            self._on_review_version_delete_requested
        )
        operation_panel.range_slider.range_changed.connect(
            self._on_review_operation_range_changed
        )
        library_layout.addWidget(operation_panel, 0)
        version_workspace_index = library_layout.indexOf(operation_panel)
        library_layout.insertWidget(
            version_workspace_index,
            operation_panel.version_workspace,
            0,
        )
        self.review_operation_panel = operation_panel
        self.library.review_operation_panel = operation_panel
        self.review_mapping_version_workspace = operation_panel.version_workspace
        self.library.review_mapping_version_workspace = operation_panel.version_workspace

    def _on_review_reference_session_invalidated(self) -> None:
        """Remove a stale transient mask from the shared Page6 canvas."""
        super().set_candidate(None)

    def _add_review_overlay_controls(self) -> None:
        """Add the Mapping visibility switch beside Review editor actions."""
        overlay_row = getattr(self, "page6_overlay_row", None)
        editor_tools = getattr(self.library, "editor_tools_panel", None)
        if overlay_row is None or editor_tools is None:
            return

        mapping = QToolButton(editor_tools)
        mapping.setObjectName("aoiPage6OverlayToggle")
        mapping.setProperty("reviewOverlayControl", True)
        mapping.setText("显示 Mapping 结果")
        mapping.setCheckable(True)
        mapping.setChecked(True)
        mapping.setAccessibleName("显示 Mapping 结果")
        mapping.setToolTip("在视频上叠加 AOI Define 已完成的 mapping/tracking mask")
        mapping.toggled.connect(self._on_review_overlay_toggled)

        overlay_row.addWidget(mapping)
        overlay_row.addStretch(1)
        self.page6_show_mapping_result_btn = mapping
        self.page6_show_mapping_btn = mapping
        self.show_mapping_result_btn = mapping

    def _configure_review_inspector_content(self) -> None:
        """Let the shared inspector fit its fixed viewport before scrolling."""
        library_panel = self.library.findChild(QFrame, "aoiPage6LibraryPanel")
        self._review_library_panel = library_panel
        if library_panel is None:
            return
        self.library.setMinimumWidth(0)
        library_panel.setMinimumWidth(0)
        library_panel.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred,
        )

        # The Define page can place these actions side by side at a wider
        # inspector width. Review has a dense version/operation editor in the
        # same 288 px column, so stack the two existing actions without
        # changing their identities or signal wiring.
        layout = library_panel.layout()
        actions_item = layout.itemAt(1) if layout is not None else None
        actions = actions_item.layout() if actions_item is not None else None
        if isinstance(actions, QBoxLayout):
            actions.setDirection(QBoxLayout.Direction.TopToBottom)
            actions.setSpacing(6)
        for button in (self.library.add_frame_btn, self.library.add_photo_btn, getattr(self.library, "add_semantic_btn", None)):
            if button is not None:
                button.hide()

    def _on_review_overlay_toggled(self, _checked: bool = False) -> None:
        self._apply_page6_video_overlays()

    def set_playback_state(self, state: PlaybackState) -> None:
        super().set_playback_state(state)
        paused = state in {
            PlaybackState.READY,
            PlaybackState.PAUSED,
            PlaybackState.ENDED,
        }
        self.review_operation_panel.set_paused(paused or state is PlaybackState.SEEKING)
        if paused:
            if self._review_timeline_focus_restore_pending:
                # Page6 disables its timeline while a seek is in flight.  A
                # focus request made during that interval is discarded by Qt,
                # so retry after the paused state has re-enabled the widget.
                QTimer.singleShot(0, self._restore_review_timeline_focus)
            # A pause signal can arrive before the next decoded frame.  Use
            # the controller's current frame scalar to refresh the panel
            # immediately; the following frame callback remains idempotent.
            self._sync_review_current_fixation(self.review_frame_index, force=True)
            self._request_review_context_if_ready()
            self._apply_pending_review_revision_action()
        else:
            # A later pause can resolve a new frame; the key is recomputed by
            # ``_request_review_context_if_ready`` after the playhead moves.
            self._review_context_request_key = None

    def _review_fixation_index_for_items(self):
        """Return the frame-span index for the fixation tuple in use.

        The index is rebuilt only when the iterated tuple object, its length,
        or an input of ``_fixation_span`` changes.  That method reads only the
        frame-coordinate flag, the frame-index base and the total frame count
        from the timeline; the fixation objects are immutable DTOs.
        """
        items = self._review_fixation_items()
        timeline = self.page6_timeline
        span_inputs = (
            bool(timeline._source_uses_frame_coordinate),
            int(timeline._source_frame_index_base),
            int(timeline._total_frames),
        )
        cached = self._review_fixation_index_cache
        if (
            cached is not None
            and cached[0] is items
            and cached[1] == len(items)
            and cached[2] == span_inputs
        ):
            return cached[3]
        index = build_fixation_frame_index(items, timeline._fixation_span)
        self._review_fixation_index_cache = (items, len(items), span_inputs, index)
        return index

    def _review_fixation_for_frame(self, frame_index: int | None):
        if frame_index is None:
            return None
        selected_ids = tuple(
            getattr(self.review_frame_selector, "selected_fixation_ids", lambda: ())()
            or ()
        )
        context_fixation_id = str(
            getattr(self._review_fixation_context, "fixation_id", "") or ""
        ).strip()
        return select_fixation_for_frame(
            self._review_fixation_index_for_items(),
            int(frame_index),
            selected_ids=selected_ids,
            context_fixation_id=context_fixation_id,
            fixation_id_of=fixation_identity,
        )

    def _sync_review_current_fixation(
        self,
        frame_index: int | None,
        *,
        force: bool = False,
    ) -> None:
        if not self.review_is_paused and not force:
            # Playback only refreshes the compact summary row.  It reuses the
            # already loaded fixation index: no disk read, no context request
            # and no revision-action rebuild on a decoder tick.
            self.review_operation_panel.set_playing_summary(
                self._review_fixation_for_frame(frame_index), frame_index
            )
            return
        fixation = self._review_fixation_for_frame(frame_index)
        context = self._review_fixation_context
        if context is not None and (
            getattr(context, "frame_index", None) is None
            or frame_index is None
            or int(getattr(context, "frame_index")) != int(frame_index)
        ):
            self.set_review_fixation_context(None)
        self.review_operation_panel.set_current_fixation(fixation, frame_index)
        fixation_id = str(getattr(fixation, "fixation_id", "") or "").strip() or None
        if fixation_id != self._review_current_fixation_id:
            self._review_current_fixation_id = fixation_id
            self.review_current_fixation_changed.emit(fixation)

    def _on_review_fixation_revision_action(self, operation: str) -> None:
        """Freeze the player before a single-fixation revision starts."""
        normalized = str(operation or "").strip().upper()
        panel = self.review_operation_panel
        workspace = panel.fixation_workspace
        if normalized not in {
            workspace.ASSIGN_OPERATION,
            workspace.DELETE_OPERATION,
        }:
            return
        if not self.review_is_paused:
            # The revision must target one frozen frame; ask the shared player
            # to pause and finish the request from the paused state callback.
            self._pending_review_revision_operation = normalized
            panel.set_revision_status(
                "正在暂停视频以冻结 fixation",
                "人工修订以暂停帧上的唯一 fixation 为目标，暂停后再选择目标 AOI。",
            )
            self.pause_requested.emit()
            return
        self._pending_review_revision_operation = None
        panel.begin_fixation_revision(normalized)

    def _apply_pending_review_revision_action(self) -> None:
        operation = self._pending_review_revision_operation
        self._pending_review_revision_operation = None
        if not operation:
            return
        panel = self.review_operation_panel
        if panel.begin_fixation_revision(operation):
            # A confirm issued while the film was playing lands here once the
            # frame is frozen; submit it immediately (one-click confirm).
            workspace = panel.fixation_workspace
            if workspace.consume_pending_auto_confirm():
                workspace.confirm_now()

    def set_fixation_commit_available(self, available: bool) -> None:
        """Enable the true one-click commit once bootstrap owns that chain."""
        self.review_operation_panel.set_fixation_commit_available(available)

    def set_review_session_summary(self, summary: object | None) -> None:
        """Render the recording-level Review progress in the settlement area."""
        self.review_operation_panel.set_review_session_summary(summary)

    def set_review_publishing(self, publishing: bool) -> None:
        self.review_operation_panel.set_review_publishing(publishing)

    def set_review_publish_available(self, available: bool) -> None:
        """Enable the whole-recording confirmation once bootstrap owns it."""
        self.review_operation_panel.set_review_publish_available(available)

    def apply_fixation_review_result(self, result: object) -> None:
        """Apply a finished single-fixation confirmation to the operation area.

        The workspace holds its saving state from confirm until this callback,
        and the local draft is only cleared once the decision is staged.  A
        staged result carries no version: the page must not switch the
        displayed version — the head and its history stay exactly as they
        were.  Progress is re-read because the confirmed/unreviewed counts
        changed.
        """
        panel = self.review_operation_panel
        workspace = panel.fixation_workspace
        panel.set_fixation_saving(False)
        fixation_id = str(getattr(result, "fixation_id", "") or "").strip()
        if fixation_id:
            self._review_current_fixation_id = fixation_id
        if workspace.has_draft and (
            not fixation_id or workspace.draft_fixation_id == fixation_id
        ):
            workspace.clear_draft()
        status = str(getattr(result, "commit_status", "") or "").strip().upper()
        decision = str(getattr(result, "effective_decision", "") or "").strip().upper()
        if status == "DUPLICATE":
            panel.set_revision_status(
                "该确认已提交过",
                "该确认已提交过，返回既有暂存结果。",
            )
        elif decision == "MANUAL_UNASSIGNED":
            panel.set_revision_status(
                "已删除 AOI 标签（暂存）",
                "该 fixation 的 AOI 标签已清除并暂存；时间轴泳道已显示人工标记，"
                "点击“确认 review 完成”后统一生成为一个新版本。",
            )
        else:
            panel.set_revision_status(
                "已记录人工确认",
                "该确认已暂存；时间轴泳道已显示人工标记，"
                "点击“确认 review 完成”后统一生成为一个新版本。",
            )
        self.review_session_summary_requested.emit()
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.OtherFocusReason)

    def clear_fixation_review_saving(self) -> None:
        """Release the workspace saving state after a failed commit."""
        self.review_operation_panel.set_fixation_saving(False)
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_review_fixation_revision_confirm(
        self,
        operation: str,
        target_aoi_id: str,
    ) -> None:
        """Hand one confirmed draft to the page's commit or staged path."""
        panel = self.review_operation_panel
        workspace = panel.fixation_workspace
        normalized = str(operation or "").strip().upper()
        if workspace.draft_is_stale:
            panel.set_revision_status(
                "草稿不属于当前 fixation",
                "请回到草稿对应的 fixation 再确认，或点击取消修改放弃本次草稿。",
            )
            return
        if normalized == workspace.ASSIGN_OPERATION and not str(target_aoi_id or "").strip():
            panel.set_revision_status(
                "请选择目标 AOI",
                "指定 fixation 需要从当前项目的 AOI Library 中明确选择一个目标。",
            )
            return
        if normalized == workspace.DELETE_OPERATION and not workspace.commit_available:
            panel.set_revision_status(
                "删除入口尚未接线",
                "后端已支持 fixation 级清除 AOI（UNASSIGN_FIXATION_AOI），"
                "但单条提交入口尚未接线；不会改用 MARK_NON_FIXATION 代替，"
                "草稿保留可取消。",
            )
            return
        fixation_id = str(
            workspace.draft_fixation_id
            or getattr(workspace.fixation, "fixation_id", "")
            or ""
        ).strip()
        if workspace.commit_available:
            panel.set_fixation_saving(True)
            panel.set_revision_status(
                "正在记录人工确认（不生成版本）",
                "该确认会暂存为一条待发布决定；时间轴泳道立即显示人工标记，"
                "点击结算区的“确认 review 完成”后统一生成一个新版本。",
            )
            self.fixation_review_commit_requested.emit(
                normalized,
                str(target_aoi_id or ""),
                fixation_id,
            )
            return
        self._stage_fixation_revision(normalized, str(target_aoi_id or ""))

    def _stage_fixation_revision(self, operation: str, target_aoi_id: str) -> None:
        """Temporary path while the single-commit entry is not landed.

        It reuses the existing fixation-decision draft interface (which is
        already scoped to one fixation) and never triggers the global pending
        batch: the queue's own "应用修订" action remains the explicit commit.
        """
        panel = self.review_operation_panel
        workspace = panel.fixation_workspace
        if operation != workspace.ASSIGN_OPERATION:
            panel.set_revision_status(
                "暂存不可用",
                "当前暂存路径只支持 fixation 指定；删除需要单条提交入口。",
            )
            return
        # The landed draft interface resolves the target from the AOI Library
        # selection, so mirror the workspace target before emitting.  This is
        # the same path a library-card click takes.
        self._on_review_aoi_selected(target_aoi_id)
        panel.request_fixation_decision(workspace.ASSIGN_OPERATION)

    def _request_review_context_if_ready(self, *, force: bool = False) -> None:
        """Warm frozen context on pause or an explicit user interaction."""
        if not self.review_is_paused and not force:
            return
        aoi_id = self.review_operation_panel.selected_aoi_id
        recording_id = str(self._page6_current_recording_id or "").strip()
        frame_index = self.review_frame_index
        mapping_run_id = self.review_mapping_run_id
        if not aoi_id or not recording_id or frame_index is None or not mapping_run_id:
            return
        if self._review_fixation_for_frame(frame_index) is None:
            # No fixation or an overlap without an explicit selection.  Do
            # not ask the context API to silently choose one of the rows.
            return
        key = (
            recording_id,
            int(frame_index),
            str(mapping_run_id),
            self.review_display_version_id,
            str(aoi_id),
        )
        if key == self._review_context_request_key:
            return
        if self._review_fixation_context is not None:
            context_frame = getattr(self._review_fixation_context, "frame_index", None)
            context_aoi = str(
                getattr(self._review_fixation_context, "selected_aoi_id", "") or ""
            )
            if context_frame == int(frame_index) and context_aoi == str(aoi_id):
                return
        self._review_context_request_key = key
        self.review_context_requested.emit(str(aoi_id))

    def set_frame_presentation(self, presentation) -> None:
        """Keep the operation card synchronized with the visible playhead."""
        super().set_frame_presentation(presentation)
        frame = getattr(presentation, "frame", None)
        frame_index = getattr(frame, "frame_index", None)
        self._review_initial_seek_waiting_for_frame = False
        self._maybe_seek_initial_review_fixation(frame_index)
        force = self._review_explicit_seek_pending
        self._review_explicit_seek_pending = False
        self._sync_review_current_fixation(frame_index, force=force)
        cached = self._review_mapping_frame_data
        if (
            cached is not None
            and frame_index is not None
            and getattr(cached, "frame_index", None) is not None
            and int(getattr(cached, "frame_index")) == int(frame_index)
        ):
            # ``AOIPage.set_frame_presentation`` and its overlay update run in
            # one Qt callback.  Reapplying an exact cached payload here makes
            # frame+raster+mapping presentation atomic from the user's point
            # of view, while ``set_mapping_frame_data`` retains all source,
            # version, recording and frame identity guards.
            self.set_mapping_frame_data(cached)
        self._request_review_context_if_ready(force=force)

    def _emit_page6_seek(self) -> None:
        """Mark a user slider seek so the frozen panel refreshes once."""
        self._review_explicit_seek_pending = True
        super()._emit_page6_seek()

    def _on_page6_timeline_seek(self, frame_idx: int) -> None:
        """Pause, seek, and refresh Review state for a timeline selection."""
        self._review_explicit_seek_pending = True
        # Timeline selection is an inspection action.  Pausing here keeps the
        # fixation identity stable while the shared player seeks to the click.
        self.pause_requested.emit()
        target_frame = max(0, int(frame_idx))
        self._sync_review_current_fixation(target_frame, force=True)
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.set_playhead(target_frame)
        super()._on_page6_timeline_seek(target_frame)

    def _on_review_timeline_fixation_selection(self, payload: object) -> None:
        """Select a unique timeline fixation and expose overlaps explicitly."""
        try:
            frame_index, fixation_ids = payload
            frame_index = int(frame_index)
            fixation_ids = tuple(str(item).strip() for item in fixation_ids if str(item).strip())
        except (TypeError, ValueError):
            return
        if len(fixation_ids) == 1:
            self._review_current_fixation_id = fixation_ids[0]
            self.review_frame_selector.set_selected_fixation_ids(
                fixation_ids,
                anchor_id=fixation_ids[0],
            )
            self.set_review_fixation_context(None)
            self._sync_review_current_fixation(frame_index, force=True)
            return
        # Clearing the selector also clears any previous explicit choice.  A
        # multi-hit click must never retain a stale context fixation.
        self._review_current_fixation_id = None
        self.review_frame_selector.set_selected_fixation_ids(())
        self.set_review_fixation_context(None)
        self._sync_review_current_fixation(frame_index, force=True)
        if len(fixation_ids) > 1:
            self.review_operation_panel.set_revision_status(
                "需要明确选择 fixation",
                "当前时间轴位置与多个 fixation 重叠，请点击条带中的单个 fixation 后再修订。",
            )

    def set_error(self, error: object) -> None:
        """Show shared AOI errors and release Review-only busy states."""
        code = str(getattr(error, "code", "") or "")
        message = str(
            getattr(error, "message", "")
            or getattr(error, "title", "")
            or "请检查当前 fixation、对象和 Mapping 版本后重试。"
        )
        review_error_codes = {
            "REVIEW_REFERENCE_ACCEPT_FAILED",
            "REVIEW_REBUILD_INVALID",
            "REVIEW_REBUILD_FAILED",
            "REVIEW_FIXATION_DECISION_INVALID",
            "REVIEW_FIXATION_DECISION_UNAVAILABLE",
            "REVIEW_FIXATION_DECISION_FAILED",
            "REVIEW_BATCH_INVALID",
            "REVIEW_BATCH_UNAVAILABLE",
            "REVIEW_BATCH_EXECUTION_FAILED",
            "REVIEW_BATCH_CANCELLED",
        }
        # Review draft failures are neither video decoding nor SAM inference
        # failures. Showing them through AOIPage.set_error() incorrectly
        # changes the shared player state to “播放失败” and hides the useful
        # message below the fold. Keep the status in the Review workspace.
        if code not in review_error_codes:
            super().set_error(error)
        if code in {
            "REVIEW_REFERENCE_ACCEPT_FAILED",
        }:
            self.review_operation_panel.set_reference_save_pending(False)
            self.set_review_revision_status("无法保存 reference", message)
        if code in {
            "REVIEW_REBUILD_INVALID",
            "REVIEW_REBUILD_FAILED",
        }:
            # A draft was not created, so there is no queue row or execute
            # button to explain the failure. Replace the optimistic status
            # immediately instead of leaving the panel at “正在暂存”.
            self.set_review_revision_status("无法暂存 AOI 重建", message)
        if code in {
            "REVIEW_FIXATION_DECISION_INVALID",
            "REVIEW_FIXATION_DECISION_UNAVAILABLE",
            "REVIEW_FIXATION_DECISION_FAILED",
        }:
            self.set_review_revision_status("无法暂存 fixation 修订", message)
        if code in {
            "REVIEW_BATCH_INVALID",
            "REVIEW_BATCH_UNAVAILABLE",
            "REVIEW_BATCH_EXECUTION_FAILED",
            "REVIEW_BATCH_CANCELLED",
        }:
            self.review_operation_panel.set_batch_running(False)
            if code in {"REVIEW_BATCH_INVALID", "REVIEW_BATCH_UNAVAILABLE"}:
                self.set_review_revision_status(
                    "Review 批次创建失败",
                    f"{message}；待处理项仍保留，请调整后重试。",
                )
            elif code == "REVIEW_BATCH_EXECUTION_FAILED":
                self.set_review_revision_status(
                    "Review 修订执行失败",
                    f"{message}；待处理项仍保留，可删除或重试。",
                )
            else:
                self.set_review_revision_status(
                    "Review 修订已取消",
                    "当前批次已取消；待处理项仍保留，可删除或重新执行。",
                )

    def set_editor_state(self, state: object) -> None:
        """Mirror the shared AOI controller state into Review-only actions."""
        super().set_editor_state(state)
        self.review_operation_panel.set_editor_state(state)

    @property
    def candidate(self):
        return self._candidate

    @property
    def review_reference(self):
        return self.review_operation_panel.review_reference

    @property
    def review_execution_block_reason(self) -> str | None:
        """Expose the operation-panel batch guard through the page contract."""
        return self.review_operation_panel.review_execution_block_reason

    def set_candidate(self, candidate) -> None:
        super().set_candidate(candidate)
        self.review_operation_panel.set_candidate(candidate)

    def set_review_reference(self, reference: object | None) -> None:
        self.review_operation_panel.set_review_reference(reference)

    def clear_review_reference(self) -> None:
        self.review_operation_panel.clear_review_reference()

    def reset_review_reference_session(self) -> None:
        """Start a clean, frame-bound Review reference session."""
        self.review_operation_panel.reset_reference_session(notify=False)
        super().set_candidate(None)

    def set_review_version_history(self, history: object | None) -> bool:
        """Display the active recording's immutable version lineage."""
        if history is None:
            # ``None`` clears the visible history while a new source/run is
            # being selected.  Keep a queued DTO intact: source_loaded can
            # arrive after this reset and must still be able to replay the
            # history that was already read by ReviewController.
            self._review_version_history_requested = False
            self._review_version_history_loaded = False
            self._review_version_history_mapping_run_id = None
            self.review_operation_panel.set_version_history(None)
            self._review_display_version_id = None
            self._clear_review_mapping_data()
            return True

        if not self._review_history_matches_active_source(history):
            # Version history is immutable and source-pinned.  A response can
            # legitimately win the worker race before the video descriptor;
            # retain it instead of dropping the only successful read.  The
            # source callback replays it through the same validation path.
            if self._review_history_targets_active_recording(history):
                self._pending_review_version_history = history
                self._review_version_history_requested = True
                self._review_version_history_loaded = False
            return False

        self._pending_review_version_history = None
        self._review_version_history_requested = True
        self._review_version_history_loaded = True
        self._review_version_history_mapping_run_id = str(
            getattr(history, "mapping_run_id", "") or ""
        ).strip() or None
        if (
            self._review_initial_seek_scope_for(
                mapping_run_id=self._review_version_history_mapping_run_id
            )
            != self._review_initial_seek_scope
        ):
            self._review_initial_seek_pending = True
        previous_version_id = self._review_display_version_id
        self.review_operation_panel.set_version_history(history)
        selected = self.review_operation_panel.display_version_id
        self._review_display_version_id = selected
        if selected != previous_version_id:
            # A version switch must invalidate the frame currently painted by
            # the previous lineage.  Bootstrap requests the same paused frame
            # again after the history/fixation snapshot is ready.
            self._clear_review_mapping_data()
        self._maybe_seek_initial_review_fixation(self.review_frame_index)
        # The reviewed head is known once the immutable lineage is applied, so
        # this is the natural point to (re)read the recording-level progress.
        self.review_session_summary_requested.emit()
        return True

    def _review_history_targets_active_recording(self, history: object) -> bool:
        """Return whether a not-yet-loaded history belongs to this target."""
        active_recording_id = str(
            self._page6_current_recording_id
            or self._review_fixation_load_recording_id
            or self._review_timeline_recording_id
            or ""
        ).strip()
        history_recording_id = str(
            getattr(history, "recording_id", "") or ""
        ).strip()
        return not active_recording_id or not history_recording_id or (
            active_recording_id == history_recording_id
        )

    def _review_history_matches_active_source(self, history: object) -> bool:
        """Validate recording/run/source identity before applying history."""
        if not self._review_history_targets_active_recording(history):
            return False
        active_recording_id = str(
            self._page6_current_recording_id
            or self._review_fixation_load_recording_id
            or self._review_timeline_recording_id
            or ""
        ).strip()
        current_runs = self.mapping_runs_for_recording(active_recording_id)
        history_run_id = str(getattr(history, "mapping_run_id", "") or "").strip()
        requested_run_id = str(
            self._review_version_history_mapping_run_id or ""
        ).strip()
        if current_runs and history_run_id and history_run_id not in current_runs:
            return False
        if requested_run_id and history_run_id and requested_run_id != history_run_id:
            return False

        versions = tuple(getattr(history, "versions", ()) or ())
        selected_version_id = str(
            self._review_display_version_id
            or getattr(history, "current_version_id", "")
            or ""
        ).strip()
        selected_version = next(
            (
                version
                for version in versions
                if str(getattr(version, "version_id", "") or "").strip()
                == selected_version_id
            ),
            None,
        )
        selected_source_id = str(
            getattr(selected_version, "analysis_source_id", "") or ""
        ).strip()
        current_source_id = str(
            getattr(self, "_analysis_overlay_source_id", "original_scene")
            or "original_scene"
        ).strip() or "original_scene"
        expected_source_id = ""
        if active_recording_id:
            expected_source_id = str(
                self.analysis_source_id_for_recording(active_recording_id)
                or ""
            ).strip()
        return not (
            (selected_source_id and current_source_id != selected_source_id)
            or (
                expected_source_id
                and selected_source_id
                and expected_source_id != selected_source_id
            )
        )

    def _replay_pending_review_version_history(self) -> bool:
        """Apply queued history after the matching ``source_loaded`` event."""
        history = self._pending_review_version_history
        if history is None or not self._review_history_matches_active_source(history):
            return False
        self._pending_review_version_history = None
        if not self.set_review_version_history(history):
            self._pending_review_version_history = history
            return False
        self.review_version_history_replayed.emit(history)
        return True

    def _on_review_version_selected(self, version_id: str) -> None:
        self._review_display_version_id = str(version_id or "").strip() or None
        if self._review_display_version_id:
            self.review_version_selected.emit(self._review_display_version_id)

    def _on_review_version_delete_requested(self, version_id: str) -> None:
        history = getattr(self.review_operation_panel, "_version_history", None)
        recording_id = str(
            self._page6_current_recording_id
            or getattr(history, "recording_id", "")
            or self._review_fixation_load_recording_id
            or self._review_timeline_recording_id
            or ""
        ).strip()
        if recording_id and version_id:
            self.review_version_delete_requested.emit(recording_id, version_id)

    def on_mapping_version_deleted(self, recording_id: str, version_id: str) -> None:
        active_rec = str(
            self._page6_current_recording_id
            or getattr(self.review_operation_panel._version_history, "recording_id", "")
            or ""
        ).strip()
        if not active_rec or active_rec == str(recording_id or "").strip():
            self.review_operation_panel.remove_version(version_id)

    def set_review_display_version(self, version_id: str | None) -> None:
        normalized = str(version_id).strip() if version_id else None
        changed = normalized != self._review_display_version_id
        self._review_display_version_id = normalized
        self.review_operation_panel.set_display_version(
            self._review_display_version_id,
            emit=False,
        )
        if changed:
            self._clear_review_mapping_data()

    def advance_review_head_version(self, version_id: str | None) -> None:
        """Forward a just-committed head to the version-history panel.

        ``review_head_version_id`` feeds the next commit's CAS expectation;
        advancing it synchronously keeps back-to-back confirmations valid
        while the version history is still reloading in the background.
        """
        self.review_operation_panel.advance_head_version(version_id)

    @property
    def review_frame_index(self) -> int | None:
        frame = self.page6_frame_canvas.current_frame
        value = getattr(frame, "frame_index", None)
        return int(value) if value is not None else None

    @property
    def review_mapping_run_id(self) -> str | None:
        history = getattr(self.review_operation_panel, "_version_history", None)
        if self._review_display_version_id and history:
            for v in getattr(history, "versions", ()) or ():
                if getattr(v, "version_id", None) == self._review_display_version_id:
                    v_run = getattr(v, "mapping_run_id", None)
                    if v_run:
                        return v_run
        data = self._review_mapping_frame_data
        data_run_id = str(getattr(data, "mapping_run_id", "") or "").strip()
        if data_run_id:
            return data_run_id
        runs = self.mapping_runs_for_recording(self._page6_current_recording_id or "")
        return runs[-1] if runs else None

    @property
    def review_fixation_context(self):
        return self._review_fixation_context

    @property
    def review_display_version_id(self) -> str | None:
        return self._review_display_version_id

    @property
    def review_head_version_id(self) -> str | None:
        """The reviewed head of the active recording's version lineage."""
        return self.review_operation_panel.head_version_id

    @property
    def review_is_paused(self) -> bool:
        return self.review_operation_panel.paused

    def begin_review_recording_load(self, recording_id: str | None) -> None:
        """Mark the recording whose asynchronous Review index is loading.

        The video source and the versioned fixation index are loaded by two
        independent workers.  The fixation response can legitimately arrive
        before the source-loaded callback; retaining this target lets the
        later callback distinguish that response from stale data for the
        previous recording instead of clearing the just-loaded timeline.
        """
        normalized = str(recording_id or "").strip() or None
        self._review_version_history_requested = False
        self._review_version_history_loaded = False
        self._pending_review_version_history = None
        self._review_version_history_mapping_run_id = None
        current = str(self._page6_current_recording_id or "").strip() or None
        previous_target = self._review_timeline_recording_id
        previous_fixations_target = self._review_fixations_recording_id
        same_recording = bool(
            normalized
            and normalized in {current, previous_target, previous_fixations_target}
        )
        self._review_fixation_load_recording_id = normalized
        self._review_initial_seek_pending = True
        self._review_initial_seek_waiting_for_frame = True
        if not same_recording:
            self._review_initial_seek_scope = None
        if not same_recording:
            # A new recording must not inherit the previous recording's
            # visible lanes.  For the same recording, however, the mapping
            # availability refresh can legitimately request the index again;
            # keep the last valid lanes painted until the replacement DTO
            # arrives so opening Review does not look like it lost its data.
            self._clear_review_timeline_events()
            self._clear_review_fixation_index()
        self._review_fixations_recording_id = normalized
        self._review_timeline_recording_id = normalized

    def begin_review_version_history_load(self, recording_id: str, mapping_run_id: str) -> None:
        """Mark the version context as pending before a frame can request data."""
        normalized_recording_id = str(recording_id or "").strip()
        current_recording_id = str(self._page6_current_recording_id or "").strip()
        if normalized_recording_id and current_recording_id and normalized_recording_id != current_recording_id:
            return
        self._review_version_history_requested = True
        self._review_version_history_loaded = False
        self._review_version_history_mapping_run_id = str(mapping_run_id or "").strip()

    @property
    def review_version_context_loading(self) -> bool:
        """Whether a version history request is in flight for this recording."""
        return self._review_version_history_requested and not self._review_version_history_loaded

    @property
    def review_version_context_loaded(self) -> bool:
        """Whether the active recording's version history was applied."""
        return self._review_version_history_loaded

    @property
    def review_version_history_mapping_run_id(self) -> str | None:
        """The mapping run whose version-history request is active."""
        return self._review_version_history_mapping_run_id

    def mark_review_version_history_failed(self) -> None:
        """Release a failed/deferred version load so the operator can retry."""
        self._review_version_history_requested = False
        self._review_version_history_loaded = False
        self._review_version_history_mapping_run_id = None
        self._pending_review_version_history = None

    def _clear_review_timeline_events(self) -> None:
        """Clear cached and painted event lanes for a recording transition."""
        self._review_timeline_events = ()
        self._review_timeline_recording_id = None
        self.page6_timeline.clear_events()

    def _clear_review_fixation_index(self) -> None:
        """Clear the Review-only fixation/timeline index as one unit."""
        self._review_fixations = ()
        self._review_fixations_recording_id = None
        self._review_context_timeline_fallback = False
        self.page6_timeline.set_fixations(())
        self.review_frame_selector.set_fixations(())

    def _review_initial_seek_scope_for(
        self,
        *,
        mapping_run_id: str | None = None,
    ) -> tuple[str, str, str]:
        recording_id = str(
            self._page6_current_recording_id
            or self._review_fixation_load_recording_id
            or ""
        ).strip()
        run_id = str(
            mapping_run_id
            or self._review_version_history_mapping_run_id
            or ""
        ).strip()
        source_id = str(
            self.analysis_source_id_for_recording(recording_id)
            or getattr(self, "_analysis_overlay_source_id", "original_scene")
            or "original_scene"
        ).strip()
        return recording_id, run_id, source_id

    def _maybe_seek_initial_review_fixation(self, frame_index: object) -> None:
        """Land on the first fixation if a new Review view starts at frame zero."""
        if (
            not self._review_initial_seek_pending
            or self._review_initial_seek_waiting_for_frame
            or not self._review_version_history_loaded
            or not self._review_fixations
        ):
            return
        scope = self._review_initial_seek_scope_for()
        if not scope[0] or not scope[1]:
            return
        if self._review_initial_seek_scope == scope:
            self._review_initial_seek_pending = False
            return
        try:
            current = int(frame_index)
        except (TypeError, ValueError):
            return
        if current != 0:
            self._review_initial_seek_scope = scope
            self._review_initial_seek_pending = False
            return

        def local_start(fixation):
            raw_start = getattr(fixation, "start_frame", None)
            if self.page6_timeline._source_uses_frame_coordinate:
                return self.page6_timeline._local_source_frame(raw_start)
            try:
                return int(raw_start)
            except (TypeError, ValueError):
                return None

        eligible = tuple(
            (frame, fixation)
            for fixation in self._review_fixations
            if (frame := local_start(fixation)) is not None
        )
        if not eligible:
            self._review_initial_seek_scope = scope
            self._review_initial_seek_pending = False
            return
        target, _fixation = min(
            eligible,
            key=lambda item: (
                item[0],
                str(getattr(item[1], "fixation_id", "") or ""),
            ),
        )
        self._review_initial_seek_scope = scope
        self._review_initial_seek_pending = False
        if target > 0:
            self._on_page6_timeline_seek(target)

    def _restore_review_timeline_content(self) -> None:
        """Repaint cached Review lanes after a late source/selection callback.

        ``AOIPage.set_source`` also synchronizes the shared recording
        selector.  That selector can call ``set_current_recording`` on the
        Review canvas, which intentionally clears its local paint cache when
        the identity changes.  The data itself is still valid and lives in
        the page/controller DTO state, so reapply it after the shared Page6
        lifecycle callback completes.
        """
        if self._review_timeline_events:
            self.page6_timeline.set_events(
                self._review_timeline_events,
                start_us=0,
                end_us=self._page6_duration_us,
            )
        if self._review_fixations:
            self.page6_timeline.set_fixations(self._review_fixations)

    def _review_fixation_items(self) -> tuple[object, ...]:
        """Return authoritative fixations or the paused-context bridge row."""
        if self._review_fixations:
            return self._review_fixations
        if self._review_context_timeline_fallback:
            return tuple(getattr(self.page6_timeline, "_fixations", ()) or ())
        return ()

    def _seed_review_timeline_from_context(
        self,
        context: object | None,
    ) -> object | None:
        """Show the paused mapping while the full index catches up.

        Page7 receives a frame-scoped context and the complete fixation index
        through separate asynchronous requests.  The context is enough to
        paint the current fixation and its selected AOI, so use it as a
        temporary one-row bridge.  It is replaced by the authoritative
        review-fixations payload when that arrives.
        """
        if self._review_fixations or context is None:
            return None
        context_recording_id = str(getattr(context, "recording_id", "") or "").strip()
        current_recording_id = str(self._page6_current_recording_id or "").strip()
        if (
            context_recording_id
            and current_recording_id
            and context_recording_id != current_recording_id
        ):
            return None

        fixation_id = str(getattr(context, "fixation_id", "") or "").strip()
        start = getattr(context, "fixation_start_frame", None)
        end = getattr(context, "fixation_end_frame", None)
        if not fixation_id or start is None or end is None:
            return None
        try:
            start_frame = int(start)
            end_frame = int(end)
        except (TypeError, ValueError):
            return None
        if end_frame < start_frame:
            start_frame, end_frame = end_frame, start_frame

        object_ids = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in tuple(getattr(context, "object_ids", ()) or ())
                if str(item).strip()
            )
        )
        selected_object_id = str(
            getattr(context, "selected_object_id", "") or ""
        ).strip()
        if selected_object_id and selected_object_id not in object_ids:
            object_ids = (*object_ids, selected_object_id)
        selected_aoi_id = str(
            getattr(context, "selected_aoi_id", "") or ""
        ).strip()
        candidate_aoi_ids = tuple(
            dict.fromkeys(
                str(item).strip()
                for item in tuple(getattr(context, "candidate_aoi_ids", ()) or ())
                if str(item).strip()
            )
        )
        try:
            frame_index = int(getattr(context, "frame_index", start_frame))
        except (TypeError, ValueError):
            frame_index = start_frame
        frame_index = max(start_frame, min(frame_index, end_frame))

        assignments = ()
        mapping_data_aoi_ids = {
            str(getattr(annotation, "aoi_id", "") or "").strip()
            for annotation in tuple(
                getattr(self._review_mapping_frame_data, "annotations", ()) or ()
            )
            if str(getattr(annotation, "aoi_id", "") or "").strip()
        }
        has_assignment_evidence = (
            selected_aoi_id in candidate_aoi_ids
            or selected_aoi_id in mapping_data_aoi_ids
        )
        if selected_object_id and selected_aoi_id and has_assignment_evidence:
            assignments = (
                MappingAssignmentView(
                    object_id=selected_object_id,
                    frame_index=frame_index,
                    aoi_id=selected_aoi_id,
                    assignment_status="AUTO",
                    fixation_id=fixation_id,
                    event_run_id=str(getattr(context, "event_run_id", "") or ""),
                    candidate_aoi_ids=candidate_aoi_ids,
                    source="review_context",
                ),
            )
        fallback = ReviewFixationView(
            fixation_id=fixation_id,
            event_run_id=str(getattr(context, "event_run_id", "") or ""),
            start_frame=start_frame,
            end_frame=end_frame,
            object_ids=object_ids,
            assignments=assignments,
        )
        self._review_context_timeline_fallback = True
        self.page6_timeline.set_fixations((fallback,))
        self.review_frame_selector.set_fixations((fallback,))
        return fallback

    def set_review_fixation_context(self, context: object | None) -> None:
        if context is not None:
            context_recording_id = str(getattr(context, "recording_id", "") or "")
            current_recording_id = str(self._page6_current_recording_id or "")
            context_version_id = str(getattr(context, "version_id", "") or "").strip()
            context_frame = getattr(context, "frame_index", None)
            # Context arrives asynchronously after a seek/version change. A
            # previous-version context would otherwise paint a valid-looking
            # frozen fixation while the panel correctly disables mutations.
            if (
                current_recording_id
                and context_recording_id
                and context_recording_id != current_recording_id
            ):
                return
            if (
                self._review_display_version_id
                and context_version_id
                and context_version_id != self._review_display_version_id
            ):
                return
            current_frame = self.review_frame_index
            if (
                current_frame is not None
                and context_frame is not None
                and int(context_frame) != current_frame
            ):
                return
        previous_context = getattr(self, "_review_fixation_context", None)
        self._review_fixation_context = context
        self.review_operation_panel.set_fixation_context(context)
        if context is None:
            if not self._review_fixations:
                self._clear_review_fixation_index()
            self._review_context_request_key = None
            return
        self._seed_review_timeline_from_context(context)
        fixation_id = str(getattr(context, "fixation_id", "") or "")
        start = getattr(context, "fixation_start_frame", None)
        end = getattr(context, "fixation_end_frame", None)
        if fixation_id and start is not None and end is not None:
            previous_fixation_id = str(
                getattr(previous_context, "fixation_id", "") or ""
            )
            # A newly frozen fixation must become the default rebuild range.
            # Preserve a multi-fixation selection only while the user changes
            # the object inside the same fixation; otherwise stale ranges
            # could be submitted for the newly paused frame.
            if (
                previous_fixation_id != fixation_id
                or not self.review_frame_selector.selected_fixation_ids()
            ):
                self.review_frame_selector.set_selected_fixation_ids((fixation_id,))
            # The frozen state is expressed by the workspace itself (fixation
            # number + enabled actions); no standing status text is painted.
            self.review_operation_panel.set_revision_status("", "")

    def set_pending_review_draft_count(self, count: int) -> None:
        self.review_operation_panel.set_pending_draft_count(count)

    def set_pending_review_drafts(self, drafts) -> None:
        self.review_operation_panel.set_pending_review_drafts(drafts)
        self._refresh_pending_mapping_overlay()

    def upsert_pending_review_draft(self, draft: object) -> None:
        self.review_operation_panel.upsert_pending_review_draft(draft)
        self._refresh_pending_mapping_overlay()

    def remove_pending_review_drafts(self, draft_ids) -> None:
        self.review_operation_panel.remove_pending_review_drafts(draft_ids)
        self._refresh_pending_mapping_overlay()

    def set_review_batch_running(self, running: bool) -> None:
        self.review_operation_panel.set_batch_running(running)

    def set_review_batch_progress(self, progress: object) -> None:
        """Render backend batch progress without coupling the page to storage."""
        current_recording_id = str(self._page6_current_recording_id or "")
        progress_recording_id = str(getattr(progress, "recording_id", "") or "")
        if (
            current_recording_id
            and progress_recording_id
            and current_recording_id != progress_recording_id
        ):
            return
        self.review_operation_panel.set_batch_progress(progress)
        fraction = float(getattr(progress, "overall_fraction", 0.0) or 0.0)
        message = str(getattr(progress, "message", "") or "Review 修订正在执行")
        message = f"{message} · {max(0.0, min(1.0, fraction)):.0%}"
        self.review_operation_panel.set_revision_status("Review 修订执行中", message)

    def set_review_revision_status(self, status: str, hint: str | None = None) -> None:
        self.review_operation_panel.set_revision_status(status, hint)

    def _apply_page6_video_overlays(self, frame_time_us: int | None = None) -> None:
        """Apply the shared gaze/event overlays plus Review-specific layers."""
        super()._apply_page6_video_overlays(frame_time_us)
        # Re-assert the Review presentation policy after the shared Page6
        # overlay pass.  This is intentionally a canvas policy, so even a
        # generic ``present_frame`` carrying semantic fields cannot draw text
        # here; the cached semantic rows remain available to Review logic.
        self.page6_frame_canvas.set_semantic_overlay_allowed(False)
        self.page6_frame_canvas.set_show_semantic_overlay(False)
        mapping_button = getattr(self, "page6_show_mapping_result_btn", None)
        show_mapping = True if mapping_button is None else mapping_button.isChecked()
        self.page6_frame_canvas.set_overlay_options(
            show_mapping_mask=show_mapping,
            # AOI/match text is painted by the Review callout layer at its
            # fixation position.  Mask labels stay disabled to avoid a second,
            # unanchored label on the same frame.
            show_aoi_labels=False,
            show_gaze=self.page6_show_gaze_btn.isChecked(),
            # Event text remains in the timeline; Review mapping annotations
            # use their own source-position callout layer.
            show_events=False,
            mask_opacity=0.45,
        )

    @property
    def mapping_frame_data(self):
        """Return the latest frame-scoped mapping payload shown by Review."""
        return self._review_mapping_frame_data

    def set_mapping_frame_data(self, data: object) -> None:
        """Paint persisted masks and AOI-name labels for exactly this frame."""
        current_recording_id = str(self._page6_current_recording_id or "")
        data_recording_id = str(getattr(data, "recording_id", "") or "")
        if current_recording_id and data_recording_id and data_recording_id != current_recording_id:
            self._log_mapping_frame_rejection(
                "recording_mismatch",
                data,
                current_recording_id=current_recording_id,
                data_recording_id=data_recording_id,
            )
            return
        current_source_id = str(
            getattr(self, "_analysis_overlay_source_id", "original_scene")
            or "original_scene"
        ).strip() or "original_scene"
        data_source_id = str(
            getattr(data, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip() or "original_scene"
        # Source identity is part of the frame DTO.  A late response from a
        # previous original/external run must never repaint the current video
        # even when recording, frame and mapping version happen to match.
        if current_source_id != data_source_id:
            self._log_mapping_frame_rejection(
                "analysis_source_mismatch",
                data,
                current_recording_id=current_recording_id,
                data_recording_id=data_recording_id,
                current_source_id=current_source_id,
                data_source_id=data_source_id,
            )
            return
        current_frame = self.page6_frame_canvas.current_frame
        data_frame_index = getattr(data, "frame_index", None)
        if current_frame is not None and data_frame_index is not None:
            if int(data_frame_index) != int(current_frame.frame_index):
                self._log_mapping_frame_rejection(
                    "frame_mismatch",
                    data,
                    current_recording_id=current_recording_id,
                    data_recording_id=data_recording_id,
                    current_source_id=current_source_id,
                    data_source_id=data_source_id,
                    current_frame_index=current_frame.frame_index,
                    data_frame_index=data_frame_index,
                )
                return
        data_version_id = str(getattr(data, "version_id", "") or "").strip() or None
        if self._review_display_version_id:
            # Legacy payloads have no version identity and are valid only
            # before a versioned Review view is selected.  Once a child head
            # is active, accepting one would make a late parent response
            # silently remove the newly committed mask overlay.
            if data_version_id != self._review_display_version_id:
                self._log_mapping_frame_rejection(
                    "version_mismatch",
                    data,
                    current_recording_id=current_recording_id,
                    data_recording_id=data_recording_id,
                    current_source_id=current_source_id,
                    data_source_id=data_source_id,
                    current_frame_index=(
                        current_frame.frame_index if current_frame is not None else None
                    ),
                    data_frame_index=data_frame_index,
                    current_version_id=self._review_display_version_id,
                    data_version_id=data_version_id,
                )
                return
        # A frame read can legitimately complete before its source/version
        # context is ready.  The compatibility loader represents that state
        # with an empty DTO (no mapping run, masks, states, annotations, or
        # summaries).  It is not a persisted UNAVAILABLE result and must not
        # replace a valid response that is about to arrive from the selected
        # version.  Keep the semantic cache untouched so a sparse frame read
        # cannot make a fixation label flicker.
        if (
            not str(getattr(data, "mapping_run_id", "") or "").strip()
            and not tuple(getattr(data, "masks", ()) or ())
            and not tuple(getattr(data, "frame_states", ()) or ())
            and not tuple(getattr(data, "annotations", ()) or ())
            and not tuple(getattr(data, "aoi_summaries", ()) or ())
            and getattr(data, "run_statistics", None) is None
        ):
            self._review_mapping_frame_data = data
            return
        self._review_mapping_frame_data = data
        masks = tuple(getattr(data, "masks", ()) or ())
        frame_states = tuple(getattr(data, "frame_states", ()) or ())
        annotations = tuple(getattr(data, "annotations", ()) or ())
        summaries = tuple(getattr(data, "aoi_summaries", ()) or ())
        masks = self._masks_with_aoi_names(masks, summaries)
        self.review_operation_panel.set_mapping_run_id(
            str(getattr(data, "mapping_run_id", "") or "").strip() or None
        )
        self.review_operation_panel.set_mapping_run_statistics(
            getattr(data, "run_statistics", None)
        )
        self.page6_frame_canvas.set_mapping_masks(self._pending_overlay_masks(
            self._masks_for_fixation(data_frame_index, masks, annotations),
            data_frame_index,
        ))
        self.page6_frame_canvas.set_mapping_frame_states(frame_states)
        # Semantic/AOI evidence remains in the provenance cache while Review
        # paints a distinct result callout at the fixation's source position.
        review_annotations = self._semantic_annotations_for_frame(
            data_frame_index,
            annotations,
        )
        review_annotations = self._annotations_with_aoi_names(
            review_annotations, summaries
        )
        self.page6_frame_canvas.set_mapping_annotations(review_annotations)
        self.review_operation_panel.set_mapping_summaries(summaries)
        self._apply_page6_video_overlays()

    def _log_mapping_frame_rejection(
        self,
        reason: str,
        data: object,
        *,
        current_recording_id: str | None = None,
        data_recording_id: str | None = None,
        current_source_id: str | None = None,
        data_source_id: str | None = None,
        current_frame_index: int | None = None,
        data_frame_index: object | None = None,
        current_version_id: str | None = None,
        data_version_id: str | None = None,
    ) -> None:
        """Record why a late frame DTO was rejected by Review isolation."""
        log_event(
            "aoi.review_mapping_frame_rejected",
            "Review mapping frame DTO rejected by source/frame/version guard",
            level="WARNING",
            reason=reason,
            recording_id=current_recording_id,
            data_recording_id=data_recording_id,
            analysis_source_id=current_source_id,
            data_source_id=data_source_id,
            current_frame_index=current_frame_index,
            data_frame_index=data_frame_index,
            current_version_id=current_version_id,
            data_version_id=data_version_id,
            mapping_run_id=getattr(data, "mapping_run_id", None),
        )

    @staticmethod
    def _pending_draft_ranges(draft: object) -> tuple[tuple[int, int], ...]:
        """Read ranges from either the application DTO or domain draft."""
        ranges = getattr(draft, "ranges", None)
        if ranges is None:
            selection = getattr(draft, "selection", None)
            ranges = getattr(selection, "ranges", ()) if selection is not None else ()
        normalized: list[tuple[int, int]] = []
        for raw_range in tuple(ranges or ()):
            try:
                start, end = int(raw_range[0]), int(raw_range[1])
            except (IndexError, TypeError, ValueError):
                continue
            if start >= 0 and end >= start:
                normalized.append((start, end))
        return tuple(normalized)

    def _pending_aoi_ids_for_frame(self, frame_index: object) -> set[str]:
        """Return AOI IDs whose queued edit covers the displayed frame."""
        try:
            frame = int(frame_index)
        except (TypeError, ValueError):
            return set()
        pending_ids: set[str] = set()
        for draft in self.review_operation_panel.pending_review_drafts:
            status = str(getattr(draft, "status", "") or "").strip().lower()
            if status not in {
                "draft",
                "pending",
                "running",
                "interrupted",
                "failed",
                "cancelled",
            }:
                continue
            if not any(
                start <= frame <= end
                for start, end in self._pending_draft_ranges(draft)
            ):
                continue
            operation = str(getattr(draft, "operation", "") or "").strip().upper()
            if operation not in FIXATION_REVIEW_OPERATIONS:
                continue
            for field in ("source_aoi_id", "target_aoi_id"):
                aoi_id = str(getattr(draft, field, "") or "").strip()
                if aoi_id:
                    pending_ids.add(aoi_id)
        return pending_ids

    def _pending_overlay_masks(
        self, masks: tuple[object, ...], frame_index: object
    ) -> tuple[object, ...]:
        """Tint queued AOI regions red without mutating the source DTO."""
        pending_ids = self._pending_aoi_ids_for_frame(frame_index)
        if not pending_ids:
            return masks
        tinted: list[object] = []
        for mask in masks:
            aoi_id = str(
                mask.get("aoi_id", "")
                if isinstance(mask, dict)
                else getattr(mask, "aoi_id", "") or ""
            ).strip()
            if aoi_id not in pending_ids:
                tinted.append(mask)
                continue
            if isinstance(mask, dict):
                tinted.append({**mask, "color_hex": "#EF4444", "label": None})
                continue
            try:
                tinted.append(replace(mask, color_hex="#EF4444", label=None))
            except (TypeError, ValueError):
                # The application DTO is a dataclass and follows the path
                # above.  Keep foreign presentation objects renderable if a
                # connector supplies one without dataclass fields.
                tinted.append(mask)
        return tuple(tinted)

    def _refresh_pending_mapping_overlay(self) -> None:
        """Repaint the current frame whenever the pending queue changes."""
        data = self._review_mapping_frame_data
        if data is None:
            return
        masks = tuple(getattr(data, "masks", ()) or ())
        self.page6_frame_canvas.set_mapping_masks(
            self._pending_overlay_masks(masks, getattr(data, "frame_index", None))
        )

    def _clear_review_mapping_data(self) -> None:
        self._review_mapping_frame_data = None
        self._review_semantic_annotations.clear()
        self.page6_frame_canvas.set_mapping_masks(())
        self.page6_frame_canvas.set_mapping_frame_states(())
        self.page6_frame_canvas.set_mapping_annotations(())
        self.review_operation_panel.set_mapping_summaries(())
        self.review_operation_panel.set_mapping_run_statistics(None)

    @staticmethod
    def _annotation_value(annotation: object, field: str, default=None):
        if isinstance(annotation, dict):
            return annotation.get(field, default)
        return getattr(annotation, field, default)

    def _semantic_annotations_for_frame(
        self, frame_index: object, annotations: tuple[object, ...]
    ) -> tuple[object, ...]:
        """Combine this frame's labels with known labels for its fixation.

        Masks remain strictly frame-scoped. Semantic/AOI text is fixation
        scoped, so carrying it through the fixation avoids flicker when the
        decoder coalesces seeks or an async payload omits a repeated row.
        """
        visible: dict[tuple[object, int, int], object] = {}
        for annotation in annotations:
            start = self._annotation_value(annotation, "frame_start")
            end = self._annotation_value(annotation, "frame_end")
            semantic = (
                self._annotation_value(annotation, "observed_label")
                or self._annotation_value(annotation, "semantic_label")
            )
            has_mapping_result = any(
                (value := self._annotation_value(annotation, field)) is not None
                and str(value).strip()
                for field in (
                    "aoi_id",
                    "aoi_name",
                    "aoi_status",
                    "match_status",
                    "match_confidence",
                    "match_reason",
                )
            )
            if start is None or end is None or (not semantic and not has_mapping_result):
                continue
            try:
                key = (
                    self._annotation_value(annotation, "fixation_index"),
                    int(start),
                    int(end),
                )
            except (TypeError, ValueError):
                continue
            self._review_semantic_annotations[key] = annotation
            visible[key] = annotation
        try:
            current = int(frame_index)
        except (TypeError, ValueError):
            return tuple(visible.values())
        for key, annotation in self._review_semantic_annotations.items():
            if key[1] <= current <= key[2]:
                visible.setdefault(key, annotation)
        return tuple(visible.values())

    def _masks_for_fixation(
        self, frame_index: object, masks: tuple[object, ...], annotations: tuple[object, ...]
    ) -> tuple[object, ...]:
        """Return only masks persisted for this exact frame.

        Semantic annotations remain fixation-scoped, but a missing or
        UNAVAILABLE frame row must clear the previous mask rather than hold it
        over the video.
        """
        return tuple(masks)

    def _annotations_with_aoi_names(
        self,
        annotations: tuple[object, ...],
        summaries: tuple[object, ...],
    ) -> tuple[object, ...]:
        """Fill each result card's ``aoi_name`` from the AOI library (then summaries)."""
        summary_names = {
            str(getattr(summary, "aoi_id", "") or "").strip(): str(
                getattr(summary, "aoi_name", "") or ""
            ).strip()
            for summary in summaries
            if str(getattr(summary, "aoi_id", "") or "").strip()
        }
        named: list[object] = []
        for annotation in annotations:
            aoi_id = str(self._annotation_value(annotation, "aoi_id") or "").strip()
            current = str(self._annotation_value(annotation, "aoi_name") or "").strip()
            if not aoi_id:
                named.append(annotation)
                continue
            aoi = self._review_aois_by_id.get(aoi_id)
            library_name = str(getattr(aoi, "name", "") or "").strip()
            summary_name = summary_names.get(aoi_id, "")
            if summary_name == aoi_id:
                summary_name = ""
            name = library_name or summary_name or current
            if not name or name == current:
                named.append(annotation)
                continue
            if isinstance(annotation, dict):
                named.append({**annotation, "aoi_name": name})
                continue
            try:
                named.append(replace(annotation, aoi_name=name))
            except (TypeError, ValueError):
                named.append(annotation)
        return tuple(named)

    def _masks_with_aoi_names(
        self,
        masks: tuple[object, ...],
        summaries: tuple[object, ...],
    ) -> tuple[object, ...]:
        """Attach the stable AOI display name to each persisted mask."""
        summary_names = {
            str(getattr(summary, "aoi_id", "") or "").strip(): str(
                getattr(summary, "aoi_name", "") or ""
            ).strip()
            for summary in summaries
            if str(getattr(summary, "aoi_id", "") or "").strip()
        }
        normalized: list[object] = []
        for mask in masks:
            if isinstance(mask, dict):
                aoi_id = str(mask.get("aoi_id", "") or "").strip()
                current_label = str(mask.get("label", "") or "").strip()
                aoi = self._review_aois_by_id.get(aoi_id)
                name = str(getattr(aoi, "name", "") or "").strip()
                name = name or summary_names.get(aoi_id, "") or current_label or aoi_id
                normalized.append({**mask, "label": name} if name else mask)
                continue
            aoi_id = str(getattr(mask, "aoi_id", "") or "").strip()
            current_label = str(getattr(mask, "label", "") or "").strip()
            aoi = self._review_aois_by_id.get(aoi_id)
            name = str(getattr(aoi, "name", "") or "").strip()
            name = name or summary_names.get(aoi_id, "") or current_label or aoi_id
            if not name or current_label == name:
                normalized.append(mask)
                continue
            try:
                normalized.append(replace(mask, label=name))
            except (TypeError, ValueError):
                normalized.append(mask)
        return tuple(normalized)

    def set_aois(self, aois) -> None:
        """Keep the Page6 library and the Review operation card in lockstep."""
        items = tuple(aois or ())
        super().set_aois(items)
        self._review_aois_by_id = {
            str(getattr(aoi, "aoi_id", "") or "").strip(): aoi
            for aoi in items
            if str(getattr(aoi, "aoi_id", "") or "").strip()
        }
        selected = self.aoi_library.selected_aoi_id
        if selected not in self._review_aois_by_id:
            selected = next(iter(self._review_aois_by_id), None)
        self.aoi_library.set_selected_aoi(selected, emit=False)
        self.review_operation_panel.set_aoi_targets(items)
        self._on_review_aoi_selected(selected or "")

    def _on_page6_aoi_selected(self, aoi_id: str) -> None:
        """AOI selection on the Review page is owned by _on_review_aoi_selected."""
        pass

    def _on_review_aoi_selected(self, aoi_id: str) -> None:
        normalized = str(aoi_id or "").strip()
        context = self._review_fixation_context
        if context is not None and str(getattr(context, "selected_aoi_id", "") or "") != normalized:
            # A frozen object context belongs to the previously selected AOI;
            # never let a library-card switch reuse it for a different target.
            self.set_review_fixation_context(None)
        current = self.review_operation_panel.selected_aoi_id
        if self.review_operation_panel.sam_editing and normalized != current:
            # Changing the library card while SAM2 is armed would detach the
            # in-progress candidate from its frozen AOI.  Keep the selection
            # stable until the operator explicitly cancels or saves it.
            self.aoi_library.set_selected_aoi(current, emit=False)
            self.review_operation_panel.set_revision_status(
                "SAM2 重选中",
                "当前正在编辑此 AOI 的 reference，请先保存或取消 SAM2 重选。",
            )
            return
        if normalized:
            self.aoi_library.set_selected_aoi(normalized, emit=False)
        else:
            self.aoi_library.set_selected_aoi(None, emit=False)
        aoi = self._review_aois_by_id.get(normalized)
        self.review_operation_panel.set_aoi(aoi)
        # The selected AOI is shown once in the workspace's "当前 AOI"
        # section; routine selection feedback is not painted.
        data = self._review_mapping_frame_data
        self.review_operation_panel.set_mapping_summaries(
            tuple(getattr(data, "aoi_summaries", ()) or ()) if data is not None else ()
        )
        self._review_context_request_key = None
        self._request_review_context_if_ready()

    def _add_review_frame_selector(self) -> None:
        """Instantiate the reusable frame-range selector without adding to video card layout."""
        video_card = self.page6_frame_canvas.parentWidget()
        if video_card is None:
            return

        selector = _ReviewFixationFilmstripCanvas(video_card)
        selector.setObjectName("aoiReviewFrameSelector")
        selector.setProperty("reviewFrameSelector", True)
        selector.setAccessibleName("AOI frame range selector")
        selector.setToolTip("拖动起始帧和结束帧，选择 AOI 重新匹配范围")
        selector.set_frame_bounds(0, 1200)
        selector.set_selected_range(120, 1100)
        selector.range_changed.connect(self._on_review_frame_range_changed)
        selector.frame_selected.connect(self._on_review_frame_selected)
        selector.fixation_selection_changed.connect(
            self._on_review_fixation_selection_changed
        )
        selector.hide()

        self.review_frame_selector = selector
        self.frame_selector = selector
        self.page6_frame_selector = selector

    def _on_review_frame_range_changed(self, start: int, end: int) -> None:
        self.review_operation_panel.range_slider.setValues(start, end)
        self.frame_range_changed.emit(start, end)

    def _on_review_operation_range_changed(self, start: int, end: int) -> None:
        if self.review_frame_selector.selected_range() != (start, end):
            self.review_frame_selector.set_selected_range(start, end)

    def _on_review_frame_selected(self, frame_idx: int) -> None:
        self._on_page6_timeline_seek(frame_idx)
        self.frame_selected.emit(frame_idx)

    def selected_frame_range(self) -> tuple[int, int]:
        return self.review_frame_selector.selected_range()

    def selected_frame_ranges(self) -> tuple[tuple[int, int], ...]:
        """Return the normalized, possibly non-contiguous Review selection."""
        return self.review_frame_selector.selected_frame_ranges()

    def selected_fixation_ids(self) -> tuple[str, ...]:
        return self.review_frame_selector.selected_fixation_ids()

    def set_review_fixations(self, fixations) -> None:
        self._review_fixation_snapshot_generation += 1
        self._review_mapping_prefetch_key = None
        self._review_fixations = tuple(fixations or ())
        self._review_fixations_recording_id = (
            self._review_fixation_load_recording_id
            or str(self._page6_current_recording_id or "").strip()
            or None
        )
        self._review_timeline_recording_id = (
            self._review_fixations_recording_id
            or self._review_timeline_recording_id
        )
        self._review_context_timeline_fallback = False
        self.page6_timeline.set_fixations(self._review_fixations)
        self.review_frame_selector.set_fixations(self._review_fixations)
        if not self._review_fixations:
            self._seed_review_timeline_from_context(self._review_fixation_context)
        context = self._review_fixation_context
        active_id = str(
            self._review_current_fixation_id
            or (
                self.review_frame_selector.selected_fixation_ids()[0]
                if self.review_frame_selector.selected_fixation_ids()
                else ""
            )
            or getattr(context, "fixation_id", "")
            or ""
        ).strip()
        if active_id:
            self.review_frame_selector.set_selected_fixation_ids((active_id,), anchor_id=active_id)
            matching_fix = next(
                (
                    f
                    for f in self._review_fixations
                    if str(getattr(f, "fixation_id", "") or "").strip() == active_id
                ),
                None,
            )
            if matching_fix is not None:
                span = self.page6_timeline._fixation_span(matching_fix)
                frame = span[0] if span else getattr(matching_fix, "start_frame", None)
                self.review_operation_panel.set_current_fixation(matching_fix, frame)
                self._review_current_fixation_id = active_id
            else:
                self._sync_review_current_fixation(self.review_frame_index)
        else:
            self._sync_review_current_fixation(self.review_frame_index)
        self._maybe_seek_initial_review_fixation(self.review_frame_index)
        self._request_review_thumbnail_frames()
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.OtherFocusReason)

    def flush_deferred_projection(self) -> None:
        if getattr(self, "_pending_review_events_dirty", False):
            self._flush_deferred_review_events()
        else:
            super().flush_deferred_projection()

    def set_events(self, events) -> None:
        """Keep the Review event lane across late Page6 source callbacks."""
        # A raw Event Detection callback can finish after Review has already
        # selected a synced external source.  Those scene-time rows are valid
        # source data, but they are not coordinates in the active external
        # video and must never repaint its lane from frame zero.  The mapped
        # external rows arrive through ``set_analysis_source_overlay`` below.
        if self._review_external_source_expected():
            return
        self._review_timeline_events = tuple(events or ())
        self._review_timeline_recording_id = (
            self._review_fixation_load_recording_id
            or str(self._page6_current_recording_id or "").strip()
            or self._review_timeline_recording_id
        )
        if getattr(self, "_deferred_projection_enabled", False) and not self.isVisible():
            self._pending_review_events_dirty = True
            return
        self._flush_deferred_review_events()

    def _flush_deferred_review_events(self) -> None:
        self._pending_review_events_dirty = False
        super().set_events(self._review_timeline_events, defer=False)
        if (
            self._analysis_overlay_source_id == "original_scene"
            and self._review_timeline_events
        ):
            # The super call just delivered this exact tuple to the canvas
            # with the same range; replaying the full timeline content here
            # would re-normalize every event a second time.  Only the cached
            # fixation lane still needs to be reapplied.
            if self._review_fixations:
                self.page6_timeline.set_fixations(self._review_fixations)
        else:
            self._restore_review_timeline_content()

    @staticmethod
    def _is_external_source_id(source_id: object) -> bool:
        return str(source_id or "").strip().startswith("sync:")

    def _review_external_source_expected(self) -> bool:
        """Return whether the active/pending Review route is source-pinned."""
        current_source = getattr(self, "_page6_source", None)
        current_id = str(
            getattr(current_source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        current_kind = str(
            getattr(current_source, "analysis_source_kind", "original_scene")
            or "original_scene"
        ).strip()
        if self._is_external_source_id(current_id) or current_kind == "synced_external":
            return True
        target_recording_id = (
            self._review_fixation_load_recording_id
            or self._page6_current_recording_id
            or self._review_timeline_recording_id
        )
        expected_source_id = self.analysis_source_id_for_recording(target_recording_id)
        return self._is_external_source_id(expected_source_id)

    def set_analysis_source_overlay(
        self,
        source_id: str | None,
        gaze_samples=None,
        events=None,
    ) -> None:
        """Cache source-pinned event DTOs for late timeline/source callbacks."""
        normalized_source_id = str(source_id or "original_scene").strip()
        current_source = getattr(self, "_page6_source", None)
        current_source_id = str(
            getattr(current_source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip()
        if events is not None and current_source is not None and (
            current_source_id == normalized_source_id
        ):
            self._review_timeline_events = tuple(events)
            self._review_timeline_recording_id = (
                self._review_fixation_load_recording_id
                or str(self._page6_current_recording_id or "").strip()
                or self._review_timeline_recording_id
            )
        super().set_analysis_source_overlay(source_id, gaze_samples, events)
        if events is not None and current_source is not None and (
            current_source_id == normalized_source_id
        ):
            self._restore_review_timeline_content()

    def set_review_thumbnail_frames(self, frames) -> None:
        """Apply decoded thumbnail DTOs on the Qt thread."""
        self.review_frame_selector.set_thumbnail_frames(frames)

    def _request_review_thumbnail_frames(self) -> None:
        selector = getattr(self, "review_frame_selector", None)
        if selector is None or selector.isHidden():
            return
        frame_indices = tuple(
            dict.fromkeys(selector._thumbnail_frame_index(index) for index in range(8))
        )
        if frame_indices:
            self.thumbnail_frames_requested.emit(frame_indices)

    def _on_review_fixation_selection_changed(self, payload) -> None:
        _fixation_ids, ranges = payload if isinstance(payload, tuple) and len(payload) == 2 else ((), ())
        if not ranges:
            return
        min_frame = min(start for start, _end in ranges)
        max_frame = max(end for _start, end in ranges)
        self.review_operation_panel.range_slider.setValues(
            min_frame,
            max_frame,
        )
        self.frame_range_changed.emit(
            min_frame,
            max_frame,
        )
        # Selecting a fixation is an explicit user action.  Refresh the
        # operation workspace once even when the transport is currently
        # playing; ordinary decoder ticks remain frozen.
        # During initial context/range binding there may be no decoded frame
        # yet.  Do not clear a fixation that the operation panel is currently
        # binding in response to its own range signal; a real user selection
        # has a concrete playhead and is refreshed below.
        current_frame = self.review_frame_index
        if current_frame is not None:
            sync_frame = (
                current_frame
                if min_frame <= current_frame <= max_frame
                else min_frame
            )
            self._sync_review_current_fixation(sync_frame, force=True)
        self._request_review_context_if_ready(force=True)

    def set_recordings(self, recordings) -> None:
        """Render the shared list and keep Review eligibility source-aware."""
        super().set_recordings(recordings)
        self._apply_review_recording_availability()
        self._ensure_review_recording_selection()

    def set_mapping_runs_by_recording(self, mapping_runs) -> None:
        """Show only recordings with a completed AOI mapping run."""
        self._review_mapping_status_loaded = True
        super().set_mapping_runs_by_recording(mapping_runs)
        self.recording_browser.set_mapping_status_loaded(True)
        self._apply_review_recording_availability()
        self._ensure_review_recording_selection()
        active = str(self._page6_current_recording_id or "").strip()
        if active:
            runs = self.mapping_runs_for_recording(active)
            self.review_operation_panel.set_mapping_run_id(runs[-1] if runs else None)

    def set_mapping_runs(self, recording_id: str, run_ids) -> None:
        """Refresh one Review row after a newly completed mapping run."""
        self._review_mapping_status_loaded = True
        super().set_mapping_runs(recording_id, run_ids)
        self.recording_browser.set_mapping_status_loaded(True)
        self._apply_review_recording_availability()
        self._ensure_review_recording_selection()
        if str(recording_id or "").strip() == str(self._page6_current_recording_id or ""):
            runs = self.mapping_runs_for_recording(recording_id)
            self.review_operation_panel.set_mapping_run_id(runs[-1] if runs else None)

    def set_mapping_availability_state(self, state) -> None:
        """Keep Review's row gate aligned with the registry lifecycle."""
        try:
            normalized = (
                state
                if isinstance(state, MappingAvailabilityState)
                else MappingAvailabilityState(str(state).strip().upper())
            )
        except ValueError:
            normalized = MappingAvailabilityState.ERROR
        # Preserve a known-good registry while a refresh is in flight.  A
        # first load with no registry remains unavailable until the read has a
        # definitive READY/NO_MAPPING/ERROR result.
        if normalized is MappingAvailabilityState.LOADING:
            if not any(self._mapping_runs_by_recording.values()):
                self._review_mapping_status_loaded = False
        else:
            self._review_mapping_status_loaded = True
        super().set_mapping_availability_state(normalized)

    def set_current_recording(self, recording_id: str | None) -> None:
        """Ignore stale video callbacks for recordings unavailable to Review."""
        normalized = str(recording_id or "").strip()
        if (
            normalized
            and self._review_mapping_status_loaded
            and not self.review_recording_available(normalized)
        ):
            self._clear_review_recording_selection()
            return
        if normalized != str(self._page6_current_recording_id or ""):
            self._clear_review_timeline_events()
            self._review_timeline_recording_id = normalized or None
            preserve_loaded_review_index = (
                normalized == self._review_fixations_recording_id
            )
            self._clear_review_mapping_data()
            self.set_review_display_version(None)
            self.set_review_version_history(None)
            self.set_review_fixation_context(None)
            if not preserve_loaded_review_index:
                self._review_fixation_load_recording_id = None
                self._clear_review_fixation_index()
            self.review_operation_panel.set_current_fixation(None)
            self.set_pending_review_drafts(())
            self.clear_review_reference()
            self.set_candidate(None)
        super().set_current_recording(recording_id)
        runs = self.mapping_runs_for_recording(normalized)
        self.review_operation_panel.set_mapping_run_id(runs[-1] if runs else None)
        self._apply_review_recording_availability()

    def _set_page6_recording_selection(self, recording_id: str) -> None:
        """Keep stale source callbacks from selecting an unavailable row."""
        if (
            self._review_mapping_status_loaded
            and not self.review_recording_available(recording_id)
        ):
            self._clear_review_recording_selection()
            return
        preserve_loaded_review_index = False
        if str(recording_id) != str(self._page6_current_recording_id or ""):
            target_recording_id = str(recording_id or "").strip() or None
            if target_recording_id != self._review_timeline_recording_id:
                self._clear_review_timeline_events()
            self._review_timeline_recording_id = target_recording_id
            preserve_loaded_review_index = (
                str(recording_id or "").strip() == self._review_fixations_recording_id
            )
            self._clear_review_mapping_data()
            self.set_review_display_version(None)
            self.set_review_version_history(None)
            self.set_review_fixation_context(None)
            if not preserve_loaded_review_index:
                self._review_fixation_load_recording_id = None
                self._clear_review_fixation_index()
            self.review_operation_panel.set_current_fixation(None)
            self.set_pending_review_drafts(())
            self.clear_review_reference()
            self.set_candidate(None)
        super()._set_page6_recording_selection(recording_id)
        self._restore_review_timeline_content()
        if preserve_loaded_review_index and self._review_fixations:
            # The shared timeline resets its per-recording cache when the
            # source callback changes the recording id.  Re-apply the Review
            # index that arrived first; it is already scoped to this target.
            self.page6_timeline.set_fixations(self._review_fixations)
            self.review_frame_selector.set_fixations(self._review_fixations)

    def review_recording_available(self, recording_id: str | None) -> bool:
        """Return whether *recording_id* has a completed mapping in Review."""
        normalized = str(recording_id or "").strip()
        return bool(
            self._review_mapping_status_loaded
            and normalized
            and self.mapping_runs_for_recording(normalized)
            and self.mapping_availability_state
            in {
                MappingAvailabilityState.LOADING,
                MappingAvailabilityState.READY,
            }
        )

    def _on_page6_recording_row_changed(self, row: int) -> None:
        """Prevent disabled Review rows from emitting controller requests."""
        if row >= 0 and not self._review_row_available(row):
            previous = self._page6_current_recording_id
            if previous and self.review_recording_available(previous):
                self._set_page6_recording_selection(previous)
            else:
                self._clear_review_recording_selection()
            return
        super()._on_page6_recording_row_changed(row)

    def _on_page6_recording_combo_changed(self, index: int) -> None:
        """Keep the hidden compatibility selector behind the same guard."""
        if index >= 0:
            recording_id = self.page6_recording_combo.itemData(index)
            if not self.review_recording_available(recording_id):
                previous = self._page6_current_recording_id
                if previous and self.review_recording_available(previous):
                    self._set_page6_recording_selection(previous)
                else:
                    self._clear_review_recording_selection()
                return
        super()._on_page6_recording_combo_changed(index)

    def _review_row_available(self, row: int) -> bool:
        if row < 0 or row >= self.page6_recording_list.count():
            return False
        item = self.page6_recording_list.item(row)
        return self.review_recording_available(
            str(item.data(Qt.ItemDataRole.UserRole) or "")
        )

    def _clear_review_recording_selection(self) -> None:
        """Clear a stale/non-review selection without firing a load request."""
        self._clear_review_mapping_data()
        self._clear_review_timeline_events()
        self.set_review_fixation_context(None)
        self._review_fixation_load_recording_id = None
        self._clear_review_fixation_index()
        self.review_operation_panel.set_current_fixation(None)
        self.set_pending_review_drafts(())
        self.clear_review_reference()
        self.set_candidate(None)
        self.page6_recording_list.blockSignals(True)
        self.page6_recording_list.clearSelection()
        self.page6_recording_list.setCurrentRow(-1)
        self.page6_recording_list.blockSignals(False)
        self.page6_recording_combo.blockSignals(True)
        self.page6_recording_combo.setCurrentIndex(-1)
        self.page6_recording_combo.blockSignals(False)
        self._page6_current_recording_id = None
        self.review_operation_panel.set_mapping_run_id(None)
        self.library.set_current_recording(None)
        self._legacy_library.set_current_recording(None)
        self.page6_timeline.set_current_recording(None)
        self._sync_page6_recording_rows()

    def _apply_review_recording_availability(self) -> None:
        """Refresh row metadata after the persisted Review snapshot arrives."""
        if not getattr(self, "_review_mapping_status_loaded", False):
            return
        current_item = self.page6_recording_list.currentItem()
        current_id = (
            str(current_item.data(Qt.ItemDataRole.UserRole) or "")
            if current_item is not None
            else ""
        )
        current_available = self.review_recording_available(current_id)

        self.page6_recording_list.blockSignals(True)
        for index in range(self.page6_recording_list.count()):
            item = self.page6_recording_list.item(index)
            recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            available = self.review_recording_available(recording_id)
            flags = item.flags()
            if available:
                flags |= Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            else:
                flags &= ~(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            item.setFlags(flags)
            item.setData(Qt.ItemDataRole.UserRole + 1, available)
            item.setToolTip(
                "可进入 Mapping 审核"
                if available
                else "该 recording 尚未在 AOI Define 中完成 mapping，暂不可审核"
            )

            row_widget = self.page6_recording_list.itemWidget(item)
            if row_widget is None:
                continue
            row_widget.setEnabled(available)
            row_widget.setProperty("reviewAvailable", available)
            row_widget.setProperty("mappingAvailable", available)
            row_widget.setToolTip(item.toolTip())
            # Golden rows elide their text from _raw_meta on every resize, so the
            # unmapped subtitle has to be set on the row, not only on the label.
            golden_elide = getattr(row_widget, "_apply_golden_label_elision", None)
            card = getattr(row_widget, "card", None)
            if card is not None and card is not row_widget:
                card.setProperty("reviewAvailable", available)
                card.setProperty("mappingAvailable", available)
                card.style().unpolish(card)
                card.style().polish(card)
            if not available and golden_elide is not None:
                row_widget._raw_meta = "Mapping: 未完成"
                golden_elide()
            for label in row_widget.findChildren(QLabel):
                label.setEnabled(available)
                label.setProperty("reviewAvailable", available)
                label.setProperty("mappingAvailable", available)
                if (
                    golden_elide is None
                    and label.objectName() in ("aoiPage6RecordingMeta", "eventPage5RecordingMeta")
                    and not available
                ):
                    label.setText("Mapping: 未完成")
                label.style().unpolish(label)
                label.style().polish(label)
                label.update()
            row_widget.style().unpolish(row_widget)
            row_widget.style().polish(row_widget)
            row_widget.update()

        if current_id and not current_available:
            self._clear_review_mapping_data()
            self.page6_recording_list.clearSelection()
            self.page6_recording_list.setCurrentRow(-1)
            self._page6_current_recording_id = None
            self.library.set_current_recording(None)
            self._legacy_library.set_current_recording(None)
            self.page6_timeline.set_current_recording(None)
        self.page6_recording_list.blockSignals(False)
        self._sync_page6_recording_rows()

    def _ensure_review_recording_selection(self) -> None:
        """Select the first visible mapped row when the old row was filtered out."""
        if not getattr(self, "_review_mapping_status_loaded", False):
            return
        current = str(self._page6_current_recording_id or "").strip()
        if current and self.review_recording_available(current):
            return
        if current:
            self._clear_review_recording_selection()
        for index in range(self.page6_recording_list.count()):
            item = self.page6_recording_list.item(index)
            recording_id = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
            if recording_id and self.review_recording_available(recording_id):
                # Bypass the Review guard only after the row has been filtered
                # and validated; this keeps selection restoration local and
                # avoids emitting a controller request during a list refresh.
                AOIPage._set_page6_recording_selection(self, recording_id)
                return

    def set_source(self, source) -> None:
        previous_source = getattr(self, "_page6_source", None)
        previous_source_id = str(
            getattr(previous_source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip() or "original_scene"
        next_source_id = str(
            getattr(source, "analysis_source_id", "original_scene")
            or "original_scene"
        ).strip() or "original_scene"
        source_changed = previous_source is not None and previous_source_id != next_source_id
        if source_changed:
            # A source switch is a new Review pixel space.  Clear every
            # source-scoped overlay/reference/fixation cache before the base
            # setter replays any pending DTO for the new source.  Clearing
            # after ``super().set_source`` used to erase that replayed event
            # tuple and leave the new external timeline empty.
            self._clear_review_mapping_data()
            self._clear_review_timeline_events()
            self._clear_review_fixation_index()
            self._review_fixation_load_recording_id = None
            self.set_review_display_version(None)
            self.set_review_version_history(None)
            self.set_review_fixation_context(None)
            self.set_pending_review_drafts(())
            self.clear_review_reference()
            self.set_candidate(None)
            self.review_operation_panel.set_current_fixation(None)
            self.review_operation_panel.set_mapping_run_id(None)
            self._review_initial_seek_pending = True
            self._review_initial_seek_waiting_for_frame = True
            self._review_initial_seek_scope = None
        super().set_source(source)
        # The source callback also synchronizes the shared Page6 recording
        # selector.  That selector can reset the Review canvas after events
        # or fixations already arrived, so repaint the cached DTOs here.
        self._restore_review_timeline_content()
        total_frames = int(getattr(source, "total_frames", 0) or 0)
        maximum = max(1, total_frames - 1) if total_frames > 0 else 1200
        self.review_operation_panel.set_frame_bounds(0, maximum)
        self.review_frame_selector.set_frame_bounds(0, maximum)
        self.review_frame_selector.clear_thumbnail_frames()
        if hasattr(self, "timeline_zoom_slider"):
            self._apply_review_timeline_zoom(self.timeline_zoom_slider.value())
        self._request_review_thumbnail_frames()
        # Version history may have completed before the source descriptor.
        # Replay only after AOIPage has published the matching source ID so
        # Bootstrap can deterministically continue with fixation/frame reads.
        self._replay_pending_review_version_history()

    def _queue_review_inspector_layout_refresh(self) -> None:
        """Defer content relayout until the current inspector layout pass ends."""
        if self._review_inspector_refresh_pending:
            return
        self._review_inspector_refresh_pending = True
        try:
            QTimer.singleShot(0, self._schedule_review_inspector_layout_refresh)
        except RuntimeError:
            self._review_inspector_refresh_pending = False

    def _schedule_review_inspector_layout_refresh(self) -> None:
        """Refresh the scrollable inspector without changing shared geometry."""
        self._review_inspector_refresh_pending = False
        try:
            scroll = self.page6_inspector_scroll
            if self.library.layout() is not None:
                viewport = scroll.viewport()
                available_width = min(
                    max(1, viewport.width()),
                    max(1, self.library.width()),
                )
                required_height = self._review_library_required_height(
                    self.library,
                    available_width,
                )
                # A newly required outer scrollbar takes width from the child.
                # Re-measure at that real future width before publishing the
                # minimum so wrapped labels and operation controls can grow.
                if (
                    required_height > viewport.height()
                    and scroll.verticalScrollBar().maximum() <= 0
                ):
                    scrollbar_width = max(
                        1,
                        scroll.verticalScrollBar().sizeHint().width(),
                    )
                    required_height = self._review_library_required_height(
                        self.library,
                        max(1, available_width - scrollbar_width),
                    )
                library_height = max(0, int(required_height))
                if self.library.minimumHeight() != library_height:
                    self.library.setMinimumHeight(library_height)

            layout = self.library.layout()
            if layout is not None:
                layout.invalidate()
                layout.activate()
            self.library.updateGeometry()
            self.page6_inspector_scroll.updateGeometry()
            # The base implementation only reapplies the shared Golden
            # viewport metrics; it never grows the workspace for this panel.
            self._schedule_page6_viewport_metrics()
        except RuntimeError:
            # Layout requests may be queued while the page is being torn down.
            return

    @classmethod
    def _review_library_required_height(cls, library: QWidget, width: int) -> int:
        """Measure the scroll child and every visible Review row at its width."""
        layout = library.layout()
        if layout is None:
            return cls._review_inspector_widget_height(library, width) + 8
        return cls._review_inspector_layout_height(layout, width) + 8

    @classmethod
    def _review_inspector_widget_height(cls, widget: QWidget, width: int) -> int:
        measured = 0
        if widget.hasHeightForWidth():
            measured = int(widget.heightForWidth(max(1, width)))
        child_layout = widget.layout()
        if child_layout is not None:
            measured = max(
                measured,
                cls._review_inspector_layout_height(child_layout, width),
            )

        # The library's AOI-card list has its own scroll area: include the
        # area's viewport floor, never the full card collection height.
        if isinstance(widget, QScrollArea):
            measured = max(
                int(widget.minimumHeight()),
                int(widget.minimumSizeHint().height()),
            )
        return max(
            int(widget.minimumHeight()),
            int(widget.minimumSizeHint().height()),
            int(widget.sizeHint().height()),
            measured,
        )

    @classmethod
    def _review_inspector_layout_height(cls, layout, width: int) -> int:
        if layout.hasHeightForWidth():
            measured = int(layout.heightForWidth(max(1, width)))
            if measured > 0:
                return max(measured, int(layout.minimumSize().height()))

        margins = layout.contentsMargins()
        content_width = max(1, int(width) - margins.left() - margins.right())
        heights: list[int] = []
        visible_count = 0
        horizontal = isinstance(layout, QBoxLayout) and layout.direction() in {
            QBoxLayout.Direction.LeftToRight,
            QBoxLayout.Direction.RightToLeft,
        }
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item is None or item.isEmpty():
                continue
            widget = item.widget()
            child_layout = item.layout()
            if widget is not None and widget.isHidden():
                continue
            visible_count += 1
            if widget is not None:
                natural = cls._review_inspector_widget_height(widget, content_width)
            elif child_layout is not None:
                natural = cls._review_inspector_layout_height(
                    child_layout,
                    content_width,
                )
            else:
                natural = int(item.sizeHint().height())
            heights.append(max(0, natural))

        spacing = max(0, int(layout.spacing()))
        if horizontal:
            rows_height = max(heights, default=0)
        else:
            rows_height = sum(heights) + max(0, visible_count - 1) * spacing
        return max(
            int(layout.minimumSize().height()),
            rows_height + margins.top() + margins.bottom(),
        )

    def _add_review_timeline_zoom_control(self) -> None:
        """Add Review zoom to the shared 34 px Page6 timeline toolbar."""
        toolbar = getattr(self, "page6_timeline_toolbar", None)
        toolbar_layout = toolbar.layout() if toolbar is not None else None
        if toolbar is None or toolbar_layout is None:
            return
        self.review_timeline_toolbar = toolbar

        zoom = QSlider(Qt.Orientation.Horizontal, self.page6_timeline_card)
        zoom.setObjectName("aoiReviewTimelineZoomSlider")
        zoom.setRange(0, 100)
        zoom.setValue(50)
        zoom.setFixedWidth(68)
        zoom.setAccessibleName("时间轴缩放")
        # Match Epoch's toolbar order: the zoom control sits between the
        # expanding gap and the current/total/visible readouts. Keeping the
        # three labels together prevents Review's slider from splitting and
        # clipping the right-aligned time readout at narrow widths.
        toolbar_layout.insertWidget(max(0, toolbar_layout.count() - 3), zoom)
        self.timeline_zoom_slider = zoom

        zoom.valueChanged.connect(self._apply_review_timeline_zoom)
        # Keep the slider's position and the timeline model in agreement from
        # the first render; 60 maps to Page6's existing six-second viewport.
        zoom.setValue(60)


    def _sync_review_timeline_zoom_slider(self) -> None:
        """Reflect the model viewport after button zoom or full-range fit."""
        slider = getattr(self, "timeline_zoom_slider", None)
        timeline = getattr(self, "page6_timeline", None)
        if slider is None or timeline is None:
            return
        viewport_us = max(1, int(timeline._viewport_us))
        value = round((12_000_000 - viewport_us) * 100 / 10_000_000)
        blocked = slider.blockSignals(True)
        slider.setValue(max(slider.minimum(), min(slider.maximum(), value)))
        slider.blockSignals(blocked)
        if viewport_us > 12_000_000:
            slider.setToolTip(
                "时间轴缩放；当前已适配完整范围（超过滑块的 12 秒范围）"
            )
        else:
            slider.setToolTip("时间轴缩放；滑块范围为 2–12 秒")

    def _zoom_page6_timeline(self, factor: float) -> None:
        """Use Golden's 1.5× buttons and keep the Review slider in sync."""
        timeline = getattr(self, "page6_timeline", None)
        if timeline is None or not timeline.zoom_viewport(float(factor)):
            return
        self._follow_page6_timeline_playhead()
        self._sync_page6_timeline_visible_window()
        self._sync_review_timeline_zoom_slider()

    def _fit_page6_timeline(self) -> None:
        """Fit the complete range, then reflect the nearest slider endpoint."""
        super()._fit_page6_timeline()
        self._sync_review_timeline_zoom_slider()

    def _apply_review_timeline_zoom(self, value: int) -> None:
        """Apply the Review slider to Page6's actual visible-time model."""
        timeline = getattr(self, "page6_timeline", None)
        if timeline is None:
            return
        viewport_us = max(
            1_000_000,
            12_000_000 - int((int(value) / 100.0) * 10_000_000),
        )
        timeline.DEFAULT_VIEWPORT_US = viewport_us
        # A fresh canvas starts with a one-microsecond placeholder range. Keep
        # the requested preference until a real source range arrives; applying
        # it to that placeholder would clamp the model to 1 us permanently.
        if max(1, int(timeline._end_us) - int(timeline._start_us)) <= 1:
            return
        timeline.set_viewport_us(viewport_us)
        self._follow_page6_timeline_playhead()
        self._sync_page6_timeline_visible_window()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.flush_deferred_projection()
        app = QApplication.instance()
        if app is not None and not self._shortcut_filter_installed:
            app.installEventFilter(self)
            self._shortcut_filter_installed = True
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.OtherFocusReason)
        if hasattr(self, "review_operation_panel"):
            self._queue_review_inspector_layout_refresh()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_review_timeline_toolbar_spacing()
        QTimer.singleShot(0, self._sync_review_timeline_toolbar_spacing)
        if hasattr(self, "review_operation_panel"):
            self._queue_review_inspector_layout_refresh()

    def _sync_review_timeline_toolbar_spacing(self) -> None:
        toolbar = getattr(self, "review_timeline_toolbar", None)
        toolbar_layout = toolbar.layout() if toolbar is not None else None
        if toolbar_layout is not None:
            toolbar_layout.setSpacing(4 if toolbar.width() <= 760 else 8)

    def closeEvent(self, event) -> None:  # noqa: N802
        if getattr(self, "_shortcut_filter_installed", False):
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._shortcut_filter_installed = False
        super().closeEvent(event)

    # -- Review keyboard navigation & shortcuts ---------------------------
    def _is_text_editing(self, widget: QObject | None = None) -> bool:
        """Check if user is currently interacting with an editable text widget or popup."""
        app = QApplication.instance()
        if app is not None and app.activePopupWidget() is not None:
            return True
        focused = widget or (app.focusWidget() if app is not None else self.focusWidget())
        if focused is None:
            return False
        if isinstance(focused, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return True
        if isinstance(focused, QComboBox):
            if focused.isEditable():
                return True
            view = focused.view()
            if view is not None and view.isVisible():
                return True
        return False

    def _restore_review_timeline_focus(self) -> None:
        timeline = getattr(self, "page6_timeline", None)
        if (
            timeline is None
            or not self.isVisible()
        ):
            self._review_timeline_focus_restore_pending = False
            return
        if not timeline.isEnabled():
            return
        app = QApplication.instance()
        active_modal = app.activeModalWidget() if app is not None else None
        active_window = app.activeWindow() if app is not None else None
        if active_modal is not None or (
            active_window is not None and active_window.window() is not self.window()
        ):
            self._review_timeline_focus_restore_pending = False
            return
        if self._is_text_editing():
            self._review_timeline_focus_restore_pending = False
            return
        timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._review_timeline_focus_restore_pending = False

    def _review_available_aoi_ids(self) -> list[str]:
        """Return the ordered list of valid AOI IDs from the library."""
        library_aois = tuple(getattr(self.aoi_library, "_aois", ()) or ())
        ids = [
            str(getattr(aoi, "aoi_id", "") or "").strip()
            for aoi in library_aois
            if str(getattr(aoi, "aoi_id", "") or "").strip()
        ]
        if ids:
            return ids
        return [k for k in self._review_aois_by_id.keys() if k]

    def _ensure_aoi_card_visible(self, aoi_id: str) -> None:
        """Scroll the AOI Library view so the selected card is visible."""
        scroll = self.aoi_library.findChild(QScrollArea)
        if scroll is not None:
            for card in self.aoi_library.findChildren(QFrame, "aoiPage6LibraryCard"):
                if getattr(card, "aoi_id", None) == aoi_id:
                    scroll.ensureWidgetVisible(card)
                    break

    def select_next_review_aoi(self) -> bool:
        """Select the next defined AOI in the AOI Library (Down arrow)."""
        aoi_ids = self._review_available_aoi_ids()
        if not aoi_ids:
            return False
        current_id = self.review_operation_panel.selected_aoi_id or self.aoi_library.selected_aoi_id
        if current_id in aoi_ids:
            idx = aoi_ids.index(current_id)
            new_idx = min(len(aoi_ids) - 1, idx + 1)
        else:
            new_idx = 0
        target_id = aoi_ids[new_idx]
        if target_id == current_id and current_id is not None:
            return False
        self._on_review_aoi_selected(target_id)
        self._ensure_aoi_card_visible(target_id)
        return True

    def select_previous_review_aoi(self) -> bool:
        """Select the previous defined AOI in the AOI Library (Up arrow)."""
        aoi_ids = self._review_available_aoi_ids()
        if not aoi_ids:
            return False
        current_id = self.review_operation_panel.selected_aoi_id or self.aoi_library.selected_aoi_id
        if current_id in aoi_ids:
            idx = aoi_ids.index(current_id)
            new_idx = max(0, idx - 1)
        else:
            new_idx = 0
        target_id = aoi_ids[new_idx]
        if target_id == current_id and current_id is not None:
            return False
        self._on_review_aoi_selected(target_id)
        self._ensure_aoi_card_visible(target_id)
        return True

    def _review_sorted_fixations(self) -> list[tuple[object, tuple[int, int]]]:
        """Return all available review fixations sorted chronologically by frame span."""
        fixations = self._review_fixation_items()
        if not fixations:
            return []
        valid: list[tuple[object, tuple[int, int]]] = []
        for f in fixations:
            span = self.page6_timeline._fixation_span(f)
            if span is None:
                try:
                    s = int(getattr(f, "start_frame"))
                    e = int(getattr(f, "end_frame"))
                    span = (min(s, e), max(s, e))
                except (TypeError, ValueError):
                    continue
            valid.append((f, span))
        valid.sort(key=lambda item: (item[1][0], item[1][1], str(getattr(item[0], "fixation_id", "") or "")))
        return valid

    def _is_item_view_focused(self, widget: QObject | None = None) -> bool:
        """Check if user is focused on recording list or another selectable item view."""
        focused = widget or self.focusWidget()
        if focused is None:
            return False
        if focused is getattr(self, "page6_recording_list", None):
            return True
        if isinstance(focused, (QListWidget, QAbstractItemView)):
            return True
        parent = focused.parent() if isinstance(focused, QWidget) else None
        if isinstance(parent, (QListWidget, QAbstractItemView)):
            return True
        return False

    def _current_review_playhead_frame(self) -> int:
        """Return the most current playhead frame scalar."""
        if hasattr(self, "page6_seek_slider") and self.page6_seek_slider is not None:
            val = self.page6_seek_slider.value()
            if val is not None:
                return int(val)
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            val = getattr(self.page6_timeline, "_playhead", None)
            if val is not None:
                return int(val)
        frame_idx = self.review_frame_index
        return int(frame_idx) if frame_idx is not None else 0

    def _current_review_fixation_index(
        self, sorted_fixations: list[tuple[object, tuple[int, int]]]
    ) -> int | None:
        """Resolve the index of the currently active fixation in sorted_fixations."""
        if not sorted_fixations:
            return None

        curr_fix = getattr(getattr(self.review_operation_panel, "fixation_workspace", None), "fixation", None)
        selected_ids = getattr(self.review_frame_selector, "selected_fixation_ids", lambda: ())() or ()
        curr_id = str(
            getattr(curr_fix, "fixation_id", "")
            or self._review_current_fixation_id
            or (selected_ids[0] if selected_ids else "")
            or ""
        ).strip()

        if curr_id:
            for idx, (f, _span) in enumerate(sorted_fixations):
                if str(getattr(f, "fixation_id", "") or "").strip() == curr_id:
                    return idx

        playhead = self._current_review_playhead_frame()
        for idx, (_f, span) in enumerate(sorted_fixations):
            if span[0] <= playhead <= span[1]:
                return idx

        near_candidates: list[tuple[int, int]] = []
        for idx, (_f, span) in enumerate(sorted_fixations):
            if (span[0] - 2) <= playhead <= (span[1] + 2):
                dist = min(abs(playhead - span[0]), abs(playhead - span[1]))
                near_candidates.append((dist, idx))
        if near_candidates:
            near_candidates.sort(key=lambda x: x[0])
            return near_candidates[0][1]

        return None

    def _apply_fixation_selection_by_target(self, fixation_id: str, frame_index: int) -> bool:
        """Seek player, timeline, and sync selected fixation in workspace."""
        if not fixation_id:
            return False
        if not self.review_is_paused:
            self.pause_requested.emit()
        if self.page6_seek_slider.maximum() < frame_index:
            self.page6_seek_slider.setRange(0, max(frame_index, self.page6_seek_slider.maximum()))
        self._review_current_fixation_id = fixation_id
        self.page6_seek_slider.setValue(frame_index)
        self.page6_timeline.set_playhead(frame_index)
        self._on_page6_timeline_seek(frame_index)
        self.review_frame_selector.set_selected_fixation_ids((fixation_id,), anchor_id=fixation_id)
        self.set_review_fixation_context(None)
        target_fixation = next(
            (
                f
                for f in self._review_fixation_items()
                if str(getattr(f, "fixation_id", "") or "").strip() == fixation_id
            ),
            None,
        )
        if target_fixation is not None:
            self.review_operation_panel.set_current_fixation(target_fixation, frame_index)
            self.review_current_fixation_changed.emit(target_fixation)
        else:
            self._sync_review_current_fixation(frame_index, force=True)
        self.page6_timeline.fixation_selection_requested.emit((frame_index, (fixation_id,)))
        self.page6_timeline.update()
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            if self.page6_timeline.isEnabled():
                self.page6_timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
            else:
                self._review_timeline_focus_restore_pending = True
        return True

    def select_next_review_fixation(self) -> bool:
        """Select the next fixation on the timeline (Right arrow).

        If a fixation is currently selected, steps to the next one chronologically.
        If between fixations, selects the nearest subsequent fixation.
        """
        sorted_fixations = self._review_sorted_fixations()
        if not sorted_fixations:
            return False

        current_idx = self._current_review_fixation_index(sorted_fixations)
        if current_idx is not None:
            target_idx = min(len(sorted_fixations) - 1, current_idx + 1)
        else:
            playhead = self._current_review_playhead_frame()
            after = [i for i, (_f, span) in enumerate(sorted_fixations) if span[0] > playhead]
            if after:
                target_idx = after[0]
            else:
                target_idx = len(sorted_fixations) - 1

        target_fixation, target_span = sorted_fixations[target_idx]
        target_frame = max(0, target_span[0])
        target_id = str(getattr(target_fixation, "fixation_id", "") or "").strip()

        return self._apply_fixation_selection_by_target(target_id, target_frame)

    def select_previous_review_fixation(self) -> bool:
        """Select the previous fixation on the timeline (Left arrow).

        If a fixation is currently selected, steps to the previous one chronologically.
        If between fixations, selects the nearest prior fixation.
        """
        sorted_fixations = self._review_sorted_fixations()
        if not sorted_fixations:
            return False

        current_idx = self._current_review_fixation_index(sorted_fixations)
        if current_idx is not None:
            target_idx = max(0, current_idx - 1)
        else:
            playhead = self._current_review_playhead_frame()
            before = [i for i, (_f, span) in enumerate(sorted_fixations) if span[1] < playhead]
            if before:
                target_idx = before[-1]
            else:
                target_idx = 0

        target_fixation, target_span = sorted_fixations[target_idx]
        target_frame = max(0, target_span[0])
        target_id = str(getattr(target_fixation, "fixation_id", "") or "").strip()

        return self._apply_fixation_selection_by_target(target_id, target_frame)

    def confirm_current_fixation_review(self) -> bool:
        """Confirm modification of the current fixation with selected AOI (Enter key)."""
        workspace = self.review_operation_panel.fixation_workspace
        handled = False
        if workspace.confirm_button.isEnabled():
            workspace.confirm_button.click()
            handled = True
        else:
            workspace._on_confirm()
            handled = True
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return handled

    def delete_current_fixation_review(self) -> bool:
        """Revert/delete the current fixation's manual mark (Backspace / Delete / D key)."""
        workspace = self.review_operation_panel.fixation_workspace
        handled = False
        if workspace.delete_button.isEnabled():
            workspace.delete_button.click()
            handled = True
        else:
            workspace._on_delete()
            handled = True
        if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
            self.page6_timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return handled

    def cancel_current_fixation_review(self) -> bool:
        """Cancel the pending revision draft (Escape key)."""
        workspace = self.review_operation_panel.fixation_workspace
        if workspace.has_draft:
            workspace.cancel_button.click()
            if hasattr(self, "page6_timeline") and self.page6_timeline is not None:
                self.page6_timeline.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return True
        return False

    def _handle_review_shortcut(self, event: QKeyEvent) -> bool:
        """Handle AOI Review keyboard shortcuts."""
        key = event.key()
        modifiers = event.modifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
            return False

        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if self._is_item_view_focused():
                return False
            if key == Qt.Key.Key_Up:
                self.select_previous_review_aoi()
            else:
                self.select_next_review_aoi()
            return True

        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            if key == Qt.Key.Key_Left:
                self.select_previous_review_fixation()
            else:
                self.select_next_review_fixation()
            return True

        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._is_item_view_focused():
                return False
            return self.confirm_current_fixation_review()

        elif key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete, Qt.Key.Key_D):
            if self._is_item_view_focused():
                return False
            return self.delete_current_fixation_review()

        elif key == Qt.Key.Key_Escape:
            if self.review_operation_panel.sam_editing:
                self.review_operation_panel._on_sam2_cancel()
                return True
            return self.cancel_current_fixation_review()

        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress:
            if not self.isVisible():
                return super().eventFilter(watched, event)
            window = self.window()
            if isinstance(watched, QWidget):
                if window is not None and watched.window() is not window:
                    return super().eventFilter(watched, event)
            elif isinstance(watched, QWindow):
                if window is None or watched != window.windowHandle():
                    return super().eventFilter(watched, event)
                app = QApplication.instance()
                focus_widget = app.focusWidget() if app is not None else None
            else:
                return super().eventFilter(watched, event)
            if isinstance(watched, QWidget):
                app = QApplication.instance()
                focus_widget = (app.focusWidget() if app is not None else None) or watched
            if self._is_text_editing(focus_widget):
                return super().eventFilter(watched, event)
            if isinstance(event, QKeyEvent) and self._handle_review_shortcut(event):
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self._is_text_editing(self.focusWidget()):
            if self._handle_review_shortcut(event):
                event.accept()
                return
        super().keyPressEvent(event)

